"""Interview session lifecycle, turn locking, snapshots and report hand-off."""
from __future__ import annotations

import copy
import json
import time
import os
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import Settings
from ..errors import AppError
from ..ids import new_id, now_ms, sha256_json, sha256_text
from ..models import (
    Answer,
    AudioResource,
    BackgroundTask,
    Generation,
    Guest,
    InterviewSession,
    Message,
    Report,
    ReportVersion,
    SessionEvent,
    SessionSnapshot,
    SessionStep,
    TranscriptionConfirmation,
    TranscriptionTask,
)
from ..rag.service import RagService
from .question_bank import JOB_LABELS, active_bank_version, get_question, select_session_plan
from .rubric import active_rubric_for_job

PUBLIC_GENERATION_STATUSES = {"pending", "running", "completed", "failed", "cancelled"}


# ---------------------------------------------------------------------------
# Guests and small shared helpers
# ---------------------------------------------------------------------------

def create_or_reuse_guest(db: Session, settings: Settings, *, existing_guest_id: str | None, reuse: bool) -> Guest:
    now = now_ms()
    if reuse and existing_guest_id:
        guest = db.get(Guest, existing_guest_id)
        if guest is not None and guest.revoked_at is None and guest.expires_at > now:
            guest.last_seen_at = now
            guest.expires_at = now + settings.guest_ttl_seconds * 1000
            db.flush()
            return guest
    guest = Guest(
        id=new_id("guest"),
        created_at=now,
        expires_at=now + settings.guest_ttl_seconds * 1000,
        last_seen_at=now,
        revoked_at=None,
    )
    db.add(guest)
    db.flush()
    return guest


def get_valid_guest(db: Session, guest_id: str) -> Guest | None:
    if not guest_id:
        return None
    guest = db.get(Guest, guest_id)
    if guest is None or guest.revoked_at is not None or guest.expires_at <= now_ms():
        return None
    return guest


def compute_elapsed_ms(session: InterviewSession, now: int | None = None) -> int:
    now = now if now is not None else now_ms()
    end = session.ended_at if session.ended_at is not None else now
    elapsed = end - session.started_at - (session.total_paused_ms or 0)
    if session.paused_at is not None and session.ended_at is None:
        elapsed -= max(0, now - session.paused_at)
    return max(0, int(elapsed))


def own_session(db: Session, guest_id: str, session_id: str) -> InterviewSession:
    session = db.get(InterviewSession, session_id)
    if session is None or session.guest_id != guest_id:
        raise AppError(404, "SESSION_NOT_FOUND", "会话不存在或不可访问", retryable=False)
    return session


def append_event(db: Session, session: InterviewSession, event_type: str, payload: dict[str, Any]) -> SessionEvent:
    event = SessionEvent(
        session_id=session.id,
        event_type=event_type,
        version=session.version,
        payload=payload,
        created_at=now_ms(),
    )
    db.add(event)
    db.flush()
    session.last_event_id = event.id
    return event


def _steps(db: Session, session_id: str) -> list[SessionStep]:
    return list(
        db.execute(select(SessionStep).where(SessionStep.session_id == session_id).order_by(SessionStep.index))
        .scalars()
        .all()
    )


def _current_step(db: Session, session: InterviewSession) -> SessionStep | None:
    return db.execute(
        select(SessionStep).where(
            SessionStep.session_id == session.id,
            SessionStep.index == session.current_main_index,
        )
    ).scalar_one_or_none()


def message_to_dict(m: Message) -> dict[str, Any]:
    text = m.final_text if m.final_text is not None else m.text
    result: dict[str, Any] = {
        "messageId": m.id,
        "seq": m.seq,
        "role": m.role,
        "text": text,
        "at": m.at,
        "question": m.main_index,
        "questionId": m.question_id,
    }
    if m.parent_question_id is not None:
        result["parentQuestionId"] = m.parent_question_id
    result["followUp"] = bool(m.follow_up)
    if m.modality is not None:
        result["modality"] = m.modality
    if m.answer_revision is not None:
        result["answerRevision"] = m.answer_revision
    if m.final_text_sha256 is not None:
        result["finalTextSha256"] = m.final_text_sha256
    return result


def _active_generation_id(db: Session, session: InterviewSession) -> str | None:
    if not session.last_generation_id:
        return None
    gen = db.get(Generation, session.last_generation_id)
    if gen is not None and (gen.status in ("pending", "running") or
                            (gen.status == "failed" and _answer_output_recovery(db, session, gen))):
        return gen.id
    return None


def _check_version(session: InterviewSession, expected_version: int) -> None:
    if session.version != expected_version:
        raise AppError(
            409,
            "STALE_TURN",
            "问题或版本已改变，请刷新会话",
            retryable=False,
            currentVersion=session.version,
        )


def _check_turn(session: InterviewSession, question_id: str, turn: int, expected_version: int) -> None:
    if session.status != "awaiting_answer":
        if session.status == "paused":
            code = "SESSION_PAUSED"
            msg = "面试已暂停"
        elif session.status == "ended":
            code = "SESSION_ENDED"
            msg = "面试已结束"
        else:
            code = "STALE_TURN"
            msg = "当前轮次不可提交，请刷新会话"
        raise AppError(409, code, msg, retryable=False, currentVersion=session.version)
    if session.version != expected_version or session.turn != turn or session.current_question_id != question_id:
        raise AppError(409, "STALE_TURN", "问题或版本已改变，请刷新会话", retryable=False, currentVersion=session.version)


