"""Real SQLite, Event-gated provider and actual heartbeat threads."""
import asyncio
import sqlite3
import threading
import time
from contextlib import closing

import pytest
from sqlalchemy import event

from app.db import create_engine_for, make_session_factory
from app.services.task_lease import LeaseLostError, TaskLease
from app.worker import HeartbeatPool, HeartbeatPoolShutdownError
from test_worker_hard_lease import decision, expire, pending, reject_old, snapshot
from test_worker_heartbeat import _configure_heartbeat, _named_heartbeat_tasks, _second_worker, _wait_until


def connection(env):
    return sqlite3.connect(env.app.state.engine.url.database, timeout=0)


async def start(env, monkeypatch, *, seconds=1.2, interval=.08, failures=3):
    _, _, key, _ = await pending(env)
    worker = env.app.state.worker
    _configure_heartbeat(env, monkeypatch, lease=seconds, interval=interval, max_failures=failures)
    entered, resume = asyncio.Event(), asyncio.Event()
    cancelled = []

    async def external(settings, llm, options, **kw):
        if not entered.is_set():
            entered.set()
            try:
                await asyncio.wait_for(resume.wait(), 8)
            except asyncio.CancelledError:
                cancelled.append(time.monotonic())
                raise
            return decision(options, "old")
        return decision(options, "new")

    monkeypatch.setattr("app.services.decision_service.finalize_decision", external)
    run = asyncio.create_task(worker.run_once())
    await asyncio.wait_for(entered.wait(), 3)
    return worker, worker._last_lease, key, run, resume, cancelled


@pytest.mark.parametrize("recover", [True, False])
async def test_real_sqlite_busy_recovery_and_budget_exhaustion(env, monkeypatch, recover):
    worker, lease, key, run, resume, cancelled = await start(
        env, monkeypatch, seconds=1.6, interval=.14, failures=20)
    errors = []
    event.listen(env.app.state.engine, "handle_error",
                 lambda ctx: errors.append(getattr(ctx.original_exception, "sqlite_errorcode", None)))
    deadline = lease.deadline_monotonic
    before = snapshot(env, key)
    with closing(connection(env)) as db:
        db.execute("BEGIN IMMEDIATE")
        await _wait_until(lambda: lease.transient_failures > 0)
        assert 5 in errors and not lease.lost and lease.deadline_monotonic == deadline
        if not recover:
            await asyncio.wait_for(run, 3)
            assert lease.lost and cancelled[0] < deadline - worker._heartbeat_limits()[2]
            assert snapshot(env, key) == before
        db.rollback()
    if recover:
        await _wait_until(lambda: lease.renew_count > 0)
        assert lease.transient_failures == 0 and snapshot(env, key)[2] > before[2]
        resume.set()
        await asyncio.wait_for(run, 3)
        assert snapshot(env, key)[8] == ("old",)
    assert not worker._heartbeat_tasks


