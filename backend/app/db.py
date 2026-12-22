"""Database engine/session helpers.

SQLite uses WAL mode. Read-only sessions start with deferred ``BEGIN`` so they
never acquire a writer lock; write sessions (held only for short synchronous
transactions) use ``BEGIN IMMEDIATE`` to keep read-modify-write serializable.
Busy failures use a small bounded retry with backoff instead of relying on an
ever-growing timeout.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import Settings

T = TypeVar("T")

WRITE_OPTION = "zhimian_write"
SQLITE_BUSY_MAX_ATTEMPTS = 3
SQLITE_BUSY_BASE_DELAY_SECONDS = 0.05
SQLITE_BUSY_MAX_DELAY_SECONDS = 0.5
SQLITE_BUSY_CODES = {5, 6}  # SQLITE_BUSY, SQLITE_LOCKED (base result codes)


class Base(DeclarativeBase):
    pass


def is_sqlite_busy_error(exc: BaseException) -> bool:
    """Return True for SQLite lock/busy errors, including wrapped driver errors."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = getattr(current, "sqlite_errorcode", None)
        if isinstance(code, int) and code >= 0:
            # Python exposes SQLite extended result codes (for example
            # SQLITE_BUSY_SNAPSHOT = 517); compare the primary result code.
            if (code & 0xFF) in SQLITE_BUSY_CODES:
                return True
        text = str(current).lower()
        if (
            "database is locked" in text
            or "database table is locked" in text
            or "database schema is locked" in text
        ):
            return True
        current = getattr(current, "orig", None) or current.__cause__ or current.__context__
    return False


def run_with_busy_retry(
    operation: Callable[[], T],
    *,
    attempts: int = SQLITE_BUSY_MAX_ATTEMPTS,
    base_delay: float = SQLITE_BUSY_BASE_DELAY_SECONDS,
    max_delay: float = SQLITE_BUSY_MAX_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run a synchronous operation with bounded retries for SQLite BUSY errors.

    Only lock/busy errors are retried; every other exception propagates on the
    first attempt.  Backoff is exponential but capped by ``max_delay``.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    if base_delay < 0 or max_delay < 0:
        raise ValueError("delays must be >= 0")
    for attempt in range(attempts):
        try:
            return operation()
        except BaseException as exc:
            if not is_sqlite_busy_error(exc) or attempt + 1 >= attempts:
                raise
            delay = min(max_delay, base_delay * (2 ** attempt))
            sleep(delay)
    raise AssertionError("unreachable")


def create_engine_for(settings: Settings) -> Engine:
    url = settings.database_url
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_connection, _record):  # pragma: no cover - driver glue
            cur = dbapi_connection.cursor()
            cur.execute("PRAGMA busy_timeout=15000")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()
            dbapi_connection.isolation_level = None

        @event.listens_for(engine, "checkout")
        @event.listens_for(engine, "checkin")
        def _reset_timeout(connection, _record, *_):
            if connection is not None:
                connection.execute("PRAGMA busy_timeout=15000").close()

        @event.listens_for(engine, "begin")
        def _on_begin(conn):  # pragma: no cover - driver glue
            options = conn.get_execution_options()
            ms = int(options.get("zhimian_busy_timeout_ms", 15000))
            conn.exec_driver_sql(f"PRAGMA busy_timeout={ms}")
            if options.get(WRITE_OPTION):
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                conn.exec_driver_sql("BEGIN")

    return engine


def make_session_factory(engine: Engine, *, write: bool = False) -> sessionmaker[Session]:
    """Create a session factory.

    ``write=True`` binds sessions to BEGIN IMMEDIATE transactions. The default
    is a read/deferred factory suitable for GET endpoints, SSE polling and
    report reads. Long external calls must never happen while holding a write
    session; use short boundaries around each DB phase.
    """
    bind = engine.execution_options(**{WRITE_OPTION: True}) if write else engine
    return sessionmaker(bind=bind, autoflush=False, expire_on_commit=False, future=True)


