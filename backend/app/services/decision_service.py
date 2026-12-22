"""Shared generation decision executor for the Worker and internal I2 endpoint.

The model is never called while a database transaction is open.  Execution is a
three-step protocol: (1) short claim + detached policy inputs, (2) await the
model/proposal outside any transaction, (3) short re-validation + commit.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..agent.interviewer import finalize_decision, prepare_decision_options
from ..config import Settings
from ..db import run_in_transaction
from ..errors import AppError
from ..ids import new_id, now_ms, sha256_text
from ..llm import LLMClient, LLMError
from ..models import (
    BackgroundTask,
    Generation,
    InterviewSession,
    Message,
    SessionStep,
)
from ..schemas import DecisionRequest
from .idempotency import (
    find_idempotent_replay,
    make_request_hash,
    store_idempotent_result,
)
from .interview_service import append_event
from .rubric import active_rubric_for_job, get_rubric
from .task_lease import DB_NOW, LeaseLostError, TaskLease, claim, is_lease_current, renew_lease

TERMINAL_GENERATION_STATUSES = {"completed", "failed", "cancelled"}


def _root_generation(db: Session, gen: Generation) -> Generation:
    current = gen
    seen: set[str] = set()
    while current.retry_of and current.retry_of not in seen:
        seen.add(current.id)
        parent = db.get(Generation, current.retry_of)
        if parent is None:
            break
        current = parent
    return current


def _find_generation_task(db: Session, generation_id: str) -> BackgroundTask | None:
    return db.execute(
        select(BackgroundTask).where(
            BackgroundTask.kind == "generation",
            BackgroundTask.ref_id == generation_id,
        )
    ).scalars().first()


def _cancel_generation_tx(
    db: Session,
    gen: Generation,
    task: BackgroundTask | None,
) -> None:
    now = now_ms()
    if gen.status not in TERMINAL_GENERATION_STATUSES:
        gen.status = "cancelled"
        gen.updated_at = now
        gen.completed_at = now
    if task is not None and task.status not in ("completed", "cancelled"):
        task.status = "completed"
        task.lease_until = None
        task.updated_at = DB_NOW


def _fail_generation_tx(
    db: Session,
    gen: Generation,
    session: InterviewSession,
    task: BackgroundTask | None,
    *,
    code: str,
    message: str,
    retryable: bool,
    detail: str | None = None,
) -> dict[str, Any]:
    now = now_ms()
    request_id = new_id("req")
    gen.status = "failed"
    gen.error_code = code
    gen.error_message = message[:1000]
    gen.retryable = bool(retryable)
    gen.error_request_id = request_id
    gen.updated_at = now
    gen.completed_at = now
    session.status = "generation_failed"
    session.version += 1
    session.updated_at = now
    session.last_generation_id = gen.id
    db.flush()
    append_event(
        db,
        session,
        "reply.failed",
        {
            "sessionId": session.id,
            "generationId": gen.id,
            "version": session.version,
            "error": {
                "code": code,
                "message": message,
                "requestId": request_id,
                "retryable": bool(retryable),
            },
        },
    )
    if task is not None:
        task.status = "failed"
        task.lease_until = None
        task.last_error = detail or f"{code}: {message}"
        task.updated_at = DB_NOW
    return {
        "status": "failed",
        "generationId": gen.id,
        "version": session.version,
        "error": {
            "code": code,
            "message": message,
            "requestId": request_id,
            "retryable": bool(retryable),
        },
    }


def _terminal_result(db: Session, gen: Generation, session: InterviewSession) -> dict[str, Any]:
    if gen.status == "completed":
        return {
            "status": "completed",
            "generationId": gen.id,
            "version": gen.committed_version if gen.committed_version is not None else session.version,
            "decision": gen.decision,
        }
    if gen.status == "failed":
        return {
            "status": "failed",
            "generationId": gen.id,
            "version": session.version,
            "error": {
                "code": gen.error_code or "GENERATION_FAILED",
                "message": gen.error_message or "本轮面试官回复生成失败",
                "requestId": gen.error_request_id or "",
                "retryable": bool(gen.retryable),
            },
        }
    return {"status": "cancelled", "generationId": gen.id, "version": session.version}


def _dimensions_for_decision(
    db: Session,
    session: InterviewSession,
    decision: dict[str, Any],
) -> list[str]:
    rubric = get_rubric(db, session.rubric_version) if session.rubric_version else None
    if rubric is None:
        rubric = active_rubric_for_job(db, session.job_id)
    main_index = decision.get("mainIndex")
    step = None
    if main_index is not None:
        step = db.execute(
            select(SessionStep).where(
                SessionStep.session_id == session.id,
                SessionStep.index == int(main_index),
            )
        ).scalar_one_or_none()
    question_type = step.question_type if step is not None else None
    criteria = list(rubric.get("criteria") or [])
    matching = {
        c.get("dimensionKey")
        for c in criteria
        if question_type is None or question_type in (c.get("questionTypes") or [])
    }
    labels: list[str] = []
    for dim in rubric.get("dimensions") or []:
        key = dim.get("key")
        label = dim.get("label")
        if key in matching and label and label not in labels:
            labels.append(str(label))
    return labels


def build_i2_response(
    db: Session,
    session: InterviewSession,
    gen: Generation,
    decision: dict[str, Any],
) -> dict[str, Any]:
    name = decision.get("decision")
    next_question: dict[str, Any] | None = None
    if name in ("follow_up", "next_question") and decision.get("questionId"):
        next_question = {
            "questionId": decision["questionId"],
            "parentQuestionId": decision.get("parentQuestionId"),
            "mainIndex": int(decision.get("mainIndex", session.current_main_index)),
            "text": decision.get("text") or "",
            "dimensions": _dimensions_for_decision(db, session, decision),
        }
    keywords: list[str] = []
    for item in decision.get("triggerKeywords") or []:
        if isinstance(item, dict):
            keyword = item.get("keyword")
        else:
            keyword = item
        if isinstance(keyword, str) and keyword:
            keywords.append(keyword)
    return {
        "generationId": gen.id,
        "expectedVersion": gen.version_before,
        "decision": name,
        "triggerKeywords": keywords,
        "nextQuestion": next_question,
        "evidenceIds": list(decision.get("evidenceIds") or []),
        "retrieval": decision.get("retrieval") or "not_requested",
    }


class DecisionService:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        llm: LLMClient,
        *,
        executor: Any = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.llm = llm
        self.executor = executor

    def _write_tx(self, operation):
        """Run one replayable short write transaction with bounded BUSY retry."""
        return run_in_transaction(self.session_factory, operation)

    async def _run_write_tx(self, operation):
        """Run a short DB transaction in a worker thread, never on the event loop."""
        loop = asyncio.get_running_loop()

        def call():
            return run_in_transaction(self.session_factory, operation)

        if self.executor is not None:
            return await loop.run_in_executor(self.executor, call)
        return await asyncio.to_thread(call)

    # ------------------------------------------------------------------
    # Shared execution primitive
    # ------------------------------------------------------------------
    async def execute_generation(
        self,
        generation_id: str,
        *,
        worker_task_id: str | None = None,
        lease_generation: int | None = None,
        worker_lease: TaskLease | None = None,
        max_follow_ups: int | None = None,
        receipt: dict[str, Any] | None = None,
        validate_request: Callable[[Session], dict | None] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()

        def prepare_generation(db: Session) -> dict[str, Any]:
            # Replay, validate and claim under the same BEGIN IMMEDIATE.
            if validate_request is not None:
                existing = validate_request(db)
                if existing is not None:
                    return {"action": "result", "result": {
                        "status": "completed", "response": existing["replay"]}}
            if worker_task_id and lease_generation is None:
                return {"action": "result", "result": {"status": "not_owned", "generationId": generation_id}}
            gen = db.get(Generation, generation_id)
            task = _find_generation_task(db, generation_id)
            worker_lease_token: TaskLease | None = None
            if worker_task_id and task is None:
                return {"action": "result", "result": {"status": "not_owned", "generationId": generation_id}}
            if worker_task_id and task is not None:
                if task.id != worker_task_id or task.status != "running":
                    return {
                        "action": "result",
                        "result": {"status": "lease_lost", "generationId": generation_id},
                    }
                expected_attempt = int(lease_generation)
                if int(task.attempts) != expected_attempt:
                    return {
                        "action": "result",
                        "result": {"status": "lease_lost", "generationId": generation_id},
                    }
                if worker_lease is not None:
                    if (
                        worker_lease.task_id != worker_task_id
                        or int(worker_lease.generation) != expected_attempt
                        or worker_lease.lost
                    ):
                        return {
                            "action": "result",
                            "result": {"status": "lease_lost", "generationId": generation_id},
                        }
                    worker_lease_token = worker_lease
                else:
                    worker_lease_token = TaskLease(task.id, expected_attempt)

                if not is_lease_current(db, worker_lease_token):
                    return {"action": "result", "result": {"status": "lease_lost", "generationId": generation_id}}

            if gen is None:
                if worker_task_id and task is not None:
                    task.status = "completed"
                    task.lease_until = None
                    task.updated_at = DB_NOW
                return {"action": "result", "result": {"status": "not_found", "generationId": generation_id}}
            session = db.get(InterviewSession, gen.session_id)
            if session is None:
                _cancel_generation_tx(db, gen, task)
                return {"action": "result", "result": {"status": "cancelled", "generationId": gen.id}}

            if gen.status in TERMINAL_GENERATION_STATUSES:
                if worker_task_id and task is not None:
                    task.status = "completed"
                    task.lease_until = None
                    task.updated_at = DB_NOW
                result = _terminal_result(db, gen, session)
                return {"action": "result", "result": result}

            if session.status != "generating" or session.last_generation_id != gen.id or session.version != gen.version_before:
                _cancel_generation_tx(db, gen, task)
                return {
                    "action": "result",
                    "result": {"status": "cancelled", "generationId": gen.id, "version": session.version},
                }

            if task is None:
                return {"action": "result", "result": {"status": "not_owned", "generationId": gen.id}}
            if worker_task_id:
                lease = worker_lease_token
                try:
                    renew_lease(db, lease, lease_seconds=self.settings.worker_lease_seconds)
                except LeaseLostError:
                    return {"action": "result", "result": {"status": "lease_lost", "generationId": gen.id}}
            else:
                lease = claim(db, self.settings.worker_lease_seconds, started, target=task)
                if lease is None:
                    status = "in_progress" if task.status == "running" else "not_owned"
                    return {"action": "result", "result": {"status": status, "generationId": gen.id}}

            gen.error_code = gen.error_message = gen.error_request_id = None
            gen.status = "running"
            gen.attempts += 1
            gen.updated_at = now_ms()
            db.flush()

            root = _root_generation(db, gen)
            trigger_type = root.trigger_type
            trigger_msg_id = root.trigger_message_id
            answer_text = ""
            if trigger_msg_id:
                trigger_msg = db.get(Message, trigger_msg_id)
                if trigger_msg is not None:
                    answer_text = trigger_msg.final_text or trigger_msg.text or ""
            normalized_trigger = ("continue_plan" if gen.trigger_type == "continue_plan" else
                                  "answer" if trigger_type in ("answer", "retry") and trigger_msg_id else "skip")

            try:
                options = prepare_decision_options(
                    db,
                    session,
                    self.settings,
                    trigger_type=normalized_trigger,
                    answer_text=answer_text,
                    max_follow_ups=max_follow_ups,
                )
            except (AppError, LLMError) as exc:
                result = _fail_generation_tx(
                    db,
                    gen,
                    session,
                    task,
                    code=exc.code,
                    message=exc.message,
                    retryable=bool(exc.retryable),
                )
                return {"action": "result", "result": result}
            except Exception as exc:
                result = _fail_generation_tx(
                    db,
                    gen,
                    session,
                    task,
                    code="GENERATION_INTERNAL_ERROR",
                    message="本轮面试官回复生成失败",
                    retryable=True,
                    detail=f"{type(exc).__name__}: {exc}",
                )
                return {"action": "result", "result": result}

            prepared = {
                "options": options,
                "normalized_trigger": normalized_trigger,
                "answer_text": answer_text,
                "generation_id": gen.id,
                "main_index": int(options["mainIndex"]),
            }
            return {"action": "prepared", "prepared": prepared, "lease": lease}

        # Step 1: one short write transaction for claim/prepare; no LLM await is
        # inside the retry closure.
        outcome = await self._run_write_tx(prepare_generation)
        if outcome["action"] == "result":
            return outcome["result"]
        prepared = outcome["prepared"]
        lease: TaskLease = outcome["lease"]

        # Step 2: external LLM call with no database Session/transaction open.
        try:
            decision = await finalize_decision(
                self.settings,
                self.llm,
                prepared["options"],
                trigger_type=prepared["normalized_trigger"],
                answer_text=prepared["answer_text"],
                generation_id=prepared["generation_id"],
                main_index=prepared["main_index"],
            )
        except (AppError, LLMError) as exc:
            return await self._finish_failure(
                generation_id,
                code=exc.code,
                message=exc.message,
                retryable=bool(exc.retryable),
                lease=lease,
            )
        except Exception as exc:
            return await self._finish_failure(
                generation_id,
                code="GENERATION_INTERNAL_ERROR",
                message="本轮面试官回复生成失败",
                retryable=True,
                detail=f"{type(exc).__name__}: {exc}",
                lease=lease,
            )

        # Step 3: short final write transaction (with lease fencing) that
        # atomically writes decision/message/event/task state.
        return await self._commit_decision(generation_id, decision, receipt=receipt, lease=lease)

    async def _finish_failure(
        self,
        generation_id: str,
        *,
        code: str,
        message: str,
        retryable: bool,
        detail: str | None = None,
        lease: TaskLease | None = None,
    ) -> dict[str, Any]:
        def finish(db: Session) -> dict[str, Any]:
            gen = db.get(Generation, generation_id)
            if gen is None:
                return {"status": "not_found", "generationId": generation_id}
            session = db.get(InterviewSession, gen.session_id)
            task = _find_generation_task(db, gen.id)
            if session is None or gen.status in TERMINAL_GENERATION_STATUSES:
                return _terminal_result(db, gen, session) if session is not None else {"status": "cancelled"}
            if lease is None or task is None or task.id != lease.task_id or not is_lease_current(db, lease):
                # Lease was superseded while the external call was running.
                # Do not mutate anything; still report the existing terminal or
                # cancelled state so API error semantics remain unchanged.
                if session.status != "generating" or session.last_generation_id != gen.id or session.version != gen.version_before:
                    return {"status": "cancelled", "generationId": gen.id, "version": session.version}
                return {"status": "lease_lost", "generationId": generation_id}
            if session.status != "generating" or session.last_generation_id != gen.id or session.version != gen.version_before:
                _cancel_generation_tx(db, gen, task)
                return {"status": "cancelled", "generationId": gen.id, "version": session.version}
            return _fail_generation_tx(
                db,
                gen,
                session,
                task,
                code=code,
                message=message,
                retryable=retryable,
                detail=detail,
            )

        return await self._run_write_tx(finish)

    async def _commit_decision(
        self,
        generation_id: str,
        decision: dict[str, Any],
        *,
        receipt: dict[str, Any] | None,
        lease: TaskLease | None = None,
    ) -> dict[str, Any]:
        def commit(db: Session) -> dict[str, Any]:
            gen = db.get(Generation, generation_id)
            if gen is None:
                return {"status": "not_found", "generationId": generation_id}
            session = db.get(InterviewSession, gen.session_id)
            task = _find_generation_task(db, gen.id)
            if lease is None or task is None or task.id != lease.task_id or not is_lease_current(db, lease):
                # Newer owner (or S5 cancellation) changed the task. Read-only
                # result preservation; never write stale decision data.
                if session is None:
                    return {"status": "cancelled", "generationId": gen.id}
                if gen.status in TERMINAL_GENERATION_STATUSES:
                    return _terminal_result(db, gen, session)
                if (
                    session.status != "generating"
                    or session.last_generation_id != gen.id
                    or session.version != gen.version_before
                ):
                    return {"status": "cancelled", "generationId": gen.id, "version": session.version}
                return {"status": "lease_lost", "generationId": generation_id}
            if session is None:
                _cancel_generation_tx(db, gen, task)
                return {"status": "cancelled", "generationId": gen.id}
            if (
                gen.status in TERMINAL_GENERATION_STATUSES
                or gen.status != "running"
                or session.status != "generating"
                or session.last_generation_id != gen.id
                or session.version != gen.version_before
            ):
                _cancel_generation_tx(db, gen, task)
                return {"status": "cancelled", "generationId": gen.id, "version": session.version}

            name = decision.get("decision")
            if name not in {"follow_up", "next_question", "ready_to_end"}:
                return _fail_generation_tx(
                    db,
                    gen,
                    session,
                    task,
                    code="DECISION_INVALID",
                    message="决策结果不在允许集合内",
                    retryable=True,
                )

            now = now_ms()
            result_message_id: str | None = None
            if name == "follow_up":
                session.follow_ups_used += 1
                session.current_is_follow_up = True
                session.current_question_id = decision["questionId"]
                session.status = "awaiting_answer"
            elif name == "next_question":
                session.current_main_index = int(decision["mainIndex"])
                session.current_is_follow_up = False
                session.current_question_id = decision["questionId"]
                step = db.execute(
                    select(SessionStep).where(
                        SessionStep.session_id == session.id,
                        SessionStep.index == session.current_main_index,
                    )
                ).scalar_one_or_none()
                if step is not None:
                    step.status = "current"
                session.status = "awaiting_answer"
            else:
                session.current_is_follow_up = False
                session.status = "ready_to_end"

            if decision.get("text"):
                seq = session.last_seq + 1
                msg = Message(
                    id=new_id("msg"),
                    session_id=session.id,
                    seq=seq,
                    role="interviewer",
                    text=decision["text"],
                    at=now,
                    main_index=int(decision.get("mainIndex", session.current_main_index)),
                    question_id=decision["questionId"],
                    parent_question_id=decision.get("parentQuestionId"),
                    follow_up=name == "follow_up",
                    generation_id=gen.id,
                    modality=None,
                    original_text=None,
                    final_text=None,
                    final_text_sha256=None,
                    answer_revision=None,
                    confirmation_id=None,
                )
                db.add(msg)
                db.flush()
                session.last_seq = seq
                result_message_id = msg.id

            session.version += 1
            session.last_generation_id = None
            session.updated_at = now
            gen.status = "completed"
            gen.decision = name
            gen.result_message_id = result_message_id
            gen.committed_version = session.version
            gen.updated_at = now
            gen.completed_at = now
            db.flush()
            append_event(
                db,
                session,
                "reply.completed",
                {
                    "sessionId": session.id,
                    "generationId": gen.id,
                    "decision": name,
                    "messageId": result_message_id,
                    "seq": session.last_seq,
                    "version": session.version,
                    "status": session.status,
                    "current": session.current_main_index,
                    "currentQuestionId": session.current_question_id,
                    "triggerKeywords": decision.get("triggerKeywords", []),
                },
            )
            if task is not None:
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW

            response: dict[str, Any] | None = None
            if receipt:
                response = build_i2_response(db, session, gen, decision)
                store_idempotent_result(
                    db,
                    self.settings,
                    owner_id=receipt["owner_id"],
                    scope=receipt["scope"],
                    key=receipt["key"],
                    request_hash=receipt["request_hash"],
                    status_code=receipt.get("status_code", 200),
                    body=response,
                )
            result: dict[str, Any] = {
                "status": "completed",
                "generationId": gen.id,
                "version": session.version,
                "decision": decision,
                "messageId": result_message_id,
            }
            if response is not None:
                result["response"] = response
            return result

        return await self._run_write_tx(commit)

    # ------------------------------------------------------------------
    # Internal I2 contract
    # ------------------------------------------------------------------
    async def process_internal_decision(
        self,
        session_id: str,
        payload: DecisionRequest,
    ) -> dict[str, Any]:
        owner_id = f"internal:{session_id}"
        scope = "POST:/internal/v1/interviews/{sessionId}/decisions"
        key = payload.generationId
        request_hash = make_request_hash(path_params={"sessionId": session_id}, body=payload.model_dump())

        def validate(db: Session) -> dict[str, Any] | None:
            # Contract order: resource existence first, then idempotent replay,
            # then all business-state checks. A replay remains available even
            # when the live generation has already advanced or is running.
            session = db.get(InterviewSession, session_id)
            if session is None:
                raise AppError(404, "SESSION_NOT_FOUND", "会话不存在或不可访问", retryable=False)

            replay = find_idempotent_replay(
                db,
                owner_id=owner_id,
                scope=scope,
                key=key,
                request_hash=request_hash,
            )
            if replay is not None:
                return {"replay": replay[1]}

            gen = db.get(Generation, payload.generationId)
            if gen is None or gen.session_id != session.id:
                raise AppError(404, "GENERATION_NOT_FOUND", "回复任务不存在或不可访问", retryable=False)

            if payload.jobId != session.job_id:
                raise AppError(409, "JOB_MISMATCH", "岗位与会话不一致", retryable=False)
            if payload.turn != session.turn:
                raise AppError(409, "CONTEXT_STALE", "会话已更新，放弃旧任务", retryable=False, currentVersion=session.version)
            if payload.contextRef is None:
                raise AppError(422, "CONTEXT_REQUIRED", "必须提供 contextRef", retryable=False)
            if payload.action == "answer" and payload.answer is None:
                raise AppError(422, "INVALID_DECISION_REQUEST", "answer 动作必须提供已确认回答引用", retryable=False)
            if payload.action == "skip" and payload.answer is not None:
                raise AppError(422, "INVALID_DECISION_REQUEST", "skip 动作不得提供 answer", retryable=False)
            if payload.contextRef.version != session.version or payload.contextRef.version != gen.version_before:
                raise AppError(409, "CONTEXT_STALE", "会话已更新，放弃旧任务", retryable=False, currentVersion=session.version)
            if payload.contextRef.throughSeq != session.last_seq:
                raise AppError(409, "CONTEXT_STALE", "会话已更新，放弃旧任务", retryable=False, currentVersion=session.version)
            if session.status != "generating" or session.last_generation_id != gen.id:
                raise AppError(409, "GENERATION_SUPERSEDED", "当前生成任务已被替代", retryable=False, currentVersion=session.version)
            if gen.status in TERMINAL_GENERATION_STATUSES:
                raise AppError(409, "GENERATION_SUPERSEDED", "当前生成任务已结束", retryable=False, currentVersion=session.version)

            root = _root_generation(db, gen)
            if payload.action == "skip":
                if root.trigger_type != "skip":
                    raise AppError(422, "INVALID_DECISION_REQUEST", "动作与触发任务不一致", retryable=False)
            else:
                if root.trigger_type != "answer" or not root.trigger_message_id:
                    raise AppError(422, "INVALID_DECISION_REQUEST", "动作与触发任务不一致", retryable=False)
                assert payload.answer is not None
                trigger_msg = db.get(Message, root.trigger_message_id)
                if trigger_msg is None or trigger_msg.session_id != session.id or trigger_msg.role != "candidate":
                    raise AppError(409, "ANSWER_REF_MISMATCH", "回答引用与已落库消息不一致", retryable=False)
                expected_text = trigger_msg.final_text if trigger_msg.final_text is not None else trigger_msg.text
                if (
                    payload.answer.messageId != trigger_msg.id
                    or payload.answer.questionId != trigger_msg.question_id
                    or payload.answer.modality != (trigger_msg.modality or "text")
                    or payload.answer.finalText != expected_text
                    or (trigger_msg.final_text_sha256 is not None and sha256_text(payload.answer.finalText) != trigger_msg.final_text_sha256)
                ):
                    raise AppError(409, "ANSWER_REF_MISMATCH", "回答引用与已落库消息不一致", retryable=False)
            return None

        result = await self.execute_generation(
            payload.generationId,
            validate_request=validate,
            max_follow_ups=payload.maxFollowUps,
            receipt={
                "owner_id": owner_id,
                "scope": scope,
                "key": key,
                "request_hash": request_hash,
                "status_code": 200,
            },
        )
        status = result.get("status")
        if status == "completed":
            response = result.get("response")
            if response is None:
                raise AppError(503, "INTERNAL_RESPONSE_UNAVAILABLE", "决策已提交但幂等回执不可用", retryable=True)
            return response
        if status == "lease_lost":
            raise AppError(409, "GENERATION_SUPERSEDED", "当前生成任务已被替代", retryable=False)
        if status == "in_progress":
            raise AppError(409, "GENERATION_IN_PROGRESS", "本轮回复正在生成，请稍后查询", retryable=True)
        if status == "failed":
            error = result.get("error") or {}
            code = str(error.get("code") or "GENERATION_FAILED")
            retryable = bool(error.get("retryable", False))
            http = 504 if code == "MODEL_TIMEOUT" else (503 if code in ("MODEL_NOT_CONFIGURED", "QUESTION_BANK_UNAVAILABLE") else (409 if code in ("STALE_TURN",) else 502))
            raise AppError(
                http,
                code,
                str(error.get("message") or "本轮面试官回复生成失败"),
                retryable=retryable,
            )
        if status == "cancelled":
            raise AppError(409, "CONTEXT_STALE", "会话已更新，放弃旧任务", retryable=False)
        raise AppError(409, "GENERATION_SUPERSEDED", "当前生成任务已被替代", retryable=False)