@pytest.mark.parametrize("timing", ["A", "B", "C"])
async def test_late_heartbeat(env, monkeypatch, timing):
    worker, lease, key, run, _, cancelled = await start(env, monkeypatch, interval=.15)
    pool = worker.heartbeat_pool
    entered, release = threading.Event(), threading.Event()
    base = worker.session_factory
    initial = snapshot(env, key)
    deadline = lease.deadline_monotonic
    calls = []

    updates = []
    threads = []

    @event.listens_for(env.app.state.engine, "before_cursor_execute")
    def record(conn, cursor, sql, params, context, many):
        if threading.get_ident() in threads and sql.startswith("UPDATE background_tasks"):
            updates.append(sql)

    def gate():
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(6)

    def factory():
        threads.append(threading.get_ident())
        if timing != "A":
            gate()
        db = base()
        commit = db.commit

        def gated_commit():
            if timing == "A":
                gate()
            commit()

        db.commit = gated_commit
        return db

    monkeypatch.setattr(worker, "session_factory", factory)
    try:
        await _wait_until(entered.is_set)
        attempt = pool._outstanding[(key, 1)]
        with closing(connection(env)) as db:
            if timing == "A":
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
            await asyncio.wait_for(run, 2)
            assert attempt.abandoned.is_set() and attempt.future.running()
            assert pool.submit((key, 1), lambda _: None) is None
            assert lease.lost and cancelled and calls == [calls[0]]
            assert calls[0] != threading.get_ident()
            assert lease.deadline_monotonic == deadline and not lease.renew_count
            if timing == "A":
                assert db.execute("SELECT unixepoch('now','subsec')").fetchone()[0] < initial[2]
            elif timing == "B":
                await _wait_until(lambda: db.execute(
                    "SELECT unixepoch('now','subsec')").fetchone()[0] >= initial[2])
            else:
                expire(env, key)
                other = _second_worker(env)
                assert await asyncio.wait_for(other.run_once(), 3)
                saved = snapshot(env, key)
                assert saved[:3] == ("completed", 2, None)
                assert saved[8] == ("new",) and saved[9].count("reply.completed") == 1
    finally:
        release.set()
        monkeypatch.setattr(worker, "session_factory", base)
    await _wait_until(lambda: not pool._outstanding)
    assert not pool._queue and not worker._heartbeat_tasks and not _named_heartbeat_tasks()
    assert lease.lost and not lease.renew_count and lease.deadline_monotonic == deadline
    assert len(calls) == 1 and attempt.future.done()
    assert len(updates) == 1 and "lease_until > unixepoch" in updates[0]
    after = snapshot(env, key)
    if timing == "A":
        assert attempt.future.result() == after[2] > initial[2]
        assert after[:2] == initial[:2] and after[4:] == initial[4:]
    else:
        assert isinstance(attempt.future.exception(), LeaseLostError)
        assert "renewal rejected" in str(attempt.future.exception())
        assert after == (initial if timing == "B" else saved)
        reject_old(worker, TaskLease(key, 1))
    reject_old(worker, lease)
    assert snapshot(env, key) == after


async def test_shared_db_executor_saturation_keeps_heartbeat_running(env, monkeypatch):
    worker, lease, key, run, resume, _ = await start(env, monkeypatch, seconds=.7)
    release = threading.Event()
    gates = [threading.Event() for _ in range(4)]
    jobs = [worker.executor.submit(lambda g=g: (g.set(), release.wait(5))) for g in gates]
    try:
        await _wait_until(lambda: all(g.is_set() for g in gates))
        before = snapshot(env, key)
        await _wait_until(lambda: lease.renew_count >= 3)
        assert all(not j.done() for j in jobs) and snapshot(env, key)[2] > before[2]
    finally:
        release.set()
        resume.set()
    await asyncio.wait_for(run, 3)
    assert snapshot(env, key)[0] == "completed"


async def block(pool, count, release):
    gates = [threading.Event() for _ in range(count)]
    jobs = [pool.submit(("block", i), lambda _, g=g: (g.set(), release.wait(6)))
            for i, g in enumerate(gates)]
    await _wait_until(lambda: all(g.is_set() for g in gates))
    return jobs


async def test_queue_strictly_bounded_shutdown_timeout_and_cleanup(env, monkeypatch):
    pool = env.app.state.worker.heartbeat_pool
    release = threading.Event()
    try:
        jobs = await block(pool, 4, release)
        queued = [pool.submit(("queued", i), lambda _: pytest.fail("ran queued")) for i in range(4)]
        assert len(pool._outstanding) == 8 and len(pool._queue) == 4
        assert pool.submit(("overflow", 1), lambda _: None) is None
        worker, lease, key, run, _, cancelled = await start(env, monkeypatch, seconds=.8)
        await asyncio.wait_for(run, 2)
        assert lease.lost and cancelled and not snapshot(env, key)[8]
        with pytest.raises(HeartbeatPoolShutdownError, match="RUNNING"):
            await pool.aclose(.04)
        assert pool.submit(("after", 1), lambda _: None) is None
        assert all(j.future.cancelled() for j in queued)
        assert all(j.future.running() for j in jobs)
        assert len(pool._outstanding) == 4
    finally:
        release.set()
    assert (await pool.aclose(2))["success"]
    assert not pool._outstanding and not pool._queue and not _named_heartbeat_tasks()
    assert not any(t.is_alive() for t in pool._threads)


