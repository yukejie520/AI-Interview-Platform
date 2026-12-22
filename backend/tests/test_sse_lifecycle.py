"""Phase B: lifecycle invariants using local TCP, real SQLite and bounded gates."""
import asyncio
from contextlib import asynccontextmanager
import math
import socket
import sqlite3
import sys
import threading
import time

import httpx
import pytest
import uvicorn
from sqlalchemy import event

from app.api import public_interactions as route
from app.main import create_app
from app.services.sse_polling import SsePollingPool, SsePollingClosed


async def until(check, timeout=3):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(.005)


@pytest.mark.parametrize("base,cap,streak,expected", [
    (.25, 2., 1, .25), (.25, 2., 3, 1.), (.25, 2., 4, 2.),
    *[(.25, 2., n, 2.) for n in (1025, 1100, 100000, 10**1000)],
    (math.ulp(0.), sys.float_info.max, 1100, math.ldexp(math.ulp(0.), 1099)),
    (math.ulp(0.), sys.float_info.max, 2099, sys.float_info.max),
    (.75, 1., 2, 1.),
])
def test_saturated_backoff(base, cap, streak, expected):
    assert route._overload_delay(base, cap, streak) == expected


@pytest.mark.parametrize("args", [(0, 1, 1), (-1, 2, 1), (1, .5, 1),
                                  (math.inf, math.inf, 1), (1, math.nan, 1),
                                  (math.nan, 2, 1), (1, 2, 0), (1, 2, 3.1)])
def test_invalid_backoff(args):
    with pytest.raises(ValueError):
        route._overload_delay(*args)


@pytest.mark.asyncio
async def test_repeated_submit_failure_transfers_no_slot(monkeypatch):
    pool = SsePollingPool(max_workers=2)
    try:
        def reject(*args):
            raise RuntimeError("injected submit rejection")
        with monkeypatch.context() as scoped:
            scoped.setattr(pool._executor, "submit", reject)
            for _ in range(5):
                with pytest.raises(RuntimeError, match="injected"):
                    await pool.run(lambda: 1)
        snap = pool.snapshot()
        assert (snap["active"], snap["waiting"], snap["completed"], snap["failed"]) == (0, 0, 0, 5)
        assert pool._semaphore._value == 2
        assert await asyncio.gather(pool.run(lambda: 1), pool.run(lambda: 2)) == [1, 2]
        assert pool._semaphore._value == 2
        print("submit recovery", pool.snapshot())
    finally:
        pool.shutdown()


