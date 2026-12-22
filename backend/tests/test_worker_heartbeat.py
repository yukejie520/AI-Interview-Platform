"""P2-1 worker lease heartbeat regressions.

All tests use a real temporary SQLite database (the shared ``env`` fixture) and
controllable asynchronous stand-ins for LLM/ASR calls. No real external API is
ever called.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.models import (
    BackgroundTask,
    Generation,
    Question,
    Report,
    SessionEvent,
    TranscriptionTask,
)
from app.services.task_lease import LeaseLostError, is_lease_current, renew_lease
from app.worker import TaskWorker

MIN_WEBM = b"\x1a\x45\xdf\xa3"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _wait_until(predicate, *, timeout: float = 4.0, interval: float = 0.01) -> None:
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(interval)


def _configure_heartbeat(
    env,
    monkeypatch,
    *,
    lease: float = 0.35,
    interval: float = 0.05,
    retry_delay: float = 0.02,
    max_failures: int = 3,
) -> None:
    monkeypatch.setattr(env.settings, "worker_lease_seconds", lease)
    monkeypatch.setattr(env.settings, "worker_heartbeat_interval_seconds", interval)
    monkeypatch.setattr(env.settings, "worker_heartbeat_retry_delay_seconds", retry_delay)
    monkeypatch.setattr(env.settings, "worker_heartbeat_max_failures", max_failures)


def _second_worker(env) -> TaskWorker:
    return TaskWorker(
        env.settings,
        env.app.state.write_session_factory,
        env.app.state.rag,
        env.app.state.llm,
        env.app.state.decision_service,
        read_session_factory=env.app.state.read_session_factory,
        executor=env.app.state.db_executor,
    )


def _named_heartbeat_tasks() -> list[asyncio.Task]:
    return [
        task
        for task in asyncio.all_tasks()
        if not task.done() and task.get_name().startswith("zhimian-heartbeat-")
    ]


async def _task_snapshot(env, bg_id: str) -> dict[str, Any]:
    async with env.db() as db:
        task = db.get(BackgroundTask, bg_id)
        assert task is not None
        return {
            "id": task.id,
            "status": task.status,
            "attempts": task.attempts,
            "lease_until": task.lease_until,
            "last_error": task.last_error,
        }


async def _create_session(client, env) -> tuple[str, dict]:
    await env.create_guest(client)
    sid = (await env.create_interview(client))["id"]
    snap = await env.snapshot(client, sid)
    return sid, snap


def _audio_metadata(snap: dict) -> dict[str, Any]:
    return {
        "questionId": snap["currentQuestionId"],
        "turn": snap["turn"],
        "expectedVersion": snap["version"],
        "mimeType": "audio/webm",
        "durationMs": 1200,
    }


async def _start_transcription(client, env) -> tuple[str, dict, str, str]:
    sid, snap = await _create_session(client, env)
    uploaded = await client.post(
        f"/api/v1/interviews/{sid}/audio",
        data={"metadata": json.dumps(_audio_metadata(snap))},
        files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
        headers={"Idempotency-Key": f"aud-{uuid.uuid4().hex}"},
    )
    assert uploaded.status_code == 201, uploaded.text
    started = await env.post(
        client,
        f"/api/v1/interviews/{sid}/transcriptions",
        json={"audioId": uploaded.json()["id"], "questionId": snap["currentQuestionId"]},
    )
    assert started.status_code == 202, started.text
    task_id = started.json()["taskId"]
    async with env.db() as db:
        bg = db.execute(
            select(BackgroundTask).where(
                BackgroundTask.kind == "transcription",
                BackgroundTask.ref_id == task_id,
            )
        ).scalar_one()
        bg_id = bg.id
    return sid, snap, task_id, bg_id


async def _start_pending_generation(client, env) -> tuple[str, str, str, dict]:
    await env.create_guest(client)
    sid = (await env.create_interview(client))["id"]
    snap = await env.snapshot(client, sid)
    accepted = await env.submit_answer(
        client,
        sid,
        text="这是一段足够长的回答，用于验证慢速决策生成期间的心跳续租。",
        snapshot=snap,
    )
    gen_id = accepted["generationId"]
    async with env.db() as db:
        bg = db.execute(
            select(BackgroundTask).where(
                BackgroundTask.kind == "generation",
                BackgroundTask.ref_id == gen_id,
            )
        ).scalar_one()
        bg_id = bg.id
    return sid, gen_id, bg_id, accepted


async def _create_rich_answered_and_ended(client, env) -> tuple[str, str]:
    await env.create_guest(client)
    sid = (await env.create_interview(client))["id"]
    snap = await env.snapshot(client, sid)
    async with env.db() as db:
        question = db.get(Question, snap["currentQuestionId"])
        assert question is not None
        answer = (
            "我会先说明适用条件，再结合场景给出方案、取舍和验证方式。\n"
            f"{question.reference_answer}\n{question.scoring_points}\n"
            "最后通过测试验证结果，并根据结果复盘优化。"
        )
    await env.submit_answer(client, sid, text=answer[:1900], snapshot=snap)
    await env.drain_worker(max_steps=10)
    mid = await env.snapshot(client, sid)
    ended = await env.post(
        client,
        f"/api/v1/interviews/{sid}/end",
        json={"expectedVersion": mid["version"], "reason": "user"},
    )
    assert ended.status_code == 200, ended.text
    report_id = ended.json()["reportId"]
    assert report_id
    return sid, report_id


class _FailCommitsFactory:
    """Real write-session factory that raises wrapped SQLite BUSY on commits.

    The Session/transaction/rollback are real; only ``Session.commit`` is
    intercepted for the requested number of commits. An unlimited failure
    count (``None``) models persistent heartbeat DB failure.
    """

    def __init__(self, base_factory, *, fail_count: int | None) -> None:
        self.base_factory = base_factory
        self.fail_count = fail_count
        self.fail_remaining = fail_count
        self.sessions = 0
        self.commit_calls = 0

    def __call__(self):
        db = self.base_factory()
        self.sessions += 1
        original_commit = db.commit

        def commit():
            self.commit_calls += 1
            if self.fail_count is None or self.fail_remaining > 0:
                if self.fail_remaining is not None:
                    self.fail_remaining -= 1
                orig = sqlite3.OperationalError("database is locked")
                orig.sqlite_errorcode = 5
                raise OperationalError("UPDATE background_tasks SET lease_until = ?", {}, orig)
            return original_commit()

        db.commit = commit
        return db


# ---------------------------------------------------------------------------
# Required tests 1-3: slow external work renews past original lease
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_slow_report_heartbeat_renews_beyond_original_lease(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_chat_json(*, system, user, temperature=None, timeout=None):
        del system, temperature, timeout
        payload = json.loads(user)
        entered.set()
        await release.wait()
        return {
            "results": [
                {
                    "claimId": item["claimId"],
                    "verdict": "supported"
                    if item["proposedStatus"] in ("MET", "PARTIAL")
                    else "insufficient",
                }
                for item in payload.get("items", [])
            ]
        }

    async with env.client() as client:
        sid, report_id = await _create_rich_answered_and_ended(client, env)
        _configure_heartbeat(env, monkeypatch, lease=0.35, interval=0.05, retry_delay=0.02)
        monkeypatch.setattr(env.app.state.llm, "chat_json", slow_chat_json)
        monkeypatch.setattr(env.settings, "llm_provider", "openai_compat")
        monkeypatch.setattr(env.settings, "llm_api_key", "test-key")
        async with env.db() as db:
            bg = db.execute(
                select(BackgroundTask).where(
                    BackgroundTask.kind == "report",
                    BackgroundTask.ref_id == report_id,
                )
            ).scalar_one()
            bg_id = bg.id

        worker = env.app.state.worker
        task_a = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease = worker._last_lease
        assert lease is not None and lease.task_id == bg_id
        assert len(worker._heartbeat_tasks) == 1
        heartbeat_task = next(iter(worker._heartbeat_tasks))
        assert heartbeat_task is not task_a and heartbeat_task.get_name().startswith("zhimian-heartbeat-")

        before = await _task_snapshot(env, bg_id)
        assert before["status"] == "running" and before["attempts"] == 1
        initial_until = before["lease_until"]

        # Wait longer than the original 0.35s lease without releasing the slow
        # LLM call. Heartbeat must keep extending the lease.
        await asyncio.sleep(0.55)
        after = await _task_snapshot(env, bg_id)
        assert after["status"] == "running" and after["attempts"] == 1
        assert after["lease_until"] is not None and after["lease_until"] > initial_until
        assert lease.lost is False
        assert lease.renew_count >= 1
        assert lease.last_renewed_at is not None
        assert lease.lease_until is not None and lease.lease_until >= initial_until

        worker_b = _second_worker(env)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=1.5) is False

        release.set()
        assert await asyncio.wait_for(task_a, timeout=6.0) is True
        assert not worker._heartbeat_tasks
        assert _named_heartbeat_tasks() == []
        async with env.db() as db:
            report = db.get(Report, report_id)
            bg = db.get(BackgroundTask, bg_id)
            assert report is not None and report.status in {"ready", "insufficient_data"}
            assert bg is not None and bg.status == "completed" and bg.attempts == 1


@pytest.mark.asyncio
async def test_slow_asr_heartbeat_renews(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        await release.wait()
        return "slow ASR result"

    monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
    async with env.client() as client:
        sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        _configure_heartbeat(env, monkeypatch, lease=0.35, interval=0.05, retry_delay=0.02)
        worker = env.app.state.worker
        task_a = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease = worker._last_lease
        assert lease is not None and lease.task_id == bg_id
        before = await _task_snapshot(env, bg_id)
        initial_until = before["lease_until"]

        await asyncio.sleep(0.55)
        after = await _task_snapshot(env, bg_id)
        assert after["status"] == "running" and after["attempts"] == 1
        assert after["lease_until"] > initial_until
        assert lease.lost is False and lease.renew_count >= 1
        assert await asyncio.wait_for(_second_worker(env).run_once(), timeout=1.5) is False
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            assert tr is not None and tr.status == "running"

        release.set()
        assert await asyncio.wait_for(task_a, timeout=5.0) is True
        assert not worker._heartbeat_tasks
        assert _named_heartbeat_tasks() == []
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready" and tr.text == "slow ASR result"
            assert tr.revision == 1
            assert bg is not None and bg.status == "completed" and bg.attempts == 1
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "asr.updated",
                    )
                ).scalars()
            )
            assert len(events) == 1


@pytest.mark.asyncio
async def test_slow_decision_generation_heartbeat_renews(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_decide(settings, llm, options, *, trigger_type, answer_text, generation_id, main_index=None, **kwargs):
        del settings, llm, trigger_type, answer_text, generation_id, main_index, kwargs
        entered.set()
        await release.wait()
        if options.get("canFollow"):
            return {
                "decision": "follow_up",
                "questionId": options["followUpId"],
                "parentQuestionId": options["currentQuestion"]["id"],
                "mainIndex": int(options["mainIndex"]),
                "text": "心跳后的追问",
                "triggerKeywords": [],
            }
        return {
            "decision": "ready_to_end",
            "questionId": None,
            "parentQuestionId": None,
            "mainIndex": int(options["mainIndex"]),
            "text": None,
            "triggerKeywords": [],
        }

    monkeypatch.setattr("app.services.decision_service.finalize_decision", slow_decide)
    async with env.client() as client:
        sid, gen_id, bg_id, accepted = await _start_pending_generation(client, env)
        _configure_heartbeat(env, monkeypatch, lease=0.35, interval=0.05, retry_delay=0.02)
        worker = env.app.state.worker
        task_a = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease = worker._last_lease
        assert lease is not None and lease.task_id == bg_id
        before = await _task_snapshot(env, bg_id)
        initial_until = before["lease_until"]

        await asyncio.sleep(0.55)
        after = await _task_snapshot(env, bg_id)
        assert after["status"] == "running" and after["attempts"] == 1
        assert after["lease_until"] > initial_until
        assert lease.lost is False and lease.renew_count >= 1
        assert await asyncio.wait_for(_second_worker(env).run_once(), timeout=1.5) is False
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            assert gen is not None and gen.status == "running"

        release.set()
        assert await asyncio.wait_for(task_a, timeout=5.0) is True
        assert not worker._heartbeat_tasks
        assert _named_heartbeat_tasks() == []
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            bg = db.get(BackgroundTask, bg_id)
            assert gen is not None and gen.status == "completed"
            assert bg is not None and bg.status == "completed" and bg.attempts == 1
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            )
            assert len(events) == 1
            assert accepted["generationId"] == gen_id


# ---------------------------------------------------------------------------
# Required tests 4-6: ownership, reclaim, old worker cannot renew/release
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_two_workers_competing_with_heartbeat_only_one_owner(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        calls["n"] += 1
        entered.set()
        await release.wait()
        return "only one owner"

    monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        _configure_heartbeat(env, monkeypatch, lease=0.35, interval=0.05, retry_delay=0.02)
        worker_a = env.app.state.worker
        worker_b = _second_worker(env)
        task_a = asyncio.create_task(worker_a.run_once())
        task_b = asyncio.create_task(worker_b.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        await _wait_until(lambda: any(task.done() for task in (task_a, task_b)), timeout=2.0)
        assert sum(1 for task in (task_a, task_b) if task.done()) == 1
        loser = next(task for task in (task_a, task_b) if task.done())
        assert loser.result() is False
        winner_lease = worker_a._last_lease if task_b.done() else worker_b._last_lease
        assert winner_lease is not None and winner_lease.task_id == bg_id
        initial = await _task_snapshot(env, bg_id)
        initial_until = initial["lease_until"]

        # Hold the slow external call past the original lease; the winner's
        # heartbeat must remain owner and the loser must never execute it.
        await asyncio.sleep(0.45)
        assert sum(1 for task in (task_a, task_b) if task.done()) == 1
        before = await _task_snapshot(env, bg_id)
        assert before["attempts"] == 1
        assert before["lease_until"] is not None and before["lease_until"] > initial_until
        assert winner_lease.renew_count >= 1 and winner_lease.lost is False

        release.set()
        results = await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=5.0)
        assert sorted(results) == [False, True]
        assert calls["n"] == 1
        assert not worker_a._heartbeat_tasks and not worker_b._heartbeat_tasks
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.attempts == 1 and bg.status == "completed"
            assert tr is not None and tr.status == "ready" and tr.text == "only one owner"
            events = list(
                db.execute(select(SessionEvent).where(SessionEvent.event_type == "asr.updated")).scalars()
            )
            assert len(events) == 1


@pytest.mark.asyncio
async def test_expired_reclaimed_lease_old_worker_cannot_submit(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def provider(settings, audio, language):
        del settings, audio, language
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set()
            await release.wait()
            return "A LATE RESULT MUST NOT WIN"
        return "B RECLAIMED RESULT"

    monkeypatch.setattr("app.worker.transcribe_with_provider", provider)
    async with env.client() as client:
        sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        # Heartbeat interval deliberately longer than this short test so we can
        # explicitly expire/reclaim the lease as another process would.
        _configure_heartbeat(env, monkeypatch, lease=5.0, interval=10.0, retry_delay=0.05)
        worker_a = env.app.state.worker
        task_a = asyncio.create_task(worker_a.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            assert bg is not None
            bg.lease_until = time.time() - 5.0
            db.commit()

        worker_b = _second_worker(env)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=5.0) is True
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready" and tr.text == "B RECLAIMED RESULT"
            assert tr.revision == 1
            assert bg is not None and bg.status == "completed" and bg.attempts == 2

        release.set()
        assert await asyncio.wait_for(task_a, timeout=5.0) is True
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready" and tr.text == "B RECLAIMED RESULT"
            assert tr.revision == 1
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "asr.updated",
                    )
                ).scalars()
            )
            assert len(events) == 1
            assert events[0].payload["status"] == "ready"
        assert not worker_a._heartbeat_tasks and not worker_b._heartbeat_tasks


@pytest.mark.asyncio
async def test_old_worker_cannot_renew_or_release_new_worker_lease(env, monkeypatch):
    async with env.client() as client:
        _sid, _snap, _task_id, bg_id = await _start_transcription(client, env)
        worker_a = env.app.state.worker
        lease_a = worker_a._claim_task_lease()
        assert lease_a is not None and lease_a.task_id == bg_id and lease_a.generation == 1
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            assert bg is not None
            bg.lease_until = time.time() - 5.0
            db.commit()

        worker_b = _second_worker(env)
        lease_b = worker_b._claim_task_lease()
        assert lease_b is not None and lease_b.task_id == bg_id and lease_b.generation == 2
        before = await _task_snapshot(env, bg_id)
        assert before["status"] == "running" and before["attempts"] == 2
        b_lease_until = before["lease_until"]

        # Old token renewal must fail explicitly and cannot touch B's lease.
        with pytest.raises(LeaseLostError):
            worker_a._write_tx(
                lambda db: renew_lease(db, lease_a, lease_seconds=5.0)
            )
        # Old token release must be rejected and cannot reset B's task to pending.
        assert worker_a._release_lease_tx(lease_a) is False
        after = await _task_snapshot(env, bg_id)
        assert after["status"] == "running" and after["attempts"] == 2
        assert after["lease_until"] == pytest.approx(b_lease_until)
        assert after["lease_until"] > time.time()

        with env.app.state.read_session_factory() as db:
            assert is_lease_current(db, lease_a) is False
            assert is_lease_current(db, lease_b) is True

        # Cleanup: the new owner can release its own lease.
        assert worker_b._release_lease_tx(lease_b) is True


# ---------------------------------------------------------------------------
# Required tests 7-8: transient BUSY recovery and persistent failure fail-closed
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_heartbeat_detects_reclaimed_lease_and_cancels_old_external_call(env, monkeypatch):
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    calls = {"n": 0}

    async def provider(settings, audio, language):
        del settings, audio, language
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return "B WINNER AFTER HEARTBEAT LOSS"

    monkeypatch.setattr("app.worker.transcribe_with_provider", provider)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        _configure_heartbeat(
            env,
            monkeypatch,
            lease=0.5,
            interval=0.15,
            retry_delay=0.02,
            max_failures=3,
        )
        worker_a = env.app.state.worker
        task_a = asyncio.create_task(worker_a.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease_a = worker_a._last_lease
        assert lease_a is not None
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            assert bg is not None
            bg.lease_until = time.time() - 5.0
            db.commit()

        # B reclaims immediately while A's heartbeat is still sleeping; A's
        # next renewal must be rejected atomically and cancel A's external call.
        worker_b = _second_worker(env)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=4.0) is True
        await _wait_until(lambda: lease_a.lost, timeout=3.0)
        assert "renewal rejected" in (lease_a.lost_reason or "")
        assert lease_a.renew_count == 0
        assert await asyncio.wait_for(task_a, timeout=4.0) is True
        assert cancelled.is_set()
        assert not worker_a._heartbeat_tasks and not worker_b._heartbeat_tasks
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready"
            assert tr.text == "B WINNER AFTER HEARTBEAT LOSS"
            assert tr.revision == 1
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            events = list(
                db.execute(select(SessionEvent).where(SessionEvent.event_type == "asr.updated")).scalars()
            )
            assert len(events) == 1


@pytest.mark.asyncio
async def test_heartbeat_recovers_after_transient_sqlite_busy(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        await release.wait()
        return "recovered after temporary BUSY"

    monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        # One heartbeat cycle exhausts run_in_transaction's 3 BUSY attempts,
        # then the next heartbeat cycle succeeds within max_failures=3.
        _configure_heartbeat(
            env,
            monkeypatch,
            lease=2.0,
            interval=0.20,
            retry_delay=0.25,
            max_failures=3,
        )
        worker = env.app.state.worker
        task_a = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease = worker._last_lease
        assert lease is not None
        initial_until = lease.lease_until

        faulty = _FailCommitsFactory(env.app.state.write_session_factory, fail_count=3)
        monkeypatch.setattr(worker, "session_factory", faulty)

        # The failed renewal cycle increments transient_failures but does NOT
        # declare the lease lost immediately.
        await _wait_until(lambda: lease.transient_failures == 1, timeout=4.0)
        assert lease.lost is False
        assert lease.renew_count == 0
        assert faulty.fail_remaining == 0
        assert faulty.commit_calls == 3  # one renewal cycle = 3 bounded attempts
        assert not task_a.done()

        # Following heartbeat cycle succeeds, resets transient failures and
        # extends the persisted lease.
        await _wait_until(lambda: lease.renew_count >= 1, timeout=4.0)
        assert lease.lost is False
        assert lease.transient_failures == 0
        after = await _task_snapshot(env, bg_id)
        assert after["status"] == "running" and after["attempts"] == 1
        assert after["lease_until"] >= (initial_until or 0.0)

        release.set()
        assert await asyncio.wait_for(task_a, timeout=6.0) is True
        assert not worker._heartbeat_tasks
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready"
            assert tr.text == "recovered after temporary BUSY"
            assert bg is not None and bg.status == "completed" and bg.attempts == 1


@pytest.mark.asyncio
async def test_persistent_heartbeat_failure_stops_old_worker_submission(env, monkeypatch, caplog):
    caplog.set_level("WARNING")
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        _configure_heartbeat(
            env,
            monkeypatch,
            lease=2.0,
            interval=0.04,
            retry_delay=0.01,
            max_failures=3,
        )
        worker = env.app.state.worker
        task_a = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease = worker._last_lease
        assert lease is not None
        initial = await _task_snapshot(env, bg_id)
        initial_until = initial["lease_until"]

        faulty = _FailCommitsFactory(env.app.state.write_session_factory, fail_count=None)
        monkeypatch.setattr(worker, "session_factory", faulty)

        await _wait_until(lambda: lease.lost, timeout=6.0)
        assert lease.transient_failures == 3
        assert lease.renew_count == 0
        assert "heartbeat failed" in (lease.lost_reason or "")
        assert 1 <= faulty.commit_calls <= 3 * 3  # max_failures * bounded transaction attempts
        assert await asyncio.wait_for(task_a, timeout=5.0) is True
        assert cancelled.is_set()
        assert not worker._heartbeat_tasks
        assert _named_heartbeat_tasks() == []

        # Persistent heartbeat failure is fail-closed: no result was written,
        # and the task row was not deleted or forcibly failed/pending.
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "running"
            assert tr.text is None and tr.revision == 0
            assert bg is not None and bg.status == "running" and bg.attempts == 1
            assert bg.lease_until == pytest.approx(initial_until)
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == _sid,
                        SessionEvent.event_type == "asr.updated",
                    )
                ).scalars()
            )
            assert events == []
        assert "task lease lost" in caplog.text or "heartbeat transient failure" in caplog.text


# ---------------------------------------------------------------------------
# Required tests 9-10: short task no side effects; cleanup on all exits
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_short_task_produces_no_heartbeat_renewals_or_leftover_tasks(env, monkeypatch):
    async def fast_transcribe(settings, audio, language):
        del settings, audio, language
        return "fast transcript"

    monkeypatch.setattr("app.worker.transcribe_with_provider", fast_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        _configure_heartbeat(env, monkeypatch, lease=5.0, interval=10.0, retry_delay=1.0)
        worker = env.app.state.worker
        assert await asyncio.wait_for(worker.run_once(), timeout=5.0) is True
        lease = worker._last_lease
        assert lease is not None
        assert lease.renew_count == 0
        assert lease.last_renewed_at is None
        assert lease.transient_failures == 0
        assert lease.lost is False
        assert not worker._heartbeat_tasks
        assert _named_heartbeat_tasks() == []
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready"
            assert bg is not None and bg.status == "completed" and bg.attempts == 1


@pytest.mark.asyncio
async def test_heartbeat_cleaned_on_cancel_and_exception(env, monkeypatch):
    # --- cancellation path -------------------------------------------------
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        await release.wait()
        return "never"

    monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        _configure_heartbeat(env, monkeypatch, lease=0.6, interval=0.04, retry_delay=0.01)
        worker = env.app.state.worker
        worker_task = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        lease = worker._last_lease
        assert lease is not None and len(worker._heartbeat_tasks) == 1
        await _wait_until(lambda: lease.renew_count >= 1, timeout=2.0)
        worker_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker_task
        assert not worker._heartbeat_tasks
        assert _named_heartbeat_tasks() == []
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "pending" and bg.lease_until is None
            assert bg.attempts == 1
            assert tr is not None and tr.status == "running"
            # Keep the cancelled scenario's pending task out of the next
            # scenario's claim selection.
            bg.next_run_at = time.time() + 3600
            db.commit()
        release.set()

    # --- external exception path -------------------------------------------
    async def failing_transcribe(settings, audio, language):
        del settings, audio, language
        await asyncio.sleep(0.08)
        raise RuntimeError("external provider failed")

    monkeypatch.setattr("app.worker.transcribe_with_provider", failing_transcribe)
    async with env.client() as client:
        _sid2, _snap2, task_id_2, bg_id_2 = await _start_transcription(client, env)
        _configure_heartbeat(env, monkeypatch, lease=0.6, interval=0.03, retry_delay=0.01)
        worker2 = _second_worker(env)
        assert await asyncio.wait_for(worker2.run_once(), timeout=5.0) is True
        assert not worker2._heartbeat_tasks
        assert _named_heartbeat_tasks() == []
        async with env.db() as db:
            tr2 = db.get(TranscriptionTask, task_id_2)
            bg2 = db.get(BackgroundTask, bg_id_2)
            assert tr2 is not None and tr2.status == "failed"
            assert tr2.error_code == "ASR_PROVIDER_ERROR"
            assert tr2.retryable is True
            assert bg2 is not None and bg2.status == "failed" and bg2.attempts == 1