# ---------------------------------------------------------------------------
# S1/S2: create and snapshot
# ---------------------------------------------------------------------------

def create_interview(db: Session, settings: Settings, *, guest_id: str, job_id: str, frozen_pilot: bool = False, practice_types=None) -> dict[str, Any]:
    if job_id not in JOB_LABELS:
        raise AppError(422, "UNKNOWN_JOB", "不支持该岗位", retryable=False)
    bank = active_bank_version(db)
    if bank is None:
        raise AppError(503, "QUESTION_BANK_UNAVAILABLE", "题库暂不可用", retryable=True)
    # S1 keeps an empty knowledge_version only if no KB exists; startup normally builds one.
    from ..models import KnowledgeVersion
    kb = db.execute(select(KnowledgeVersion).where(KnowledgeVersion.status == "active")).scalars().first()
    knowledge_version = kb.id if kb is not None else ""
    sid = new_id("sess")
    if practice_types is not None:
        from . import practice
        rubric={"rubricVersion":practice.VERSION}
        plan=practice.select_plan(db,job_id,bank.id,guest_id,practice_types)
    elif frozen_pilot:
        from .assessment_receipts import VERSION, rulebook
        from .frozen_scoring import PLANS
        from .question_bank import PLAN_LAYOUT
        frozen = rulebook()
        rubric = {"rubricVersion": VERSION}
        plan = []
        for index, qid in enumerate(PLANS[job_id]):
            q = get_question(db, qid, bank.id)
            qtype, stage = PLAN_LAYOUT[index]
            if (q is None or q.job_id != job_id or q.question_type != qtype
                or q.question != frozen.questions[qid]["original"]):
                raise AppError(503, "ASSESSMENT_PLAN_MISMATCH", "题库与经审核的冻结试点计划不一致。", retryable=False)
            plan.append({"question": q, "index": index, "stage": stage})
    else:
        rubric = active_rubric_for_job(db, job_id)
        plan = select_session_plan(db, job_id, bank_version=bank.id,
                                   rng_seed=f"{sid}:{guest_id}", count=settings.main_questions_per_session)
    if not plan:
        raise AppError(503, "QUESTION_BANK_UNAVAILABLE", "题库暂不可用", retryable=True)
    now = now_ms()
    session = InterviewSession(
        id=sid,
        guest_id=guest_id,
        job_id=job_id,
        status="awaiting_answer",
        version=1,
        turn=0,
        answered=0,
        skipped=0,
        current_main_index=plan[0]["index"],
        current_question_id=plan[0]["question"].id,
        current_is_follow_up=False,
        follow_ups_used=0,
        last_seq=0,
        last_event_id=0,
        last_generation_id=None,
        started_at=now,
        ended_at=None,
        end_reason=None,
        paused_at=None,
        total_paused_ms=0,
        question_bank_version=bank.id,
        rubric_version=rubric["rubricVersion"],
        knowledge_version=knowledge_version,
        snapshot_id=None,
        report_status=None,
        report_id=None,
        created_at=now,
        updated_at=now,
    )
    db.add(session)
    db.flush()
    for item in plan:
        q = item["question"]
        db.add(
            SessionStep(
                id=new_id("step"),
                session_id=sid,
                index=item["index"],
                stage=item["stage"],
                question_id=q.id,
                question_type=q.question_type,
                status="current" if item["index"] == plan[0]["index"] else "pending",
                outcome=None,
                follow_up_done=False,
                answer_message_id=None,
            )
        )
    first_q = plan[0]["question"]
    first_msg = Message(
        id=new_id("msg"),
        session_id=sid,
        seq=1,
        role="interviewer",
        text=first_q.question,
        at=now,
        main_index=plan[0]["index"],
        question_id=first_q.id,
        parent_question_id=None,
        follow_up=False,
        generation_id=None,
        modality=None,
        original_text=None,
        final_text=None,
        final_text_sha256=None,
        answer_revision=None,
        confirmation_id=None,
    )
    db.add(first_msg)
    session.last_seq = 1
    db.flush()
    append_event(
        db,
        session,
        "session.updated",
        {
            "sessionId": sid,
            "status": session.status,
            "version": session.version,
            "currentQuestionId": session.current_question_id,
            "current": session.current_main_index,
            "lastSeq": session.last_seq,
            "turn": session.turn,
            "elapsedMs": compute_elapsed_ms(session, now),
        },
    )
    return {
        "id": sid,
        "jobId": job_id,
        "status": session.status,
        "version": session.version,
        "currentQuestionId": session.current_question_id,
        "startedAt": session.started_at,
    }