@pytest.mark.asyncio
async def test_owner_cancel_during_auth():
    started, cleaned = asyncio.Event(), asyncio.Event()
    class Request:
        async def receive(self):
            await asyncio.Future()
    async def auth():
        started.set()
        try:
            await asyncio.Future()
        finally:
            cleaned.set()
    task = asyncio.create_task(route._watch_initial_auth(Request(), auth()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()


@asynccontextmanager
async def serve(app):
    # Real Uvicorn on an OS-selected loopback port; no existing process or port.
    completed = asyncio.Queue()
    async def observed(scope, receive, send):
        try:
            await app(scope, receive, send)
        finally:
            if scope.get("path", "").endswith("/events"):
                completed.put_nowait(time.perf_counter())
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(observed, lifespan="off", log_level="critical", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        await until(lambda: server.started)
        yield port, completed
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        sock.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["waiting", "query", "backoff"])
async def test_tcp_disconnect_during_initial_auth(env, monkeypatch, stage):
    state = env.app.state
    pool = SsePollingPool(max_workers=1, queue_max=0 if stage == "backoff" else 1)
    entered, release, query_closed = (threading.Event() for _ in range(3))
    owner = threading.get_ident()
    queries = []
    orig = route.get_valid_guest
    def gated(*args):
        queries.append(threading.get_ident())
        assert queries[-1] != owner
        if stage == "query":
            entered.set()
            assert release.wait(6)
        return orig(*args)
    real_factory = state.read_session_factory
    from contextlib import contextmanager
    @contextmanager
    def audited_factory():
        try:
            with real_factory() as db:
                yield db
        finally:
            query_closed.set()
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        cookie = client.cookies.get(env.settings.guest_cookie_name)
    monkeypatch.setattr(route, "get_valid_guest", gated)
    monkeypatch.setitem(state._state, "read_session_factory", audited_factory)
    monkeypatch.setitem(state._state, "sse_poller", pool)
    monkeypatch.setattr(env.settings, "sse_poll_backoff_base_seconds", 2.)
    blocker = None
    if stage != "query":
        def occupy():
            entered.set()
            assert release.wait(6)
        blocker = asyncio.create_task(pool.run(occupy))
        await until(entered.is_set)
    try:
        async with serve(env.app) as (port, completed):
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write((f"GET /api/v1/interviews/{sid}/events HTTP/1.1\r\nHost: localhost\r\n"
                          f"Cookie: {env.settings.guest_cookie_name}={cookie}\r\n\r\n").encode())
            await writer.drain()
            try:
                if stage == "query":
                    await until(entered.is_set)
                else:
                    await until(lambda: pool.snapshot()["waiting" if stage == "waiting" else "rejected"] == 1)
            finally:
                disconnected = time.perf_counter()
                writer.close()
                await writer.wait_closed()
            ended = await asyncio.wait_for(completed.get(), .8)
            assert not release.is_set()
            assert pool.snapshot()["waiting"] == 0 and pool.snapshot()["active"] == 1
            assert pool._semaphore._value == 0
            assert not query_closed.is_set()
            assert len(queries) == int(stage == "query")
            release.set()
            await until(lambda: pool.snapshot()["active"] == 0)
            assert query_closed.is_set() == (stage == "query")
            assert pool._semaphore._value == 1
            assert state.engine.pool.checkedout() == 0
            print("tcp", stage, "route_end_ms", round(1000*(ended-disconnected), 2), pool.snapshot())
    finally:
        release.set()
        if blocker:
            await blocker
        pool.shutdown()


@pytest.mark.asyncio
async def test_shared_deadline_locked_sqlite_and_executor_joins(env, tmp_path):
    path = tmp_path / "locked.sqlite3"
    app = create_app(env.settings.model_copy(update={
        "database_url": "sqlite:///" + path.as_posix(), "sse_poll_max_workers": 1,
        "worker_heartbeat_shutdown_timeout_seconds": .18}))
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    state = app.state
    entered = [threading.Event() for _ in range(5)]
    disposed = []
    event.listen(state.engine, "engine_disposed", lambda _: disposed.append(time.perf_counter()))
    def locked(i):
        with state.write_session_factory() as session:
            entered[i].set()
            session.connection()  # BEGIN IMMEDIATE contends for the real file lock
    holder = sqlite3.connect(path)
    holder.execute("BEGIN IMMEDIATE")
    ticks = []
    async def tick():
        while True:
            ticks.append(time.perf_counter())
            await asyncio.sleep(.01)
    ticker = asyncio.create_task(tick())
    sse = asyncio.create_task(state.sse_poller.run(lambda: locked(4)))
    db = [state.db_executor.submit(locked, i) for i in range(4)]
    queued_ran = threading.Event()
    queued = state.db_executor.submit(queued_ran.set)
    waiter = None
    try:
        await until(lambda: all(x.is_set() for x in entered))
        waiter = asyncio.create_task(state.sse_poller.run(lambda: pytest.fail("waiter ran")))
        await until(lambda: state.sse_poller.snapshot()["waiting"] == 1)
        start = time.perf_counter()
        with pytest.raises(TimeoutError, match="deadline"):
            await ctx.__aexit__(None, None, None)
        elapsed = time.perf_counter()-start
        assert .13 <= elapsed < .8 and not disposed
        assert state.shutdown_state == "JOINING_EXECUTORS"
        assert not state.shutdown_task.done() and not state.shutdown_join.done()
        assert all(t.is_alive() for t in state.shutdown_threads)
        assert queued.cancelled() and not queued_ran.is_set()
        with pytest.raises(SsePollingClosed):
            await waiter
        with pytest.raises(SsePollingClosed):
            await state.sse_poller.run(lambda: None)
        assert state.sse_poller.snapshot()["active"] == 1
        worst_ms = 1000 * max(b-a for a, b in zip(ticks, ticks[1:]))
        print("shutdown deadline ms", round(elapsed*1000,1), "ticker max gap ms", round(worst_ms,1),
              "ticks", len(ticks), "state", state.shutdown_state)
        assert len(ticks) >= 5 and worst_ms < 120
    finally:
        holder.rollback()
        holder.close()
        await asyncio.gather(sse, *(asyncio.wrap_future(f) for f in db))
        if waiter:
            await asyncio.gather(waiter, return_exceptions=True)
        if hasattr(state, "shutdown_task"):
            await asyncio.wait_for(asyncio.shield(state.shutdown_task), 4)
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)
    assert state.shutdown_state == "CLOSED" and len(disposed) == 1
    assert state.sse_poller.snapshot()["active"] == state.sse_poller.snapshot()["waiting"] == 0
    assert all(not t.is_alive() for t in state.shutdown_threads)

@pytest.mark.asyncio
async def test_tcp_reopen_after_submit_rejection_and_normal_disconnects(env, monkeypatch):
    state = env.app.state
    pool = state.sse_poller
    async with env.client() as local:
        await env.create_guest(local)
        sid = (await env.create_interview(local))["id"]
        cookie = local.cookies.get(env.settings.guest_cookie_name)
    async with serve(env.app) as (port, completed):
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False,
                                     cookies={env.settings.guest_cookie_name: cookie}) as client:
            path = f"/api/v1/interviews/{sid}/events"
            with monkeypatch.context() as scope:
                def reject(*args):
                    raise RuntimeError("one controlled submission failure")
                scope.setattr(pool._executor, "submit", reject)
                failed = await client.get(path)
                assert failed.status_code == 500
                await asyncio.wait_for(completed.get(), 1)
            assert pool.snapshot()["active"] == pool.snapshot()["waiting"] == 0
            for _ in range(20):
                async with client.stream("GET", path) as response:
                    assert response.status_code == 200
                    assert response.headers["content-type"].startswith("text/event-stream")
                    await asyncio.sleep(.03)
                    async with asyncio.timeout(2):
                        first = await anext(response.aiter_bytes())
                    assert b"event:" in first and b"data:" in first
                await asyncio.wait_for(completed.get(), 1)
            await until(lambda: pool.snapshot()["active"] == 0)
            assert pool.snapshot()["waiting"] == state.engine.pool.checkedout() == 0
            assert (await client.get("/healthz")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["sse", "db"])
