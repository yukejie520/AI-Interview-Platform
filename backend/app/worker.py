"""Durable in-process background worker for generation, ASR and report tasks.

Every external await (LLM, Embedding, ASR) runs outside any database
transaction. Each database phase is short, uses the write session factory and
has bounded BUSY retries.
"""
from __future__ import annotations

import asyncio
import os
import copy
import logging
import time
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from .agent.evaluator import generate_claims
from .agent.guard import verify_claims
from .agent.report_builder import ReportAssemblyError, assemble_and_publish
from .agent.scoring import score_report
from .config import Settings
from .db import SessionProvider, run_in_transaction
from .errors import AppError
from .ids import new_id, now_ms
from .llm import LLMClient
from .models import (
    BackgroundTask,
    Claim,
    ClaimEvidence,
    InterviewSession,
    Report,
    ReportVersion,
    SessionSnapshot,
    TranscriptionTask,
    VerificationRecord,
)
from .rag.service import RagService
from .services.audio_service import transcribe_with_provider
from .services.decision_service import DecisionService
from .services.interview_service import append_event
from .services.rubric import active_rubric_for_job
from .services.task_lease import (
    LeaseLostError,
    TaskLease,
    DB_NOW,
    claim,
    release_lease,
    renew_lease,
    require_lease,
)

logger = logging.getLogger(__name__)


class HeartbeatPoolShutdownError(RuntimeError):
    pass


@dataclass
class Renewal:
    key: tuple[str, int]
    operation: Callable
    future: Future = field(default_factory=Future)
    abandoned: threading.Event = field(default_factory=threading.Event)


class HeartbeatPool:
    """Application-owned. Only the real worker can retire a running key."""
    workers = capacity = 4

    def __init__(self):
        self._cv = threading.Condition()
        self._queue = deque()
        self._outstanding = {}
        self._threads = []
        self.closing = False

    def submit(self, key, operation):
        with self._cv:
            if self.closing or key in self._outstanding or len(self._queue) >= self.capacity:
                return None
            if not self._threads:
                for i in range(self.workers):
                    thread = threading.Thread(target=self._run, name=f"zhimian-heartbeat-{id(self)}-{i}")
                    thread.start()
                    self._threads.append(thread)
            work = Renewal(key, operation)
            self._outstanding[key] = work
            self._queue.append(work)
            self._cv.notify()
            return work

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self.closing or self._queue)
                if self.closing:
                    return
                work = self._queue.popleft()
                if not work.future.set_running_or_notify_cancel():
                    del self._outstanding[work.key]
                    continue
            try:
                result = work.operation(work)
            except BaseException as exc:
                work.future.set_exception(exc)
            else:
                work.future.set_result(result)
            finally:
                with self._cv:
                    del self._outstanding[work.key]
                del work

    def abandon(self, work):
        with self._cv:
            work.abandoned.set()
            if work in self._queue:
                self._queue.remove(work)
                del self._outstanding[work.key]
                work.future.cancel()

    def begin_shutdown(self):
        with self._cv:
            self.closing = True
            for work in list(self._outstanding.values()):
                self.abandon(work)
            self._cv.notify_all()

    async def aclose(self, timeout=15.0):
        self.begin_shutdown()
        end = time.monotonic() + timeout
        while alive := [t.name for t in self._threads if t.is_alive()]:
            if time.monotonic() >= end:
                with self._cv:
                    keys = list(self._outstanding)
                message = f"heartbeat shutdown success=False RUNNING keys={keys} threads={alive}"
                logger.error(message)
                raise HeartbeatPoolShutdownError(message)
            await asyncio.sleep(.005)
        for thread in self._threads:
            thread.join()
        return {"success": True, "threads": len(self._threads)}