def _check_sqlite_lease_clock(engine: Engine) -> None:
    """Probe the actual runtime before schema initialization or worker startup."""
    if engine.dialect.name != "sqlite":
        return

    version = "unknown"

    def failure(reason: str) -> RuntimeError:
        return RuntimeError(f"SQLite {version}: {reason}. Upgrade to SQLite 3.42.0 or later.")

    # Separate reads retain the version if unixepoch itself is unavailable.
    clock = "unixepoch('now', 'subsec')"
    try:
        with engine.connect() as conn:
            raw = conn.exec_driver_sql("SELECT sqlite_version()").scalar_one()
            if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", raw):
                raise failure("invalid sqlite_version()")
            version = raw
            if tuple(map(int, version.split("."))) < (3, 42, 0):
                raise failure(f"version too old for {clock}")

            # Sanity check only. Lease ownership always uses the SQL clock.
            before = time.time()
            epoch = conn.exec_driver_sql("SELECT unixepoch('now', 'subsec')").scalar_one()
    except SQLAlchemyError:
        # Never include connection details or raw driver messages.
        probe = "sqlite_version()" if version == "unknown" else clock
        raise failure(f"cannot query {probe}") from None

    if type(epoch) not in (float, int) or not math.isfinite(epoch):
        raise failure(f"{clock} must return a finite number, not NULL or non-numeric data")
    if not before - 60 <= epoch <= time.time() + 60:
        raise failure(f"{clock} did not return current Unix epoch seconds")


def init_db(engine: Engine) -> None:
    from . import models  # noqa: F401  (register mappers)

    _check_sqlite_lease_clock(engine)
    Base.metadata.create_all(engine)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    db = factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def run_in_transaction(
    factory: sessionmaker[Session],
    operation: Callable[[Session], T],
    *,
    attempts: int = SQLITE_BUSY_MAX_ATTEMPTS,
    base_delay: float = SQLITE_BUSY_BASE_DELAY_SECONDS,
    max_delay: float = SQLITE_BUSY_MAX_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run a short synchronous DB operation in a fresh session with BUSY retry.

    Every attempt creates a new Session.  Any exception (including a BUSY at
    BEGIN, flush or commit) rolls back and closes that Session before the next
    attempt.  ``operation`` must therefore be a self-contained DB-only unit of
    work; external API calls must never be placed inside it.
    """

    def attempt() -> T:
        db = factory()
        try:
            result = operation(db)
            db.commit()
            return result
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    return run_with_busy_retry(
        attempt,
        attempts=attempts,
        base_delay=base_delay,
        max_delay=max_delay,
        sleep=sleep,
    )


class SessionProvider:
    """Provides short-lived DB sessions/factories to report pipelines.

    Used where legacy call sites were given a single Session that stayed open
    across model/ASR awaits. Each read/write scope opens and closes its own
    short transaction.  A provider may carry a task lease fence; all writes
    then verify the lease inside the same transaction before mutating data.
    """

    def __init__(
        self,
        read_session_factory: sessionmaker[Session],
        write_session_factory: sessionmaker[Session],
        *,
        fence: Any = None,
        executor: Any = None,
    ) -> None:
        self.read_factory = read_session_factory
        self.write_factory = write_session_factory
        self.fence = fence
        self.executor = executor

    def with_fence(self, fence: Any) -> "SessionProvider":
        return SessionProvider(
            self.read_factory,
            self.write_factory,
            fence=fence,
            executor=self.executor,
        )

    @contextmanager
    def read(self) -> Iterator[Session]:
        db = self.read_factory()
        try:
            yield db
        finally:
            db.rollback()
            db.close()

    def read_transaction(self, operation: Callable[[Session], T]) -> T:
        with self.read() as db:
            return operation(db)

    def write(self, operation: Callable[[Session], T]) -> T:
        def guarded(db: Session) -> T:
            if self.fence is not None:
                from .services.task_lease import require_lease

                require_lease(db, self.fence)
            return operation(db)

        return run_in_transaction(self.write_factory, guarded)

    async def run_read(self, operation: Callable[[Session], T]) -> T:
        """Run a short read transaction in a worker thread (isolated Session)."""
        return await self._run_in_executor(lambda: self.read_transaction(operation))

    async def run_write(self, operation: Callable[[Session], T]) -> T:
        """Run a fenced short write transaction in a worker thread."""
        return await self._run_in_executor(lambda: self.write(operation))

    async def _run_in_executor(self, fn: Callable[[], T]) -> T:
        loop = asyncio.get_running_loop()
        if self.executor is not None:
            return await loop.run_in_executor(self.executor, fn)
        return await asyncio.to_thread(fn)