async def test_clean_lifespan_join_keeps_loop_responsive(env, kind):
    app = create_app(env.settings)
    state = app.state
    gate, entered = threading.Event(), threading.Event()
    def work():
        entered.set()
        assert gate.wait(4)
    ticks = []
    async def ticker():
        while True:
            ticks.append(time.perf_counter())
            await asyncio.sleep(.01)
    t = asyncio.create_task(ticker())
    timer = None
    try:
        async with app.router.lifespan_context(app):
            if kind == "sse":
                completion = asyncio.create_task(state.sse_poller.run(work))
            else:
                completion = asyncio.wrap_future(state.db_executor.submit(work))
            await until(entered.is_set)
            ticks.clear()
            start = time.perf_counter()
            timer = threading.Timer(1., gate.set)
            timer.start()
        end = time.perf_counter()
        await completion
        samples = [start, *ticks, end]
        worst = max(b-a for a,b in zip(samples,samples[1:]))
        assert worst < .15 and len(ticks) > 15
        assert state.shutdown_state == "CLOSED"
        print("lifespan", kind, "max gap ms", round(worst*1000,2), "ticks", len(ticks))
    finally:
        gate.set()
        if timer:
            timer.cancel()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)


@pytest.mark.asyncio
async def test_tcp_sustained_synthetic_overload_resumes_real_stream(env, monkeypatch):
    """A single localhost connection; inject overload states, not load."""
    pool = env.app.state.sse_poller
    run = pool.run
    original_sleep = asyncio.sleep
    with_auth = 0
    delays = []
    class Clock:
        def __getattr__(self, key):
            return getattr(asyncio, key)
        async def sleep(self, seconds):
            if with_auth <= 1101 and seconds != .25:
                delays.append(seconds)
                await original_sleep(0)
            else:
                await original_sleep(seconds)
    async def controlled(fn):
        nonlocal with_auth
        with_auth += 1
        if 2 <= with_auth <= 1101:
            raise route.SsePollingOverloaded("synthetic capacity state")
        return await run(fn)
    monkeypatch.setattr(pool, "run", controlled)
    monkeypatch.setattr(route, "asyncio", Clock())
    monkeypatch.setattr(env.settings, "sse_poll_backoff_base_seconds", .01)
    monkeypatch.setattr(env.settings, "sse_poll_backoff_max_seconds", .02)
    async with env.client() as local:
        await env.create_guest(local)
        sid = (await env.create_interview(local))["id"]
        cookie = local.cookies.get(env.settings.guest_cookie_name)
    async with serve(env.app) as (port, completed):
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False,
                                     cookies={env.settings.guest_cookie_name: cookie}) as client:
            async with client.stream("GET", f"/api/v1/interviews/{sid}/events") as response:
                assert response.status_code == 200
                async with asyncio.timeout(3):
                    assert b"event:" in await anext(response.aiter_bytes())
            await asyncio.wait_for(completed.get(), 1)
    assert delays == [.01] + [.02] * 1099
    print("one TCP stream resumed after", len(delays), "synthetic rejections; max delay", max(delays))