def build_session_snapshot(db: Session, session: InterviewSession, settings: Settings | None = None) -> dict[str, Any]:
    from .rubric import get_rubric
    rubric = ({"rubricVersion":session.rubric_version,"dimensions":[]} if session.rubric_version=="practice-model-v1" else get_rubric(db, session.rubric_version) if session.rubric_version else None)
    if rubric is None:
        rubric = active_rubric_for_job(db, session.job_id)
    steps = _steps(db, session.id)
    current_step = next((s for s in steps if s.index == session.current_main_index), None)
    q = get_question(db, session.current_question_id, session.question_bank_version) if session.current_question_id else None
    dimensions = [d["label"] for d in rubric.get("dimensions", [])] if rubric else []
    return {
        "id": session.id,
        "jobId": session.job_id,
        "startedAt": session.started_at,
        "endedAt": session.ended_at,
        "steps": [
            {
                "index": s.index,
                "stage": s.stage,
                "status": s.status,
                "outcome": s.outcome,
                "questionType": s.question_type,
                "followUpDone": bool(s.follow_up_done),
            }
            for s in steps
        ],
        "current": session.current_main_index,
        "dimensions": dimensions,
        "turn": session.turn,
        "answered": session.answered,
        "skipped": session.skipped,
        "version": session.version,
        "status": session.status,
        "currentQuestionId": session.current_question_id,
        "currentQuestion": q.question if q is not None else None,
        "currentIsFollowUp": bool(session.current_is_follow_up),
        "followUpsUsed": session.follow_ups_used,
        "generationId": _active_generation_id(db, session),
        "elapsedMs": compute_elapsed_ms(session),
        "serverTime": now_ms(),
        "lastEventId": session.last_event_id,
        "lastSeq": session.last_seq,
        "capabilities": {
            "mode": "live",
            "supportsSkip": True,
            "supportsPause": True,
            "supportsStreaming": True,
            "supportsReport": True,
            "supportsAsr": bool(settings and settings.asr_provider != "unconfigured" and settings.asr_api_base and settings.asr_api_key and (settings.asr_provider != "deepseek" or settings.asr_api_base.rstrip("/") == "https://api.deepseek.com/v1")),
        },
        "reportStatus": session.report_status,
        "reportId": session.report_id,
        "snapshotId": session.snapshot_id,
        "questionBankVersion": session.question_bank_version,
        "rubricVersion": session.rubric_version,
        "knowledgeVersion": session.knowledge_version,
        "currentStep": (
            {"stage": current_step.stage, "status": current_step.status} if current_step is not None else None
        ),
    }


def get_snapshot(db: Session, guest_id: str, session_id: str, settings: Settings | None = None) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    return build_session_snapshot(db, session, settings)


# ---------------------------------------------------------------------------
# S3/S4: pause and resume
# ---------------------------------------------------------------------------

def pause_interview(db: Session, guest_id: str, session_id: str, expected_version: int) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    _check_version(session, expected_version)
    if session.status != "awaiting_answer":
        raise AppError(409, "CANNOT_PAUSE", "当前阶段不能暂停", retryable=False, currentVersion=session.version)
    now = now_ms()
    session.status = "paused"
    session.paused_at = now
    session.version += 1
    session.updated_at = now
    append_event(db, session, "session.updated", {"sessionId": session.id, "status": "paused", "version": session.version, "turn": session.turn, "elapsedMs": compute_elapsed_ms(session, now)})
    return {"id": session.id, "status": session.status, "version": session.version, "elapsedMs": compute_elapsed_ms(session, now)}


def resume_interview(db: Session, guest_id: str, session_id: str, expected_version: int) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    _check_version(session, expected_version)
    if session.status != "paused":
        raise AppError(409, "NOT_PAUSED", "当前面试未暂停", retryable=False, currentVersion=session.version)
    now = now_ms()
    if session.paused_at is not None:
        session.total_paused_ms += max(0, now - session.paused_at)
    session.paused_at = None
    session.status = "awaiting_answer"
    session.version += 1
    session.updated_at = now
    elapsed = compute_elapsed_ms(session, now)
    append_event(db, session, "session.updated", {"sessionId": session.id, "status": "awaiting_answer", "version": session.version, "turn": session.turn, "currentQuestionId": session.current_question_id, "elapsedMs": elapsed})
    return {"id": session.id, "status": session.status, "version": session.version, "currentQuestionId": session.current_question_id, "elapsedMs": elapsed, "serverTime": now}

# ---------------------------------------------------------------------------
# Snapshot freeze and S5 end
# ---------------------------------------------------------------------------