@pytest.mark.parametrize("blocked", [2, 4])
async def test_partial_and_full_blocking(env, monkeypatch, blocked):
    pool = env.app.state.worker.heartbeat_pool
    release = threading.Event()
    try:
        await block(pool, blocked, release)
        worker, lease, key, run, resume, cancelled = await start(env, monkeypatch)
        if blocked == 2:
            await _wait_until(lambda: lease.renew_count >= 2)
            resume.set()
        await asyncio.wait_for(run, 3)
        assert bool(cancelled) == lease.lost == (blocked == 4)
        assert not pool._queue and len(pool._outstanding) == blocked
        assert snapshot(env, key)[0] == ("running" if blocked == 4 else "completed")
    finally:
        release.set()


async def test_multi_task_heartbeat_renewal_concurrent(env, monkeypatch):
    for _ in range(4):
        await pending(env)
    _configure_heartbeat(env, monkeypatch, lease=.7, interval=.08)
    workers = [env.app.state.worker] + [_second_worker(env) for _ in range(3)]
    entered = []
    release = asyncio.Event()

    async def slow(settings, llm, options, **kw):
        entered.append(kw["generation_id"])
        await asyncio.wait_for(release.wait(), 6)
        return decision(options, "ok")

    monkeypatch.setattr("app.services.decision_service.finalize_decision", slow)
    runs = [asyncio.create_task(w.run_once()) for w in workers]
    try:
        await _wait_until(lambda: len(set(entered)) == 4)
        cutoff = max(w._last_lease.deadline_monotonic for w in workers)
        await _wait_until(lambda: time.monotonic() > cutoff)
        assert len({w.heartbeat_pool for w in workers}) == 1
        assert len(workers[0].heartbeat_pool._threads) == 4
        assert all(w._last_lease.renew_count >= 2 and not w._last_lease.lost for w in workers)
    finally:
        release.set()
        await asyncio.gather(*runs)
    assert all(snapshot(env, w._last_lease.task_id)[8] == ("ok",) for w in workers)


async def test_monotonic_deadline_uses_request_start(env, monkeypatch):
    worker, lease, _, run, resume, _ = await start(env, monkeypatch, interval=.15)
    starts = []
    original = worker._renew_lease_tx

    def delayed(*args):
        starts.append(time.monotonic())
        time.sleep(.05)
        return original(*args)

    monkeypatch.setattr(worker, "_renew_lease_tx", delayed)
    await _wait_until(lambda: lease.renew_count == 1)
    assert lease.deadline_monotonic <= starts[0] + env.settings.worker_lease_seconds
    resume.set()
    await asyncio.wait_for(run, 3)


@pytest.mark.parametrize("memory", [False, True])
async def test_busy_timeout_connection_pool_isolation(env, memory):
    cfg = env.settings.model_copy()
    if memory:
        cfg.database_url = "sqlite://"
    engine = create_engine_for(cfg)
    factory = make_session_factory(engine, write=True)

    def timeout(raw):
        return raw.execute("PRAGMA busy_timeout").fetchone()[0]

    try:
        for fail in (False, True):
            with factory() as db:
                conn = db.connection(execution_options={"zhimian_busy_timeout_ms": 17})
                raw = conn.connection.driver_connection
                assert timeout(raw) == 17
                if not fail:
                    db.commit()
            assert timeout(raw) == 15000
            with factory.begin() as db:
                reused = db.connection().connection.driver_connection
                assert reused is raw and timeout(reused) == 15000
        if not memory:
            with engine.connect() as a, engine.connect() as b:
                assert a.connection.driver_connection is not b.connection.driver_connection
                assert timeout(a.connection.driver_connection) == timeout(b.connection.driver_connection) == 15000
    finally:
        engine.dispose()


async def test_shutdown_timeout_keeps_engine_alive(env):
    from app.main import create_app

    cfg = env.settings.model_copy(update={"worker_heartbeat_shutdown_timeout_seconds": .04})
    app = create_app(cfg)
    pool = app.state.worker.heartbeat_pool
    disposed = []
    event.listen(app.state.engine, "engine_disposed", lambda engine: disposed.append(True))
    release = threading.Event()
    try:
        with pytest.raises(HeartbeatPoolShutdownError):
            async with app.router.lifespan_context(app):
                await block(pool, 1, release)
        assert not disposed and len(pool._outstanding) == 1
    finally:
        release.set()
        await pool.aclose(2)
        app.state.sse_poller.shutdown(wait=True)
        app.state.db_executor.shutdown(wait=True)
        app.state.engine.dispose()
    assert disposed == [True]
