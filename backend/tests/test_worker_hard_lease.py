"""Hard ownership and I2 recovery on file SQLite, with only the model replaced."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, text

from app.llm import LLMError
from app.models import BackgroundTask, Generation, IdempotencyRecord, InterviewSession, Message, SessionEvent
from app.services.task_lease import DB_NOW, LeaseLostError, TaskLease, is_lease_current
from test_rag_guard import _decision_payload, assert_error, internal_headers
from test_worker_heartbeat import _second_worker, _start_pending_generation


def expire(env, key, status="running"):
    with env.app.state.write_session_factory.begin() as db:
        task = db.get(BackgroundTask, key)
        task.status = status
        task.lease_until = DB_NOW if status == "running" else None


def snapshot(env, key):
    with env.app.state.read_session_factory() as db:
        task = db.get(BackgroundTask, key)
        gen = db.get(Generation, task.ref_id)
        session = db.get(InterviewSession, gen.session_id)
        return (
            task.status, task.attempts, task.lease_until, task.updated_at,
            gen.status, gen.attempts, session.version, session.status,
            tuple(db.scalars(select(Message.text).where(Message.generation_id == gen.id))),
            tuple(db.scalars(select(SessionEvent.event_type).where(SessionEvent.session_id == session.id))),
            tuple(db.scalars(select(IdempotencyRecord.id).where(IdempotencyRecord.key == gen.id))),
        )


def reject_old(worker, token):
    with pytest.raises(LeaseLostError):
        worker._renew_lease_tx(token)
    with pytest.raises(LeaseLostError):
        worker._fenced_write_tx(token, lambda db: pytest.fail("stale transaction entered"))
    assert not worker._release_lease_tx(token)


async def pending(env):
    async with env.client() as c:
        return await _start_pending_generation(c, env)


async def test_sqlite_time_precision_and_lease_boundary(env):
    _, _, key, _ = await pending(env)
    worker = env.app.state.worker
    token = worker._claim_task_lease()
    with worker.session_factory.begin() as db:
        assert isinstance(db.scalar(select(DB_NOW)), float)
        assert is_lease_current(db, token)
        db.execute(text("UPDATE background_tasks SET lease_until=unixepoch('now','subsec') WHERE id=:k"), {"k": key})
        assert not is_lease_current(db, token)
    assert worker._claim_task_lease().generation == token.generation + 1


async def test_expired_lease_without_reclaim_cannot_renew_submit_release(env):
    _, _, key, _ = await pending(env)
    worker = env.app.state.worker
    token = worker._claim_task_lease()
    expire(env, key)
    before = snapshot(env, key)
    reject_old(worker, token)
    assert snapshot(env, key) == before


async def test_new_claim_increments_attempts_and_old_token_invalid(env):
    _, _, key, _ = await pending(env)
    worker = env.app.state.worker
    old = worker._claim_task_lease()
    expire(env, key)
    other = _second_worker(env)
    new = other._claim_task_lease()
    assert new.generation == old.generation + 1
    reject_old(worker, old)
    assert other._renew_lease_tx(new) > 0 and other._release_lease_tx(new)


@pytest.mark.parametrize("expired", [True, False])
async def test_real_sqlite_concurrent_renew_and_reclaim_race(env, expired):
    _, _, key, _ = await pending(env)
    worker = env.app.state.worker
    token = worker._claim_task_lease()
    if expired:
        expire(env, key)
    gate = threading.Barrier(2, timeout=4)

    def renew():
        gate.wait()
        try:
            return worker._renew_lease_tx(token)
        except LeaseLostError:
            return None

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(renew)
        gate.wait()
        other = _second_worker(env)._claim_task_lease()
        until = future.result(timeout=4)
    assert (other is not None) == expired == (until is None)
    assert snapshot(env, key)[1:3] == (1 + expired, other.lease_until if other else until)


async def test_worker_expired_cancel_and_retry_paths_do_not_resurrect(env):
    _, _, key, _ = await pending(env)
    worker = env.app.state.worker
    token = worker._claim_task_lease()
    expire(env, key)
    before = snapshot(env, key)
    await worker._release_lease_on_cancel(token)
    with pytest.raises(LeaseLostError):
        await worker._mark_unexpected_failure(token, RuntimeError())
    assert snapshot(env, key) == before
    await worker._release_lease_on_cancel(worker._claim_task_lease())
    assert snapshot(env, key)[0] == "pending"


def decision(options, label):
    return dict(decision="ready_to_end", questionId=None,
                mainIndex=options["mainIndex"], text=label, triggerKeywords=[])


async def test_decision_service_final_commit_rejects_expired_lease(env, monkeypatch):
    _, gid, key, _ = await pending(env)
    worker = env.app.state.worker

    async def late(settings, llm, options, **kw):
        expire(env, key)
        return decision(options, "late")

    monkeypatch.setattr("app.services.decision_service.finalize_decision", late)
    await worker.run_once()
    state = snapshot(env, key)
    assert state[0] == state[4] == "running" and not state[8]
    result = await worker.decision_service._finish_failure(
        gid, code="late", message="late", retryable=True, lease=worker._last_lease)
    assert result["status"] == "lease_lost"
    assert snapshot(env, key) == state


async def setup_i2(c, env):
    sid, gid, key, accepted = await _start_pending_generation(c, env)
    snap = await env.snapshot(c, sid)
    async with env.db() as db:
        msg = db.get(Message, accepted["messageId"])
        payload = _decision_payload(gen_id=gid, accepted=accepted, snap=snap,
                                    question_id=msg.question_id, text=msg.final_text)

    async def send():
        return await env.post(c, f"/internal/v1/interviews/{sid}/decisions",
                              json=payload, headers=internal_headers(env))
    return sid, gid, key, send


@pytest.mark.parametrize("mode", ["active", "expired", "pending", "worker", "late_failure"])
async def test_internal_i2_takeover(env, monkeypatch, mode):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def gated(settings, llm, options, **kw):
        calls.append(snapshot(env, key))
        if len(calls) == 1:
            entered.set()
            await asyncio.wait_for(release.wait(), 6)
            if mode == "late_failure":
                raise LLMError("MODEL_TIMEOUT", "late")
            return decision(options, "first")
        return decision(options, "new")

    monkeypatch.setattr("app.services.decision_service.finalize_decision", gated)
    async with env.client() as c:
        sid, gid, key, send = await setup_i2(c, env)
        first = asyncio.create_task(send())
        try:
            await asyncio.wait_for(entered.wait(), 3)
            if mode == "active":
                assert_error(await send(), 409, "GENERATION_IN_PROGRESS")
                assert snapshot(env, key) == calls[0]
            else:
                expire(env, key, "pending" if mode == "pending" else "running")
                if mode == "worker":
                    assert await env.app.state.worker.run_once()
                else:
                    winner = await send()
                    assert winner.status_code == 200, winner.text
                    assert (await send()).json() == winner.json()
                assert len(calls) == 2 and calls[1][1] == calls[1][5] == 2
                assert calls[1][2] > calls[1][3]
                saved = snapshot(env, key)
                assert saved[0] == saved[4] == "completed" and saved[2] is None
                assert saved[7] == "ready_to_end" and saved[8] == ("new",)
                assert saved[9].count("reply.completed") == 1
                assert len(saved[10]) == int(mode != "worker")
        finally:
            release.set()
            response = await asyncio.wait_for(first, 4)
        if mode == "active":
            assert response.status_code == 200
        else:
            assert response.status_code in (409, 503)
            reject_old(env.app.state.worker, TaskLease(key, 1))
            assert snapshot(env, key) == saved


async def test_internal_i2_valid_failure_then_retry_generation(env, monkeypatch):
    async def fail(*args, **kwargs):
        raise LLMError("MODEL_TIMEOUT", "timeout")

    monkeypatch.setattr("app.services.decision_service.finalize_decision", fail)
    async with env.client() as c:
        sid, gid, key, send = await setup_i2(c, env)
        assert (await send()).status_code == 504
        state = snapshot(env, key)
        assert state[0] == state[4] == "failed" and state[7] == "generation_failed"
        retry = await env.post(c, f"/api/v1/interviews/{sid}/generations/{gid}/retry",
                               json={"expectedVersion": state[6]})
        assert retry.status_code == 202
        assert retry.json()["retryOf"] == gid and retry.json()["generationId"] != gid


async def test_i2_takeover_rolls_back_both_attempts(env, monkeypatch):
    from sqlalchemy import event

    _, gid, key, _ = await pending(env)
    worker = env.app.state.worker
    worker._claim_task_lease()
    with worker.session_factory.begin() as db:
        gen = db.get(Generation, gid)
        gen.status, gen.attempts = "running", 1
    expire(env, key)
    before = snapshot(env, key)

    @event.listens_for(env.app.state.engine, "after_cursor_execute")
    def interrupt(conn, cursor, statement, params, context, many):
        if statement.startswith("UPDATE generations "):
            raise RuntimeError("abort prepare")

    with pytest.raises(RuntimeError, match="abort prepare"):
        await worker.decision_service.execute_generation(gid)
    assert snapshot(env, key) == before


@pytest.mark.parametrize("expired", [False, True])
async def test_worker_prepare_renewal_is_conditional(env, monkeypatch, expired):
    _, gid, key, _ = await pending(env)
    worker = env.app.state.worker
    token = worker._claim_task_lease()
    with worker.session_factory.begin() as db:
        db.get(BackgroundTask, key).lease_until = DB_NOW + (0 if expired else 10)
    before = snapshot(env, key)
    seen = []

    async def observe(settings, llm, options, **kw):
        seen.append(snapshot(env, key))
        return decision(options, "valid")

    monkeypatch.setattr("app.services.decision_service.finalize_decision", observe)
    result = await worker.decision_service.execute_generation(
        gid, worker_task_id=key, lease_generation=token.generation, worker_lease=token)
    if expired:
        assert result["status"] == "lease_lost" and not seen
        assert snapshot(env, key) == before
    else:
        assert result["status"] == "completed" and len(seen) == 1
        assert seen[0][2] > before[2] and seen[0][1] == token.generation
        with worker.read_session_factory() as db:
            assert isinstance(db.get(Generation, gid).updated_at, int)