def freeze_session_snapshot(db: Session, session: InterviewSession) -> SessionSnapshot:
    if session.snapshot_id:
        existing = db.get(SessionSnapshot, session.snapshot_id)
        if existing is not None:
            return existing
    messages = list(db.execute(select(Message).where(Message.session_id == session.id).order_by(Message.seq)).scalars().all())
    answers = list(db.execute(select(Answer).where(Answer.session_id == session.id)).scalars().all())
    steps = _steps(db, session.id)
    from .rubric import get_rubric
    from .assessment_receipts import VERSION, ARCHIVE_SHA256, RUBRIC_SHA256
    if session.rubric_version == "practice-model-v1":
        rubric = {"rubricVersion":session.rubric_version}
    elif session.rubric_version == VERSION:
        rubric = {"rubricVersion": VERSION, "archiveSha256": ARCHIVE_SHA256, "memberSha256": RUBRIC_SHA256}
    else:
        rubric = get_rubric(db, session.rubric_version) or active_rubric_for_job(db, session.job_id)
    questions: list[dict[str, Any]] = []
    for step in steps:
        q = get_question(db, step.question_id, session.question_bank_version)
        if q is not None:
            questions.append(
                {
                    "id": q.id,
                    "questionType": q.question_type,
                    "difficulty": q.difficulty,
                    "knowledgeModule": q.knowledge_module,
                    "question": q.question,
                    "referenceAnswer": q.reference_answer,
                    "scoringPoints": q.scoring_points,
                    "followUpHints": q.follow_up_hints,
                    "sourceRefs": q.source_refs,
                }
            )
    payload: dict[str, Any] = {
        "schemaVersion": "snapshot-v1",
        "session": {
            "id": session.id,
            "jobId": session.job_id,
            "status": "ended",
            "sessionVersion": session.version,
            "throughSeq": session.last_seq,
            "answered": session.answered,
            "skipped": session.skipped,
            "startedAt": session.started_at,
            "endedAt": session.ended_at,
            "endReason": session.end_reason,
            "questionBankVersion": session.question_bank_version,
            "rubricVersion": session.rubric_version,
            "knowledgeVersion": session.knowledge_version,
        },
        "steps": [
            {
                "index": s.index,
                "stage": s.stage,
                "questionId": s.question_id,
                "questionType": s.question_type,
                "status": s.status,
                "outcome": s.outcome,
                "followUpDone": bool(s.follow_up_done),
                "answerMessageId": s.answer_message_id,
            }
            for s in steps
        ],
        "questions": questions,
        "messages": [
            {
                "messageId": m.id,
                "seq": m.seq,
                "role": m.role,
                "text": m.final_text if m.final_text is not None else m.text,
                "originalText": m.original_text,
                "finalText": m.final_text if m.final_text is not None else m.text,
                "finalTextSha256": m.final_text_sha256,
                "at": m.at,
                "mainIndex": m.main_index,
                "questionId": m.question_id,
                "parentQuestionId": m.parent_question_id,
                "followUp": bool(m.follow_up),
                "modality": m.modality,
                "answerRevision": m.answer_revision,
                "generationId": m.generation_id,
            }
            for m in messages
        ],
        "answers": [
            {
                "answerId": a.id,
                "messageId": a.message_id,
                "questionId": a.question_id,
                "parentQuestionId": a.parent_question_id,
                "mainIndex": a.main_index,
                "modality": a.modality,
                "finalText": a.final_text,
                "finalTextSha256": a.final_text_sha256,
                "answerRevision": a.answer_revision,
                "createdAt": a.created_at,
            }
            for a in answers
        ],
        "rubric": rubric,
    }
    snapshot_hash = sha256_json(payload)
    snap = SessionSnapshot(
        id=new_id("snap"),
        session_id=session.id,
        session_version=session.version,
        through_seq=session.last_seq,
        snapshot_hash=snapshot_hash,
        payload=payload,
        question_bank_version=session.question_bank_version,
        rubric_version=session.rubric_version,
        knowledge_version=session.knowledge_version,
        created_at=now_ms(),
    )
    db.add(snap)
    db.flush()
    session.snapshot_id = snap.id
    return snap


def _end_response(db: Session, session: InterviewSession) -> dict[str, Any]:
    task_id = None
    if session.report_id:
        t = db.execute(
            select(BackgroundTask).where(
                BackgroundTask.kind == "report", BackgroundTask.ref_id == session.report_id
            )
        ).scalar_one_or_none()
        task_id = t.id if t is not None else None
    return {
        "id": session.id,
        "status": "ended",
        "endedAt": session.ended_at,
        "version": session.version,
        "answered": session.answered,
        "skipped": session.skipped,
        "reportStatus": session.report_status,
        "reportId": session.report_id,
        "snapshotId": session.snapshot_id,
        "reportTaskId": task_id,
        "sessionVersion": session.version,
        "throughSeq": session.last_seq,
    }


def end_interview(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    expected_version: int,
    reason: str,
) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    if session.status == "ended":
        return _end_response(db, session)
    _check_version(session, expected_version)
    now = now_ms()

    # Any in-flight generation is superseded by the terminal transition.
    if session.last_generation_id:
        gen = db.get(Generation, session.last_generation_id)
        if gen is not None and gen.status in ("pending", "running"):
            gen.status = "cancelled"
            gen.updated_at = now
            gen.completed_at = now
            db.execute(
                update(BackgroundTask)
                .where(BackgroundTask.kind == "generation", BackgroundTask.ref_id == gen.id, BackgroundTask.status.in_(["pending", "running"]))
                .values(status="cancelled", updated_at=time.time())
            )
    if session.paused_at is not None:
        session.total_paused_ms += max(0, now - session.paused_at)
        session.paused_at = None
    session.status = "ended"
    session.ended_at = now
    session.end_reason = reason
    session.version += 1
    session.updated_at = now
    db.flush()

    snap = freeze_session_snapshot(db, session)
    if session.answered == 0:
        session.report_status = "insufficient_data"
        session.report_id = None
    else:
        report = Report(
            id=new_id("rep"),
            session_id=session.id,
            status="pending",
            report_version=1,
            session_version=session.version,
            snapshot_id=snap.id,
            rubric_version=session.rubric_version,
            knowledge_version=session.knowledge_version,
            question_bank_version=session.question_bank_version,
            error_code=None,
            error_message=None,
            retryable=False,
            error_request_id=None,
            verification_summary=None,
            created_at=now,
            updated_at=now,
            published_at=None,
        )
        db.add(report)
        session.report_id = report.id
        session.report_status = "pending"
        db.add(
            BackgroundTask(
                id=new_id("task"),
                kind="report",
                ref_id=report.id,
                session_id=session.id,
                status="pending",
                attempts=0,
                max_attempts=1 if session.rubric_version in ("v1.2.1","practice-model-v1") else settings.report_max_attempts,
                next_run_at=time.time(),
                lease_until=None,
                last_error=None,
                created_at=time.time(),
                updated_at=time.time(),
            )
        )
    db.flush()
    append_event(
        db,
        session,
        "session.ended",
        {
            "sessionId": session.id,
            "status": "ended",
            "version": session.version,
            "endedAt": now,
            "answered": session.answered,
            "skipped": session.skipped,
            "reportStatus": session.report_status,
            "reportId": session.report_id,
            "snapshotId": session.snapshot_id,
        },
    )
    return _end_response(db, session)


