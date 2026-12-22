"""Startup checks against file-backed SQLite via the application's own Engine."""
import time
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import event, inspect

from app.config import Settings
from app.db import _check_sqlite_lease_clock, create_engine_for, init_db
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, env="test", worker_enabled=True, data_dir=tmp_path,
                    database_url=f"sqlite:///{(tmp_path / 'runtime.db').as_posix()}")


@pytest.fixture
def engine(settings):
    db = create_engine_for(settings)
    try:
        yield db
    finally:
        db.dispose()


def override(engine, name, arity, result):
    @event.listens_for(engine, "connect")
    def install(connection, record):
        connection.create_function(name, arity, result)


def test_real_engine_probes_before_schema(engine):
    queries = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, many):
        queries.append((id(conn.connection.driver_connection), statement))

    init_db(engine)
    version = next(i for i, (_, sql) in enumerate(queries) if sql == "SELECT sqlite_version()")
    clock = next(i for i, (_, sql) in enumerate(queries) if "unixepoch(" in sql)
    ddl = next(i for i, (_, sql) in enumerate(queries) if "CREATE TABLE" in sql)
    assert version < clock < ddl
    assert queries[version][0] == queries[clock][0]
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 15000
        assert conn.exec_driver_sql("SELECT unixepoch('now','subsec')").scalar_one() > 0


def test_exact_minimum_supported(engine):
    override(engine, "sqlite_version", 0, lambda: "3.42.0")
    override(engine, "unixepoch", 2, lambda now, precision: time.time())
    init_db(engine)
    assert "background_tasks" in inspect(engine).get_table_names()


def test_old_runtime_rejected_even_with_working_clock(engine):
    override(engine, "sqlite_version", 0, lambda: "3.41.99")
    override(engine, "unixepoch", 2, lambda *args: time.time())
    with pytest.raises(RuntimeError, match="3.41.99.*unixepoch.*3.42.0"):
        init_db(engine)
    assert not inspect(engine).get_table_names()


@pytest.mark.parametrize("value", [
    None, float("nan"), float("inf"), float("-inf"), "1700000000",
    0, -1, 1_800_000_000_000, 10**15,
])
def test_unusable_clock_rejected(engine, value):
    # SQLite converts a NaN from a Python UDF to SQL NULL.
    override(engine, "sqlite_version", 0, lambda: "3.49.1")
    override(engine, "unixepoch", 2, lambda *args: value)
    with pytest.raises(RuntimeError, match="3.49.1.*unixepoch.*3.42.0"):
        init_db(engine)
    assert not inspect(engine).get_table_names()


@pytest.mark.parametrize("broken", ["sqlite_version", "unixepoch"])
def test_query_failure_is_sanitized(engine, broken):
    def fail(*args):
        raise ValueError("private-driver-detail")

    if broken == "unixepoch":
        override(engine, "sqlite_version", 0, lambda: "3.49.1")
    override(engine, broken, 0 if broken == "sqlite_version" else 2, fail)
    with pytest.raises(RuntimeError) as exc:
        init_db(engine)
    message = str(exc.value)
    assert broken in message and "3.42.0" in message
    assert ("unknown" if broken == "sqlite_version" else "3.49.1") in message
    assert "private-driver-detail" not in message and exc.value.__suppress_context__


def test_non_sqlite_does_not_probe():
    engine = Mock()
    engine.dialect.name = "postgresql"
    _check_sqlite_lease_clock(engine)
    engine.connect.assert_not_called()


async def test_lifespan_rejects_before_worker_start(settings, monkeypatch):
    app = create_app(settings)
    worker = app.state.worker
    start = AsyncMock()
    monkeypatch.setattr(worker, "start", start)
    override(app.state.engine, "unixepoch", 2, lambda *args: None)
    try:
        with pytest.raises(RuntimeError, match="unixepoch.*NULL"):
            async with app.router.lifespan_context(app):
                pytest.fail("startup accepted a missing clock")
        start.assert_not_called()
        assert not inspect(app.state.engine).get_table_names()
    finally:
        await worker.heartbeat_pool.aclose()
        app.state.sse_poller.shutdown(wait=True)
        app.state.db_executor.shutdown(wait=True)
        app.state.engine.dispose()