class TaskWorker:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        rag: RagService,
        llm: LLMClient,
        decision_service: DecisionService | None = None,
        *,
        read_session_factory: sessionmaker[Session] | None = None,
        executor: Any = None,
    ) -> None:
        self.settings = settings
        # One lazy pool per application, shared by workers using its write factory.
        self.heartbeat_pool = getattr(session_factory, "_heartbeat_pool", None)
        if self.heartbeat_pool is None:
            self.heartbeat_pool = session_factory._heartbeat_pool = HeartbeatPool()
        self.session_factory = session_factory
        self.read_session_factory = read_session_factory or session_factory
        self.executor = executor
        self.sessions = SessionProvider(
            self.read_session_factory,
            session_factory,
            executor=executor,
        )
        self.rag = rag
        self.llm = llm
        self.decision_service = decision_service or DecisionService(
            settings, session_factory, llm, executor=executor
        )
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._heartbeat_tasks: set[asyncio.Task] = set()
        self._last_lease: TaskLease | None = None

    def _write_tx(self, operation):
        return run_in_transaction(self.session_factory, operation)

    def _fenced_write_tx(self, lease: TaskLease, operation):
        def guarded(db: Session):
            require_lease(db, lease)
            return operation(db)

        return run_in_transaction(self.session_factory, guarded)

    async def _db_call(self, fn):
        """Run one self-contained synchronous DB unit off the event loop.

        Every ``fn`` creates/uses/closes its own Session inside the worker
        thread; no Session is ever shared across threads.
        """
        loop = asyncio.get_running_loop()
        if self.executor is not None:
            return await loop.run_in_executor(self.executor, fn)
        return await asyncio.to_thread(fn)

    def _release_lease_tx(self, lease: TaskLease) -> bool:
        if lease.lost:
            return False

        return self._write_tx(lambda db: release_lease(db, lease))

    async def _release_lease_on_cancel(self, lease: TaskLease) -> None:
        try:
            await asyncio.shield(self._db_call(lambda: self._release_lease_tx(lease)))
        except asyncio.CancelledError:
            # A second cancellation interrupted the executor wait; a short
            # synchronous fallback still prevents the task staying running.
            try:
                self._release_lease_tx(lease)
            except Exception:
                pass
        except Exception:
            pass

    def _heartbeat_limits(self):
        seconds = self.settings.worker_lease_seconds
        ms = min(self.settings.worker_heartbeat_sqlite_busy_timeout_ms, max(5, int(seconds * 20)))
        # Two waves (4 running + 4 queued), three attempts, 10/20ms backoff.
        bound = 2 * (3 * (ms / 1000 + .005) + .03) + .02
        margin = min(self.settings.worker_heartbeat_safety_margin_seconds, seconds * .25)
        return ms, bound, margin

    def _renew_lease_tx(self, lease: TaskLease, work=None) -> float:
        ms, _, _ = self._heartbeat_limits()

        # Snapshot identity before the factory can block. SQLite rejects stale
        # attempts; the original local latch still vetoes commit after the SQL.
        token = TaskLease(lease.task_id, lease.generation) if work and not lease.lost else lease

        def renew(db: Session) -> float:
            db.connection(execution_options={"zhimian_busy_timeout_ms": ms})
            until = renew_lease(db, token, lease_seconds=self.settings.worker_lease_seconds)
            if lease.lost or (work and work.abandoned.is_set()):
                raise LeaseLostError("abandoned before commit")
            return until

        return run_in_transaction(self.session_factory, renew, base_delay=.01, max_delay=.05)

    def _mark_lease_lost(
        self,
        lease: TaskLease,
        reason: str,
        parent_task: asyncio.Task | None,
    ) -> None:
        was_lost = lease.lost
        lease.mark_lost(reason)
        if not was_lost:
            logger.warning(
                "task lease lost task_id=%s generation=%s reason=%s",
                lease.task_id,
                lease.generation,
                reason,
            )
        if parent_task is not None and not parent_task.done():
            parent_task.cancel()

    async def _heartbeat_loop(
        self,
        lease: TaskLease,
        *,
        parent_task: asyncio.Task | None,
    ) -> None:
        lease_seconds = max(0.001, float(getattr(self.settings, "worker_lease_seconds", 120.0)))
        configured_interval = float(
            getattr(self.settings, "worker_heartbeat_interval_seconds", 15.0)
        )
        # Always heartbeats at least ~3 times per lease window so shorter custom
        # lease settings still receive renewals without extra configuration.
        interval = max(0.001, min(configured_interval, lease_seconds / 3.0))
        retry_delay = max(
            0.001,
            float(getattr(self.settings, "worker_heartbeat_retry_delay_seconds", 1.0)),
        )
        max_failures = max(
            1,
            int(getattr(self.settings, "worker_heartbeat_max_failures", 3)),
        )
        sleep_for = interval
        try:
            while not lease.lost:
                _, bound, margin = self._heartbeat_limits()
                cutoff = lease.deadline_monotonic - margin
                remaining = cutoff - time.monotonic()
                await asyncio.sleep(max(0, min(sleep_for, remaining - bound)))
                if lease.lost:
                    return
                start = time.monotonic()
                pool = self.heartbeat_pool
                if pool.closing or cutoff - start < bound:
                    self._mark_lease_lost(lease, "heartbeat budget exhausted or stopping", parent_task)
                    return
                try:
                    work = pool.submit((lease.task_id, lease.generation),
                                       lambda item: self._renew_lease_tx(lease, item))
                    if work is None:
                        raise RuntimeError("heartbeat capacity unavailable")
                    wrapped = asyncio.wrap_future(work.future)
                    # Consume late exceptions without cancelling the concurrent Future.
                    wrapped.add_done_callback(lambda f: None if f.cancelled() else f.exception())
                    try:
                        done, _ = await asyncio.wait({wrapped}, timeout=max(
                            0, min(start + bound, cutoff - .01) - time.monotonic()))
                    except asyncio.CancelledError:
                        pool.abandon(work)
                        raise
                    if (not done or pool.closing or work.abandoned.is_set() or lease.lost
                            or time.monotonic() >= min(start + bound, cutoff)):
                        pool.abandon(work)
                        self._mark_lease_lost(lease, "heartbeat timeout or abandoned", parent_task)
                        return
                    new_until = wrapped.result()
                except LeaseLostError as exc:
                    # Definitive: the atomic conditional UPDATE matched no
                    # current owner row. Stop external work and fail closed.
                    self._mark_lease_lost(lease, str(exc), parent_task)
                    return
                except Exception as exc:
                    # Transient DB error (BUSY retries already exhausted inside
                    # run_in_transaction, or another DB error). Do not declare
                    # ownership lost on the first failure; retry with bounded
                    # backoff and only stop after max consecutive failures.
                    lease.transient_failures += 1
                    logger.warning(
                        "task heartbeat transient failure task_id=%s generation=%s "
                        "failures=%s/%s error_type=%s",
                        lease.task_id,
                        lease.generation,
                        lease.transient_failures,
                        max_failures,
                        type(exc).__name__,
                    )
                    if lease.transient_failures >= max_failures:
                        self._mark_lease_lost(
                            lease,
                            "heartbeat failed "
                            f"{lease.transient_failures} consecutive times: "
                            f"{type(exc).__name__}: {str(exc)[:200]}",
                            parent_task,
                        )
                        return
                    sleep_for = min(
                        interval,
                        retry_delay * (2 ** (lease.transient_failures - 1)),
                    )
                    continue
                lease.transient_failures = 0
                lease.renew_count += 1
                lease.deadline_monotonic = start + lease_seconds
                lease.last_renewed_at = new_until - lease_seconds
                lease.lease_until = float(new_until)
                sleep_for = interval
        except asyncio.CancelledError:
            return

    async def _stop_heartbeat(self, heartbeat_task: asyncio.Task | None) -> None:
        if heartbeat_task is None:
            return
        if not heartbeat_task.done():
            heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                self._task.cancel()
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                did_work = await self.run_once()
                await asyncio.sleep(0.02 if did_work else self.settings.worker_poll_interval)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(max(self.settings.worker_poll_interval, 0.5))

    def _claim_task_lease(self, started: float | None = None) -> TaskLease | None:
        if started is None:
            started = time.monotonic()
        return self._write_tx(lambda db: claim(db, self.settings.worker_lease_seconds, started))

    def _claim_task(self) -> str | None:
        """Compatibility wrapper used by existing lease tests."""
        lease = self._claim_task_lease()
        return lease.task_id if lease is not None else None

    async def _claim_for_run(self) -> TaskLease | None:
        """Claim in the worker thread pool; if cancelled mid-claim, release late."""
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self.executor, self._claim_task_lease, time.monotonic())
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            def _release_late_claim(completed_future) -> None:
                try:
                    late_lease = completed_future.result()
                except BaseException:
                    return
                if late_lease is None:
                    return
                try:
                    self._release_lease_tx(late_lease)
                except Exception:
                    pass

            future.add_done_callback(_release_late_claim)
            raise

    def _read_task_meta(self, task_id: str) -> tuple[str, str] | None:
        with self.read_session_factory() as db:
            task = db.get(BackgroundTask, task_id)
            if task is None:
                return None
            return task.kind, task.ref_id

    async def _mark_unexpected_failure(self, lease: TaskLease, exc: Exception) -> None:
        def mark(db: Session) -> None:
            task = db.get(BackgroundTask, lease.task_id)
            if task is None:
                return
            now = DB_NOW
            attempts = task.attempts
            retryable = bool(getattr(exc, "retryable", True))
            if retryable and attempts < task.max_attempts:
                task.status = "pending"
                task.next_run_at = now + 1.0
                task.lease_until = None
                task.last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
            else:
                task.status = "failed"
                task.lease_until = None
                task.last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
            task.updated_at = now

        await self._db_call(lambda: self._fenced_write_tx(lease, mark))

    async def run_once(self) -> bool:
        lease = await self._claim_for_run()
        if lease is None:
            return False
        self._last_lease = lease
        task_id = lease.task_id
        kind: str | None = None
        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(lease, parent_task=asyncio.current_task()),
            name=f"zhimian-heartbeat-{task_id}",
        )
        self._heartbeat_tasks.add(heartbeat_task)
        try:
            try:
                meta = await self._db_call(lambda: self._read_task_meta(task_id))
                if meta is None:
                    return True
                kind, ref_id = meta
                if kind == "generation":
                    # DecisionService uses short fenced transactions and releases
                    # all DB state before awaiting the model.
                    await self.decision_service.execute_generation(
                        ref_id,
                        worker_task_id=task_id,
                        lease_generation=lease.generation,
                        worker_lease=lease,
                    )
                elif kind == "transcription":
                    await self._run_transcription_task(lease)
                elif kind == "report":
                    await self._run_report_task(lease)
                elif kind == "assessment_path":
                    await self._run_assessment_path(lease)
                elif kind == "teaching_retry":
                    await self._run_teaching_retry(lease)
                elif kind == "practice_teaching_retry":
                    from .services import practice_teaching_parts
                    await practice_teaching_parts.run(self, lease)
                else:
                    def fail_unknown(db: Session) -> None:
                        task = db.get(BackgroundTask, task_id)
                        if task is not None:
                            task.status = "failed"
                            task.lease_until = None
                            task.last_error = f"unknown task kind: {task.kind}"
                            task.updated_at = DB_NOW

                    await self._db_call(lambda: self._fenced_write_tx(lease, fail_unknown))
            except LeaseLostError:
                # A newer lease owner exists or heartbeat failed persistently;
                # discard late results silently and never release a newer lease.
                lease.mark_lost("fenced operation rejected: lease no longer current")
                return True
            except asyncio.CancelledError:
                if lease.lost:
                    # Heartbeat cancelled us because ownership was lost or the
                    # heartbeat could not be confirmed after bounded retries.
                    # Do not release/alter the task; leave it to lease expiry.
                    return True
                await self._stop_heartbeat(heartbeat_task)
                self._heartbeat_tasks.discard(heartbeat_task)
                await self._release_lease_on_cancel(lease)
                raise
            except Exception as exc:
                if lease.lost:
                    return True
                if kind == "report":
                    # One fenced transaction keeps task/report/session failure
                    # state atomic while the lease is still current.
                    try:
                        def fail_report(db: Session) -> None:
                            task = db.get(BackgroundTask, task_id)
                            if task is not None and task.kind == "report":
                                retryable = bool(getattr(exc, "retryable", True))
                                self._fail_report_for_task(
                                    db, task, "REPORT_INTERNAL_ERROR", "报告流水线发生内部错误", retryable
                                )

                        await self._db_call(lambda: self._fenced_write_tx(lease, fail_report))
                    except LeaseLostError:
                        lease.mark_lost("fenced report failure rejected: lease no longer current")
                        return True
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass
                else:
                    try:
                        await self._mark_unexpected_failure(lease, exc)
                    except LeaseLostError:
                        lease.mark_lost("fenced failure state rejected: lease no longer current")
                        return True
                    except Exception:
                        pass
            return True
        finally:
            await self._stop_heartbeat(heartbeat_task)
            self._heartbeat_tasks.discard(heartbeat_task)

    # ------------------------------------------------------------------
    # Transcription
    # ------------------------------------------------------------------
    async def _run_transcription_task(self, lease: TaskLease) -> None:
        from .models import AudioResource

        task_id = lease.task_id

        def prepare(db: Session) -> dict[str, Any] | None:
            task = db.get(BackgroundTask, task_id)
            if task is None:
                return None
            tr = db.get(TranscriptionTask, task.ref_id)
            if tr is None:
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW
                return None
            if tr.status == "ready" or (tr.status == "failed" and not tr.retryable):
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW
                return None
            now = now_ms()
            tr.status = "running"
            tr.attempts += 1
            tr.updated_at = now
            db.flush()
            audio = db.get(AudioResource, tr.audio_id)
            return {
                "trId": tr.id,
                "sessionId": tr.session_id,
                "audioId": tr.audio_id,
                "language": tr.language,
                "audio": SimpleNamespace(
                    id=audio.id,
                    filename=audio.filename,
                    content_type=audio.content_type,
                    storage_path=audio.storage_path,
                ) if audio is not None else None,
            }

        work = await self._db_call(lambda: self._fenced_write_tx(lease, prepare))
        if work is None:
            return

        # External ASR call runs with no database session or transaction open.
        outcome: dict[str, Any]
        if work["audio"] is None:
            outcome = {
                "kind": "app_error",
                "code": "AUDIO_EXPIRED",
                "message": "录音已失效，请重新录制",
                "retryable": False,
            }
        else:
            try:
                text = await transcribe_with_provider(self.settings, work["audio"], work["language"])
                outcome = {"kind": "ready", "text": text}
            except AppError as exc:
                outcome = {
                    "kind": "app_error",
                    "code": exc.code,
                    "message": exc.message,
                    "retryable": bool(exc.retryable),
                }
            except Exception as exc:
                outcome = {
                    "kind": "unexpected",
                    "errorType": type(exc).__name__,
                    "errorMessage": str(exc),
                }

        def apply(db: Session) -> None:
            task = db.get(BackgroundTask, task_id)
            if task is None:
                return
            tr = db.get(TranscriptionTask, work["trId"])
            if tr is None:
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW
                return
            if outcome["kind"] == "ready":
                tr.status = "ready"
                tr.text = outcome["text"]
                tr.revision += 1
                tr.error_code = None
                tr.error_message = None
                tr.retryable = False
                tr.completed_at = now_ms()
                tr.updated_at = now_ms()
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW
            elif outcome["kind"] == "app_error":
                retryable = bool(outcome["retryable"]) and task.attempts < task.max_attempts
                tr.error_code = outcome["code"]
                tr.error_message = outcome["message"]
                tr.retryable = bool(outcome["retryable"])
                tr.error_request_id = new_id("req")
                tr.updated_at = now_ms()
                if retryable:
                    tr.status = "pending"
                    task.status = "pending"
                    task.next_run_at = DB_NOW + 1.0
                    task.lease_until = None
                    task.last_error = f"{outcome['code']}: {outcome['message']}"
                else:
                    tr.status = "failed"
                    tr.completed_at = now_ms()
                    task.status = "failed"
                    task.lease_until = None
                    task.last_error = f"{outcome['code']}: {outcome['message']}"
                task.updated_at = DB_NOW
            else:
                tr.status = "failed"
                tr.error_code = "ASR_PROVIDER_ERROR"
                tr.error_message = "语音识别服务暂时不可用"
                tr.retryable = True
                tr.error_request_id = new_id("req")
                tr.updated_at = now_ms()
                tr.completed_at = now_ms()
                task.status = "failed"
                task.lease_until = None
                task.last_error = f"{outcome['errorType']}: {outcome['errorMessage']}"
                task.updated_at = DB_NOW

            session = db.get(InterviewSession, tr.session_id)
            if session is not None and session.status != "ended":
                append_event(
                    db,
                    session,
                    "asr.updated",
                    {
                        "sessionId": session.id,
                        "taskId": tr.id,
                        "audioId": tr.audio_id,
                        "status": tr.status,
                        "revision": tr.revision,
                    },
                )
            db.flush()

        await self._db_call(lambda: self._fenced_write_tx(lease, apply))

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------
    def _clear_report_drafts(self, db: Session, report_id: str) -> None:
        claim_ids = [c.id for c in db.execute(select(Claim).where(Claim.report_id == report_id)).scalars().all()]
        if claim_ids:
            db.execute(delete(ClaimEvidence).where(ClaimEvidence.claim_id.in_(claim_ids)))
        db.execute(delete(VerificationRecord).where(VerificationRecord.report_id == report_id))
        db.execute(delete(Claim).where(Claim.report_id == report_id))
        db.execute(delete(ReportVersion).where(ReportVersion.report_id == report_id))

    def _fail_report_for_task(self, db: Session, task: BackgroundTask, code: str, message: str, retryable: bool) -> None:
        report = db.get(Report, task.ref_id)
        now = now_ms()
        if report is not None:
            report.status = "failed"
            report.error_code = code
            report.error_message = message[:1000]
            report.retryable = retryable
            report.error_request_id = new_id("req")
            report.updated_at = now
            session = db.get(InterviewSession, report.session_id)
            if session is not None:
                session.report_status = "failed"
        if retryable and task.attempts < task.max_attempts:
            task.status = "pending"
            task.next_run_at = DB_NOW + 1.0
            task.lease_until = None
        else:
            task.status = "failed"
            task.lease_until = None
        task.last_error = f"{code}: {message}"
        task.updated_at = DB_NOW

    def _set_insufficient(
        self,
        db: Session,
        task: BackgroundTask,
        session: InterviewSession,
        report: Report,
        verification_summary: dict[str, Any] | None = None,
    ) -> None:
        report.status = "insufficient_data"
        report.verification_summary = verification_summary
        report.updated_at = now_ms()
        session.report_status = "insufficient_data"
        task.status = "completed"
        task.lease_until = None
        task.updated_at = DB_NOW

    async def _run_assessment_path(self, lease: TaskLease) -> None:
        from .services import assessment_path as bridge
        def prepare(db):
            task = db.get(BackgroundTask, lease.task_id)
            return bridge.read(db, task) if task is not None and task.kind == "assessment_path" else None
        data = await self._db_call(lambda: self._fenced_write_tx(lease, prepare))
        proof = None
        if data:
            try:
                proof = await bridge.review(self.llm, data)
            except Exception:
                proof = None
        def finish(db):
            task = db.get(BackgroundTask, lease.task_id)
            if task is not None and task.kind == "assessment_path":
                bridge.finish(db, task, data, proof)
        await self._db_call(lambda: self._fenced_write_tx(lease, finish))

    async def _run_teaching_retry(self, lease: TaskLease) -> None:
        from .services import teaching_feedback as coaching
        def prepare(db):
            return coaching.retry_packet(db, db.get(BackgroundTask, lease.task_id))
        try:
            packet = await self._db_call(lambda: self._fenced_write_tx(lease, prepare))
            result = await coaching.generate(self.llm, packet) if packet else coaching.empty("AUTHORITY_CHANGED")
        except (AppError, KeyError, TypeError, ValueError):
            packet, result = None, coaching.empty("AUTHORITY_CHANGED")
        def finish(db):
            coaching.finish_retry(db, db.get(BackgroundTask, lease.task_id), packet, result)
        await self._db_call(lambda: self._fenced_write_tx(lease, finish))

    async def _run_frozen_report_task(self, lease, prepared, coaching_packet) -> None:
        from .services import frozen_report as pilot, teaching_feedback
        # Separate one-shot coaching. This output is never included in the frozen ledger.
        try:
            coaching = await teaching_feedback.generate(self.llm, coaching_packet)
        except Exception:
            coaching = teaching_feedback.empty("MODEL_FAILED")
        coaching = teaching_feedback.bound(coaching, coaching_packet)
        # Make ready coaching visible while the longer formal verification runs.
        # Rebind under the same lease without changing report status or issuing a ReportVersion.
        if coaching_packet.get("status") != "unavailable":
            def expose_coaching(db):
                task = db.get(BackgroundTask, lease.task_id)
                report = db.get(Report, task.ref_id) if task is not None else None
                session = db.get(InterviewSession, task.session_id) if task is not None else None
                snapshot = db.get(SessionSnapshot, report.snapshot_id) if report is not None else None
                if session is None or snapshot is None or report is None:
                    return
                try:
                    if teaching_feedback.capture(db, session, snapshot, report, task) == coaching_packet:
                        report.verification_summary = {**(report.verification_summary or {}), "teachingFeedback": coaching}
                except Exception:
                    return
            await self._db_call(lambda: self._fenced_write_tx(lease, expose_coaching))
        try:
            state, calc, evidence = await pilot.assess(self.llm, prepared)
        except Exception:
            state, calc, evidence = "FAILED", {"diagnostics": [{"phase": "worker", "codes": {"UNEXPECTED_FAILURE": 1}}]}, {}
        def finish(db):
            task = db.get(BackgroundTask, lease.task_id)
            report = db.get(Report, task.ref_id) if task is not None else None
            session = db.get(InterviewSession, task.session_id) if task is not None else None
            snapshot = db.get(SessionSnapshot, report.snapshot_id) if report is not None else None
            if task is None or report is None:
                return
            if session is None or snapshot is None:
                self._fail_report_for_task(db, task, "ASSESSMENT_SNAPSHOT_FAILED", "冻结评分快照不匹配。", False)
                return
            try:
                reread = pilot.capture(db, session, snapshot, report, task)
            except Exception:
                self._fail_report_for_task(db, task, "ASSESSMENT_AUTHORITY_FAILED", "权威证据无法独立重取。", False)
                return
            # Not a public ReportVersion: preserve only vetted per-atom references
            # on the existing internal row, without original model/answer text or any scores.
            diagnostic = {"rubricVersion": "v1.2.1", "admittedAtomRecords": len(evidence),
                          "snapshotHash": prepared.get("snapshotHash"),
                          "packetSha256": pilot.sha256_json(prepared),
                          "admittedSource": ("deepseek_double_review_r2" if evidence and
                                             state in ("FAILED", "INSUFFICIENT") else None),
                          "eligibleDimensions": [axis for axis, item in (calc or {}).get("dimensions", {}).items()
                                                 if item.get("score") is not None],
                          "admittedAtoms": [
                              {"atom": atom, "root": item["root"], "state": item["status"],
                               "proof": item["proof"], "independentProof": item["independentProof"],
                               "closure": item["closure"], "traces": item["traces"]}
                              for atom, item in sorted(evidence.items())
                          ],
                          "assessmentDiagnostics": (calc or {}).get("diagnostics", [])}
            if coaching.get("status") == "ready":
                try:
                    coaching_now = teaching_feedback.capture(db, session, snapshot, report, task)
                except Exception:
                    coaching_now = None
                diagnostic["teachingFeedback"] = (coaching if coaching_now == coaching_packet
                                                  else teaching_feedback.empty("AUTHORITY_CHANGED"))
            else:
                diagnostic["teachingFeedback"] = coaching
            if reread != prepared:
                report.verification_summary = {"assessmentDiagnostics": [{"phase": "authority_reread",
                    "codes": {"SNAPSHOT_CHANGED": 1}}]}
                self._fail_report_for_task(db, task, "ASSESSMENT_AUTHORITY_CHANGED", "权威快照已变化，未发布分数。", False)
                return
            if state == "FAILED":
                report.verification_summary = diagnostic
                self._fail_report_for_task(db, task, "ASSESSMENT_VERIFICATION_FAILED", "独立核验未完成，未发布分数。", False)
                return
            if state == "BLOCKED":
                report.verification_summary = diagnostic
                self._fail_report_for_task(db, task, "ASSESSMENT_VERIFIER_BLOCKED", "未启用或未授权正式核验；可回看本人作答，不生成分数。", False)
                return
            if state == "INSUFFICIENT":
                self._set_insufficient(db, task, session, report, verification_summary=diagnostic)
                return
            if not reread["allow"] or not calc or os.environ.get("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED") != "1":
                self._fail_report_for_task(db, task, "ASSESSMENT_AUTHORIZATION_CHANGED", "授权状态已变化，未发布。", False)
                return
            try:
                pilot.publish(db, snapshot, report, reread, calc, evidence)
                report.verification_summary = {**(report.verification_summary or {}),
                                               "teachingFeedback": diagnostic["teachingFeedback"]}
            except Exception:
                self._fail_report_for_task(db, task, "ASSESSMENT_PUBLICATION_FAILED", "未能核验最终报告，未发布。", False)
                return
            session.report_status, task.status, task.lease_until, task.updated_at = "ready", "completed", None, DB_NOW
        await self._db_call(lambda: self._fenced_write_tx(lease, finish))

    async def _run_practice_coaching(self, lease, packet) -> None:
        """No formal assessor or report publication is called for bank practice."""
        from .services import teaching_feedback as coaching
        try:
            result = await coaching.generate(self.llm, packet)
        except Exception:
            result = coaching.empty("MODEL_FAILED")

        def finish(db):
            task = db.get(BackgroundTask, lease.task_id)
            report = db.get(Report, task.ref_id) if task else None
            s = db.get(InterviewSession, task.session_id) if task else None
            snap = db.get(SessionSnapshot, report.snapshot_id) if report else None
            if not (task and report and s and snap):
                if task:
                    self._fail_report_for_task(db, task, "PRACTICE_SNAPSHOT_MISSING", "练习快照无法核对。", False)
                return
            try:
                still = coaching.capture(db, s, snap, report, task)
            except (AppError, AttributeError, KeyError, TypeError, ValueError):
                still = None
            feedback = coaching.bound(result, packet) if still == packet else coaching.empty("AUTHORITY_CHANGED")
            self._set_insufficient(db, task, s, report, {"teachingFeedback": feedback})
        await self._db_call(lambda: self._fenced_write_tx(lease, finish))

    async def _run_report_task(self, lease: TaskLease) -> None:
        task_id = lease.task_id

        def prepare(db: Session) -> dict[str, Any] | None:
            task = db.get(BackgroundTask, task_id)
            if task is None:
                return None
            report = db.get(Report, task.ref_id)
            if report is None:
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW
                return None
            if report.status in ("ready", "insufficient_data"):
                task.status = "completed"
                task.lease_until = None
                task.updated_at = DB_NOW
                return None
            session = db.get(InterviewSession, report.session_id)
            snapshot = db.get(SessionSnapshot, report.snapshot_id) if report.snapshot_id else None
            if session is None or snapshot is None:
                self._fail_report_for_task(db, task, "SNAPSHOT_NOT_FOUND", "会话快照不存在", False)
                return None
            from .services import assessment_receipts as authority, frozen_report as pilot, teaching_feedback
            from .services import practice
            modes = (report.rubric_version, session.rubric_version, snapshot.rubric_version)
            if practice.VERSION in modes:
                from .services import practice_teaching_parts as parts
                if modes == (practice.VERSION,) * 3 and parts.active(db, session, report):
                    return {"practiceParts": True}
                if task.attempts != 1 or modes != (practice.VERSION,) * 3:
                    self._fail_report_for_task(db, task, "PRACTICE_AUTHORITY_FAILED", "练习报告与快照不一致。", False)
                    return None
                try:
                    packet = teaching_feedback.capture(db, session, snapshot, report, task)
                except (AppError, AttributeError, KeyError, TypeError, ValueError):
                    packet = teaching_feedback.empty("AUTHORITY_CHANGED")
                return {"practice": packet}
            if report.rubric_version == authority.VERSION or session.rubric_version == authority.VERSION:
                try:
                    if task.attempts != 1 or report.rubric_version != authority.VERSION or session.rubric_version != authority.VERSION:
                        raise ValueError("unbound report rubric")
                    packet = pilot.capture(db, session, snapshot, report, task)
                except Exception:
                    self._fail_report_for_task(db, task, "ASSESSMENT_AUTHORITY_FAILED", "冻结证据或作答任务无法重新验证。", False)
                    return None
                report.status = session.report_status = "verifying"
                try:
                    coaching_packet = teaching_feedback.capture(db, session, snapshot, report, task)
                except Exception:
                    coaching_packet = teaching_feedback.empty("AUTHORITY_CHANGED")
                return {"frozen": packet, "teaching": coaching_packet}
            if os.environ.get("ZHIMIAN_FROZEN_RUBRIC_ZIP"):
                self._fail_report_for_task(db, task, "ASSESSMENT_LEGACY_DISABLED", "旧评分未用于冻结试点，不发布结果。", False)
                return None
            self._clear_report_drafts(db, report.id)
            now = now_ms()
            report.status = "generating"
            report.error_code = None
            report.error_message = None
            report.retryable = False
            report.updated_at = now
            if session.report_status != "generating":
                session.report_status = "generating"
            db.flush()
            rubric = snapshot.payload.get("rubric") or active_rubric_for_job(db, session.job_id)
            return {
                "reportId": report.id,
                "reportVersion": report.report_version,
                "sessionId": report.session_id,
                "taskId": task_id,
                "knowledgeVersion": report.knowledge_version,
                "rubric": copy.deepcopy(rubric),
                "snapshot": SimpleNamespace(
                    id=snapshot.id,
                    session_id=snapshot.session_id,
                    through_seq=snapshot.through_seq,
                    knowledge_version=snapshot.knowledge_version,
                    payload=copy.deepcopy(snapshot.payload),
                ),
                "reportRef": SimpleNamespace(
                    id=report.id,
                    session_id=report.session_id,
                    knowledge_version=report.knowledge_version,
                ),
            }

        prepared = await self._db_call(lambda: self._fenced_write_tx(lease, prepare))
        if prepared is None:
            return

        if "practiceParts" in prepared:
            from .services import practice_teaching_parts
            await practice_teaching_parts.run(self, lease)
            return
        if "practice" in prepared:
            await self._run_practice_coaching(lease, prepared["practice"])
            return
        if "frozen" in prepared:
            await self._run_frozen_report_task(lease, prepared["frozen"], prepared["teaching"])
            return
        report_id = prepared["reportId"]
        fenced_provider = self.sessions.with_fence(lease)

        # Claims + evidence: RAG calls await outside short DB scopes. Every
        # intermediate persistence write is fenced by the current lease.
        claims = await generate_claims(
            fenced_provider,
            self.settings,
            self.rag,
            prepared["snapshot"],
            prepared["reportRef"],
        )

        if not claims:
            def finalize_insufficient(db: Session) -> None:
                task = db.get(BackgroundTask, task_id)
                report = db.get(Report, report_id)
                if task is None or report is None:
                    return
                session = db.get(InterviewSession, prepared["sessionId"])
                if session is None:
                    self._fail_report_for_task(db, task, "SNAPSHOT_NOT_FOUND", "会话快照不存在", False)
                    return
                self._set_insufficient(db, task, session, report)

            await self._db_call(lambda: self._fenced_write_tx(lease, finalize_insufficient))
            return

        # Verification: the LLM await happens outside any DB transaction.
        verification = await verify_claims(
            fenced_provider,
            self.settings,
            self.llm,
            self.rag,
            prepared["snapshot"],
            report_id,
            claims,
        )
        summary = verification["summary"]

        def finalize(db: Session) -> None:
            task = db.get(BackgroundTask, task_id)
            report = db.get(Report, report_id)
            if task is None or report is None:
                return
            session = db.get(InterviewSession, prepared["sessionId"])
            snapshot = db.get(SessionSnapshot, report.snapshot_id) if report.snapshot_id else None
            if session is None or snapshot is None:
                self._fail_report_for_task(db, task, "SNAPSHOT_NOT_FOUND", "会话快照不存在", False)
                return

            if not verification["ok"]:
                if summary["failed"] > 0:
                    code, msg, retryable = "VERIFICATION_FAILED", "独立核验未完成，报告已阻止发布", True
                else:
                    code, msg, retryable = "VERIFICATION_CONTRADICTION", "发现无法成立的评估陈述，报告已阻止发布", False
                report.verification_summary = summary
                if retryable and task.attempts < task.max_attempts:
                    report.status = "failed"
                    task.status = "pending"
                    task.next_run_at = DB_NOW + 1.0
                    task.lease_until = None
                    session.report_status = "pending"
                else:
                    report.status = "review_required" if not retryable else "failed"
                    session.report_status = report.status
                    task.status = "failed"
                    task.lease_until = None
                report.error_code = code
                report.error_message = msg
                report.retryable = retryable
                report.error_request_id = new_id("req")
                report.updated_at = now_ms()
                task.last_error = f"{code}: {msg}"
                task.updated_at = DB_NOW
                return

            scoring = score_report(prepared["rubric"], claims, verification["recordsByClaim"])
            if summary["supported"] == 0 or not scoring["calculation"]["supportedClaimIds"]:
                self._set_insufficient(db, task, session, report, verification_summary=summary)
                return
            try:
                assemble_and_publish(
                    db,
                    report,
                    snapshot,
                    prepared["rubric"],
                    claims,
                    verification,
                    scoring,
                )
            except ReportAssemblyError as exc:
                report.status = "review_required"
                report.verification_summary = summary
                report.error_code = "REPORT_ASSEMBLY_REJECTED"
                report.error_message = str(exc)[:500]
                report.retryable = False
                report.error_request_id = new_id("req")
                report.updated_at = now_ms()
                session.report_status = "review_required"
                task.status = "failed"
                task.lease_until = None
                task.last_error = f"REPORT_ASSEMBLY_REJECTED: {exc}"
                task.updated_at = DB_NOW
                return
            session.report_status = "ready"
            task.status = "completed"
            task.lease_until = None
            task.updated_at = DB_NOW

        await self._db_call(lambda: self._fenced_write_tx(lease, finalize))