# ---------------------------------------------------------------------------
# C1/C2: accept answer or skip under optimistic lock
# ---------------------------------------------------------------------------

def _new_generation_task(
    db: Session,
    settings: Settings,
    session: InterviewSession,
    *,
    trigger_type: str,
    trigger_message_id: str | None,
    question_id: str,
    version_before: int,
    retry_of: str | None = None,
) -> Generation:
    now = now_ms()
    gen = Generation(
        id=new_id("gen"),
        session_id=session.id,
        trigger_type=trigger_type,
        trigger_message_id=trigger_message_id,
        question_id=question_id,
        status="pending",
        decision=None,
        result_message_id=None,
        version_before=version_before,
        committed_version=None,
        retry_of=retry_of,
        error_code=None,
        error_message=None,
        retryable=False,
        error_request_id=None,
        attempts=0,
        created_at=now,
        updated_at=now,
        completed_at=None,
    )
    db.add(gen)
    db.add(
        BackgroundTask(
            id=new_id("task"),
            kind="generation",
            ref_id=gen.id,
            session_id=session.id,
            status="pending",
            attempts=0,
            max_attempts=settings.generation_max_attempts,
            next_run_at=time.time(),
            lease_until=None,
            last_error=None,
            created_at=time.time(),
            updated_at=time.time(),
        )
    )
    db.flush()
    return gen


def _validate_voice_confirmation(
    db: Session,
    *,
    guest_id: str,
    session: InterviewSession,
    confirmation_id: str | None,
    question_id: str,
    final_text: str,
    now: int,
) -> TranscriptionConfirmation:
    if not confirmation_id:
        raise AppError(422, "CONFIRMATION_REQUIRED", "语音回答必须提供确认凭据", retryable=False)
    conf = db.get(TranscriptionConfirmation, confirmation_id)
    if conf is None or conf.session_id != session.id or conf.guest_id != guest_id:
        raise AppError(404, "CONFIRMATION_NOT_FOUND", "确认凭据不存在或不可访问", retryable=False)
    if conf.revoked_at is not None or conf.consumed_message_id is not None:
        raise AppError(409, "CONFIRMATION_MISMATCH", "确认凭据已失效，请重新确认转写文本", retryable=False)
    if conf.expires_at <= now:
        raise AppError(410, "CONFIRMATION_EXPIRED", "确认凭据已过期，请重新确认", retryable=False)
    if conf.question_id != question_id or conf.final_text != final_text or conf.final_text_sha256 != sha256_text(final_text):
        raise AppError(409, "CONFIRMATION_MISMATCH", "最终文本与已确认的转写版本不一致", retryable=False)
    task = db.get(TranscriptionTask, conf.task_id)
    if (
        task is None
        or task.session_id != session.id
        or task.audio_id != conf.audio_id
        or task.question_id != question_id
        or task.status != "ready"
        or task.revision != conf.revision
    ):
        raise AppError(409, "CONFIRMATION_MISMATCH", "转写任务版本已变化", retryable=False)
    audio = db.get(AudioResource, conf.audio_id)
    if audio is None or audio.status != "uploaded" or audio.expires_at <= now:
        raise AppError(410, "CONFIRMATION_EXPIRED", "音频已过期，请重新录音", retryable=False)
    return conf


def submit_answer(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    question_id: str,
    turn: int,
    expected_version: int,
    modality: str,
    original_text: str | None,
    final_text: str,
    confirmation_id: str | None,
    confirm_for_teaching: bool = False,
) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    if session.rubric_version == "practice-model-v1" and not confirm_for_teaching:
        raise AppError(422,"PRACTICE_CONFIRM_REQUIRED","请确认提交这版答复用于本场模型反馈。",retryable=False)
    _check_turn(session, question_id, turn, expected_version)
    final = (final_text or "").strip()
    if not final or len(final) > settings.max_answer_chars:
        raise AppError(422, "INVALID_ANSWER", f"回答文本长度必须在 1–{settings.max_answer_chars} 字之间", retryable=False)
    now = now_ms()
    conf: TranscriptionConfirmation | None = None
    if modality == "voice":
        conf = _validate_voice_confirmation(
            db, guest_id=guest_id, session=session, confirmation_id=confirmation_id,
            question_id=question_id, final_text=final, now=now,
        )
        task = db.get(TranscriptionTask, conf.task_id)
        original = task.text if task is not None and task.text else (original_text or final)
    else:
        original = (original_text if original_text is not None and original_text.strip() else final)[: settings.max_answer_chars]

    seq = session.last_seq + 1
    msg_id = new_id("msg")
    current_step = _current_step(db, session)
    parent_qid = None
    if session.current_is_follow_up and current_step is not None:
        parent_qid = current_step.question_id
    message = Message(
        id=msg_id,
        session_id=session.id,
        seq=seq,
        role="candidate",
        text=final,
        at=now,
        main_index=session.current_main_index,
        question_id=question_id,
        parent_question_id=parent_qid,
        follow_up=bool(session.current_is_follow_up),
        generation_id=None,
        modality=modality,
        original_text=original,
        final_text=final,
        final_text_sha256=sha256_text(final),
        answer_revision=1,
        confirmation_id=confirmation_id if modality == "voice" else None,
    )
    db.add(message)
    db.add(
        Answer(
            id=new_id("ans"),
            session_id=session.id,
            message_id=msg_id,
            question_id=question_id,
            parent_question_id=parent_qid,
            main_index=session.current_main_index,
            modality=modality,
            original_text=original,
            final_text=final,
            final_text_sha256=sha256_text(final),
            answer_revision=1,
            confirmation_id=confirmation_id if modality == "voice" else None,
            created_at=now,
        )
    )
    db.flush()
    if conf is not None:
        conf.consumed_message_id = msg_id
    if current_step is not None:
        if session.current_is_follow_up:
            current_step.follow_up_done = True
        else:
            current_step.status = "answered"
            current_step.outcome = "answered"
            current_step.answer_message_id = msg_id

    session.turn += 1
    session.answered += 1
    session.version += 1
    session.status = "generating"
    session.last_seq = seq
    session.updated_at = now
    db.flush()
    gen = _new_generation_task(
        db, settings, session, trigger_type="answer", trigger_message_id=msg_id,
        question_id=question_id, version_before=session.version,
    )
    session.last_generation_id = gen.id
    accepted = append_event(db, session, "answer.accepted", {"sessionId": session.id, "messageId": msg_id, "seq": seq, "version": session.version, "turn": session.turn, "generationId": gen.id})
    if session.rubric_version == "practice-model-v1":
        from . import practice
        practice.confirmed_submit(db,session,message,accepted,gen,current_step)
    append_event(db, session, "reply.started", {"sessionId": session.id, "generationId": gen.id, "version": session.version})
    return {
        "messageId": msg_id,
        "seq": seq,
        "version": session.version,
        "turn": session.turn,
        "status": "generating",
        "generationId": gen.id,
    }


def skip_question(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    question_id: str,
    turn: int,
    expected_version: int,
) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    _check_turn(session, question_id, turn, expected_version)
    now = now_ms()
    current_step = _current_step(db, session)
    if session.current_is_follow_up:
        if current_step is not None:
            current_step.follow_up_done = True
    else:
        if current_step is not None:
            current_step.status = "skipped"
            current_step.outcome = "skipped"
        session.skipped += 1
    session.turn += 1
    session.version += 1
    session.status = "generating"
    session.updated_at = now
    db.flush()
    gen = _new_generation_task(
        db, settings, session, trigger_type="skip", trigger_message_id=None,
        question_id=question_id, version_before=session.version,
    )
    session.last_generation_id = gen.id
    append_event(db, session, "session.updated", {"sessionId": session.id, "status": "generating", "version": session.version, "turn": session.turn, "skipped": session.skipped, "generationId": gen.id, "elapsedMs": compute_elapsed_ms(session, now)})
    append_event(db, session, "reply.started", {"sessionId": session.id, "generationId": gen.id, "version": session.version})
    return {
        "turn": session.turn,
        "skipped": session.skipped,
        "version": session.version,
        "status": "generating",
        "generationId": gen.id,
    }

# ---------------------------------------------------------------------------
# C3/C4/C5 and read-side helpers
# ---------------------------------------------------------------------------

def list_messages(
    db: Session,
    guest_id: str,
    session_id: str,
    *,
    after_seq: int = 0,
    through_seq: int | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    own_session(db, guest_id, session_id)
    if after_seq < 0 or limit < 1 or limit > 100 or (through_seq is not None and through_seq < 0):
        raise AppError(400, "INVALID_CURSOR", "消息游标无效", retryable=False)
    stmt = select(Message).where(Message.session_id == session_id, Message.seq > after_seq)
    if through_seq is not None:
        stmt = stmt.where(Message.seq <= through_seq)
    rows = list(db.execute(stmt.order_by(Message.seq).limit(limit + 1)).scalars().all())
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_after = rows[-1].seq if rows else after_seq
    return {"items": [message_to_dict(m) for m in rows], "nextAfterSeq": next_after, "hasMore": has_more}


# Only malformed, missing, truncated or structurally invalid model replies qualify.
# Older rows only have a shared code: match the adapter's known safe diagnostics,
# not arbitrary errors, refusal, authorization or a failed semantic verification.
_RECOVERABLE_OUTPUT_CODES = frozenset({
    "MODEL_OUTPUT_EMPTY", "MODEL_OUTPUT_TRUNCATED", "MODEL_OUTPUT_MALFORMED", "MODEL_OUTPUT_SHAPE",
})
_LEGACY_OUTPUT_MESSAGES = frozenset({
    "模型未返回 JSON 内容", "模型输出的 JSON 格式非法", "模型必须返回单个 JSON 对象", "模型输出包含非有限数值",
})


def _recoverable_output(gen):
    return (gen.error_code in _RECOVERABLE_OUTPUT_CODES or
            (gen.error_code == "MODEL_INVALID_JSON" and gen.error_message in _LEGACY_OUTPUT_MESSAGES))


def _answer_output_recovery(db, session, gen):
    if (session.status != "generation_failed" or session.last_generation_id != gen.id
        or gen.status != "failed" or not _recoverable_output(gen)
        or gen.question_id != session.current_question_id):
        return None
    root = gen if gen.trigger_type == "answer" else (db.get(Generation, gen.retry_of)
            if gen.trigger_type == "retry" and gen.retry_of else None)
    if (not root or root.trigger_type != "answer" or root.retry_of or root.session_id != session.id
        or root.trigger_message_id != gen.trigger_message_id or root.question_id != gen.question_id):
        return None
    msg = db.get(Message, root.trigger_message_id) if root.trigger_message_id else None
    if (not msg or msg.session_id != session.id or msg.role != "candidate" or msg.main_index != session.current_main_index
        or msg.question_id != gen.question_id):
        return None
    return {"canRetry": gen.id == root.id, "canContinue": True}


def get_generation(db: Session, guest_id: str, session_id: str, generation_id: str) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    gen = db.get(Generation, generation_id)
    if gen is None or gen.session_id != session.id:
        raise AppError(404, "GENERATION_NOT_FOUND", "回复任务不存在或不可访问", retryable=False)
    body: dict[str, Any] = {
        "generationId": gen.id,
        "status": gen.status,
        "version": gen.committed_version if gen.committed_version is not None else session.version,
    }
    if gen.decision is not None:
        body["decision"] = gen.decision
    if gen.result_message_id:
        msg = db.get(Message, gen.result_message_id)
        if msg is not None:
            body["message"] = message_to_dict(msg)
    if gen.status == "failed":
        body["error"] = {
            "code": gen.error_code or "GENERATION_FAILED",
            "message": gen.error_message or "本轮生成失败",
            "requestId": gen.error_request_id or "",
            "retryable": bool(gen.retryable),
        }
    recovery = _answer_output_recovery(db, session, gen) if gen.status == "failed" else None
    if recovery:
        body["emptyReplyRecovery"] = recovery
        body["error"]["retryable"] = recovery["canRetry"]
    if gen.status == "cancelled":
        body["error"] = {
            "code": "GENERATION_CANCELLED",
            "message": "任务已取消",
            "requestId": gen.error_request_id or "",
            "retryable": False,
        }
    return body


def retry_generation(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    generation_id: str,
    expected_version: int,
    continue_plan: bool = False,
) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    gen = db.get(Generation, generation_id)
    if gen is None or gen.session_id != session.id:
        raise AppError(404, "GENERATION_NOT_FOUND", "回复任务不存在或不可访问", retryable=False)
    if session.version != expected_version:
        raise AppError(409, "STALE_TURN", "问题或版本已改变，请刷新会话", retryable=False, currentVersion=session.version)
    if session.status != "generation_failed" or session.last_generation_id != gen.id or gen.status != "failed":
        raise AppError(409, "GENERATION_SUPERSEDED", "当前问题已经变化", retryable=False, currentVersion=session.version)
    recovery = _answer_output_recovery(db, session, gen)
    if continue_plan:
        if not recovery or not recovery["canContinue"]:
            raise AppError(409, "PLAN_CONTINUATION_NOT_AVAILABLE", "当前失败不允许跳过追问。", retryable=False)
    elif (not (recovery["canRetry"] if recovery else gen.retryable)
          or (gen.retry_of and (prior := db.get(Generation, gen.retry_of)) is not None
              and _recoverable_output(prior))):
        raise AppError(409, "GENERATION_NOT_RETRYABLE", "该失败不可重试", retryable=False, currentVersion=session.version)
    now = now_ms()
    session.status = "generating"
    session.version += 1
    session.updated_at = now
    db.flush()
    new_gen = _new_generation_task(
        db, settings, session,
        trigger_type="continue_plan" if continue_plan else "retry",
        trigger_message_id=gen.trigger_message_id,
        question_id=gen.question_id or session.current_question_id or "",
        version_before=session.version,
        retry_of=gen.id,
    )
    session.last_generation_id = new_gen.id
    if continue_plan:
        append_event(db, session, "reply.follow_up_waived", {"sessionId":session.id, "failedGenerationId":gen.id,
                     "generationId":new_gen.id, "answerMessageId":gen.trigger_message_id, "version":session.version})
    append_event(db, session, "reply.started", {"sessionId": session.id, "generationId": new_gen.id, "retryOf": gen.id, "version": session.version})
    return {"generationId": new_gen.id, "retryOf": gen.id, "version": session.version, "status": "pending"}


def list_events(db: Session, guest_id: str, session_id: str, after_event_id: int = 0) -> tuple[InterviewSession, list[SessionEvent]]:
    session = own_session(db, guest_id, session_id)
    rows = list(
        db.execute(
            select(SessionEvent)
            .where(SessionEvent.session_id == session.id, SessionEvent.id > after_event_id)
            .order_by(SessionEvent.id)
        ).scalars().all()
    )
    return session, rows


def get_report_status(db: Session, guest_id: str, session_id: str) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    if session.status != "ended":
        raise AppError(409, "SESSION_ACTIVE", "面试尚未结束", retryable=False, currentVersion=session.version)
    from .assessment_receipts import REVOKE, VERSION, latest
    if session.rubric_version == VERSION and latest(db, session.id, REVOKE):
        return {"sessionId": session.id, "status": "insufficient_data"}
    raw_status = session.report_status or "insufficient_data"
    status = "pending" if raw_status in ("generating", "verifying", "pending") else raw_status
    body: dict[str, Any] = {"sessionId": session.id, "status": status}
    if status == "ready" and session.report_id:
        body["reportId"] = session.report_id
    if status == "pending":
        body["retryAfterMs"] = 1500
    if status == "failed" or status == "review_required":
        report = db.get(Report, session.report_id) if session.report_id else None
        if report is not None:
            body["reportId"] = report.id
            body["error"] = {
                "code": report.error_code or "REPORT_FAILED",
                "message": report.error_message or "报告生成失败",
                "requestId": report.error_request_id or "",
                "retryable": bool(report.retryable),
            }
    return body


def get_published_report(db: Session, guest_id: str, session_id: str, report_id: str) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    if session.status != "ended":
        raise AppError(409, "REPORT_NOT_READY", "报告尚未就绪", retryable=True, retryAfterMs=1500)
    report = db.get(Report, report_id)
    if report is None or report.session_id != session.id or session.report_id != report.id:
        raise AppError(404, "REPORT_NOT_FOUND", "报告不存在或不可访问", retryable=False)
    from .assessment_receipts import REVOKE, VERSION, latest
    if session.rubric_version == VERSION and latest(db, session.id, REVOKE):
        raise AppError(409, "REPORT_NOT_READY", "本场证据有撤回，报告不可查看。", retryable=False)
    if os.environ.get("ZHIMIAN_FROZEN_RUBRIC_ZIP") and report.rubric_version != "v1.2.1":
        raise AppError(409, "ASSESSMENT_LEGACY_DISABLED", "此会话未使用冻结评分，不提供旧版结果。", retryable=False)
    if report.status != "ready":
        raise AppError(409, "REPORT_NOT_READY", "报告尚未就绪", retryable=True, retryAfterMs=1500)
    version = db.execute(
        select(ReportVersion)
        .where(ReportVersion.report_id == report.id, ReportVersion.status == "published")
        .order_by(ReportVersion.version.desc())
    ).scalars().first()
    if version is None:
        raise AppError(409, "REPORT_NOT_READY", "报告尚未发布", retryable=True, retryAfterMs=1500)

    raw = copy.deepcopy(version.content)
    if not isinstance(raw, dict):
        raise AppError(503, "REPORT_INTEGRITY_FAILED", "报告完整性校验失败，已阻止返回", retryable=False)
    integrity = raw.get("integrity")
    if not isinstance(integrity, dict) or integrity.get("algorithm") != "sha256":
        raise AppError(503, "REPORT_INTEGRITY_FAILED", "报告完整性校验失败，已阻止返回", retryable=False)
    claimed_hash = integrity.get("contentHash")
    body_without_integrity = dict(raw)
    body_without_integrity.pop("integrity", None)
    computed_hash = sha256_json(body_without_integrity)
    if (
        not isinstance(claimed_hash, str)
        or computed_hash != version.content_hash
        or computed_hash != claimed_hash
        or raw.get("reportId") != report.id
        or raw.get("sessionId") != session.id
    ):
        raise AppError(503, "REPORT_INTEGRITY_FAILED", "报告完整性校验失败，已阻止返回", retryable=False)

    dimensions = []
    for item in raw.get("dimensions") or []:
        if not isinstance(item, dict):
            raise AppError(503, "REPORT_INTEGRITY_FAILED", "报告完整性校验失败，已阻止返回", retryable=False)
        dimensions.append({k: item.get(k) for k in ("key", "label", "score", "rationale", "messageIds", "evidenceIds")})
    suggestions = []
    for item in raw.get("suggestions") or []:
        if not isinstance(item, dict):
            raise AppError(503, "REPORT_INTEGRITY_FAILED", "报告完整性校验失败，已阻止返回", retryable=False)
        suggestions.append({k: item.get(k) for k in ("dimension", "action", "acceptance")})
    return {
        "reportId": raw.get("reportId"),
        "sessionId": raw.get("sessionId"),
        "jobId": raw.get("jobId"),
        "sessionVersion": raw.get("sessionVersion"),
        "rubricVersion": raw.get("rubricVersion"),
        "generatedAt": raw.get("generatedAt"),
        "status": raw.get("status"),
        "scale": raw.get("scale"),
        "overallScore": raw.get("overallScore"),
        "summary": raw.get("summary"),
        "dimensions": dimensions,
        "strengths": raw.get("strengths") or [],
        "weaknesses": raw.get("weaknesses") or [],
        "suggestions": suggestions,
    }
