"""P0-06C-R3 reliability regressions: BUSY retry, DecisionService, RAG/scripts."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sqlite3
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import (
    create_engine_for,
    init_db,
    is_sqlite_busy_error,
    make_session_factory,
    run_in_transaction,
    run_with_busy_retry,
)
from app.main import create_app
from app.models import (
    BackgroundTask,
    Generation,
    Guest,
    InterviewSession,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeVersion,
    Message,
    SessionEvent,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
VENV_PYTHON = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
QUESTION_BANK = REPO_ROOT / "data" / "raw" / "知面_题库.xlsx"


def _wrapped_busy(message: str = "database is locked", code: int = 517) -> OperationalError:
    orig = sqlite3.OperationalError(message)
    orig.sqlite_errorcode = code
    return OperationalError("UPDATE background_tasks SET status='running'", {}, orig)


class CountingFactory:
    def __init__(self, base_factory) -> None:
        self.base_factory = base_factory
        self.session_count = 0

    def __call__(self):
        self.session_count += 1
        return self.base_factory()


class FaultySessionFactory:
    """Fault injection at Session flush/commit stages with real SQLAlchemy errors."""

    def __init__(
        self,
        base_factory,
        *,
        fail_on: str,
        call_numbers: set[int] | None = None,
        exception_factory=_wrapped_busy,
        on_fail=None,
    ) -> None:
        self.base_factory = base_factory
        self.fail_on = fail_on
        self.call_numbers = call_numbers
        self.exception_factory = exception_factory
        self.on_fail = on_fail
        self.counts: Counter[str] = Counter()
        self.session_count = 0

    def __call__(self):
        db = self.base_factory()
        self.session_count += 1
        for method in ("flush", "commit"):
            if method != self.fail_on:
                continue
            original = getattr(db, method)

            def wrapper(*args, __orig=original, _method=method, **kwargs):
                self.counts[_method] += 1
                n = self.counts[_method]
                if self.call_numbers is None or n in self.call_numbers:
                    if self.on_fail is not None:
                        self.on_fail()
                    raise self.exception_factory()
                return __orig(*args, **kwargs)

            setattr(db, method, wrapper)
        return db


async def _start_pending_generation(env, client) -> tuple[str, str, str]:
    await env.create_guest(client)
    sid = (await env.create_interview(client))["id"]
    snap = await env.snapshot(client, sid)
    accepted = await env.submit_answer(
        client,
        sid,
        text="这是一段用于验证生成事务重试和租约隔离的回答内容。",
        snapshot=snap,
    )
    async with env.db() as db:
        task = db.execute(
            select(BackgroundTask).where(
                BackgroundTask.kind == "generation",
                BackgroundTask.ref_id == accepted["generationId"],
            )
        ).scalar_one()
        task_id = task.id
    return sid, accepted["generationId"], task_id


def _fake_finalize(calls: list[str], *, text: str = "重试后的追问") -> Any:
    async def fake(
        settings,
        llm,
        options,
        *,
        trigger_type: str,
        answer_text: str,
        generation_id: str,
        main_index: int | None = None,
        **kwargs,
    ):
        del settings, llm, trigger_type, answer_text, main_index, kwargs
        calls.append(generation_id)
        if options.get("canFollow"):
            decision = "follow_up"
            qid = options["followUpId"]
            parent = options["currentQuestion"]["id"]
            msg_text = text
        elif options.get("canNext"):
            decision = "next_question"
            qid = options["nextQuestion"]["id"]
            parent = None
            msg_text = options["nextQuestion"]["text"]
        else:
            decision = "ready_to_end"
            qid = None
            parent = None
            msg_text = None
        return {
            "decision": decision,
            "questionId": qid,
            "parentQuestionId": parent,
            "mainIndex": int(options["mainIndex"]),
            "text": msg_text,
            "triggerKeywords": [],
        }

    return fake


# ---------------------------------------------------------------------------
# Unified BUSY retry / transaction fault injection
# ---------------------------------------------------------------------------

def test_busy_error_detection_and_bounded_backoff_cap():
    assert is_sqlite_busy_error(_wrapped_busy("database is locked", 5))
    assert is_sqlite_busy_error(_wrapped_busy("database is locked", 517))
    assert is_sqlite_busy_error(sqlite3.OperationalError("database table is locked"))
    assert is_sqlite_busy_error(sqlite3.OperationalError("database schema is locked"))
    non_busy = OperationalError(
        "SELECT 1",
        {},
        sqlite3.OperationalError("no such table: missing"),
    )
    assert not is_sqlite_busy_error(non_busy)
    assert not is_sqlite_busy_error(ValueError("locked wording outside sqlite"))

    sleeps: list[float] = []
    calls = 0

    def always_busy():
        nonlocal calls
        calls += 1
        raise _wrapped_busy()

    with pytest.raises(OperationalError):
        run_with_busy_retry(
            always_busy,
            attempts=4,
            base_delay=0.4,
            max_delay=0.5,
            sleep=sleeps.append,
        )
    assert calls == 4
    assert sleeps == [0.4, 0.5, 0.5]


def test_run_in_transaction_rolls_back_and_uses_new_session_on_commit_busy(tmp_path):
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{(tmp_path / 'retry.sqlite3').as_posix()}",
        data_dir=tmp_path,
    )
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        base_factory = make_session_factory(engine, write=True)
        faulty = FaultySessionFactory(base_factory, fail_on="commit", call_numbers={1})
        seen_sessions: list[int] = []

        def operation(db: Session) -> str:
            seen_sessions.append(id(db))
            db.add(
                Guest(
                    id="guest_retry",
                    created_at=1000,
                    expires_at=2000,
                    last_seen_at=1000,
                    revoked_at=None,
                )
            )
            db.flush()
            return "ok"

        assert (
            run_in_transaction(
                faulty,
                operation,
                attempts=3,
                base_delay=0.01,
                max_delay=0.02,
                sleep=lambda _: None,
            )
            == "ok"
        )
        assert faulty.session_count == 2
        assert len(set(seen_sessions)) == 2
        assert engine.pool.checkedout() == 0
        with base_factory() as db:
            assert len(list(db.execute(select(Guest)).scalars())) == 1
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_run_in_transaction_non_busy_error_is_not_retried_and_releases_session(tmp_path):
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{(tmp_path / 'nonbusy.sqlite3').as_posix()}",
        data_dir=tmp_path,
    )
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        factory = CountingFactory(make_session_factory(engine, write=True))

        def operation(db: Session) -> None:
            db.add(
                Guest(
                    id="guest_nonbusy",
                    created_at=1000,
                    expires_at=2000,
                    last_seen_at=1000,
                    revoked_at=None,
                )
            )
            db.flush()
            raise ValueError("not a sqlite busy error")

        with pytest.raises(ValueError, match="not a sqlite busy error"):
            run_in_transaction(factory, operation, attempts=3, sleep=lambda _: None)
        assert factory.session_count == 1
        assert engine.pool.checkedout() == 0
        with make_session_factory(engine)() as db:
            assert list(db.execute(select(Guest)).scalars()) == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# DecisionService bounded retry (BEGIN / flush / COMMIT / non-BUSY)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_decision_update_flush_busy_retries_final_write_without_recalling_llm(env, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.decision_service.finalize_decision",
        _fake_finalize(calls, text="final write retried"),
    )
    async with env.client() as client:
        sid, gen_id, task_id = await _start_pending_generation(env, client)
        faulty = FaultySessionFactory(
            env.app.state.write_session_factory,
            fail_on="flush",
            call_numbers={2},
        )
        monkeypatch.setattr(env.app.state.decision_service, "session_factory", faulty)
        assert await env.app.state.worker.run_once() is True
        assert faulty.counts["flush"] >= 3
        assert faulty.session_count == 3  # prepare + failed final + retried final
        assert len(calls) == 1
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            task = db.get(BackgroundTask, task_id)
            assert gen is not None and gen.status == "completed"
            assert task is not None and task.status == "completed" and task.attempts == 1
            completed_events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            )
            assert len(completed_events) == 1
            msgs = list(
                db.execute(select(Message).where(Message.session_id == sid).order_by(Message.seq)).scalars()
            )
            assert len([m for m in msgs if m.role == "interviewer"]) == 2  # initial + one reply
            assert len([m for m in msgs if m.role == "candidate"]) == 1


@pytest.mark.asyncio
async def test_decision_commit_busy_retries_and_leaves_one_decision(env, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.decision_service.finalize_decision",
        _fake_finalize(calls, text="commit retried"),
    )
    async with env.client() as client:
        sid, gen_id, _task_id = await _start_pending_generation(env, client)
        faulty = FaultySessionFactory(
            env.app.state.write_session_factory,
            fail_on="commit",
            call_numbers={2},
        )
        monkeypatch.setattr(env.app.state.decision_service, "session_factory", faulty)
        assert await env.app.state.worker.run_once() is True
        assert faulty.counts["commit"] == 3  # prepare + failed final + retried final
        assert faulty.session_count == 3
        assert len(calls) == 1
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            assert gen is not None and gen.status == "completed"
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            )
            assert len(events) == 1
            msgs = list(db.execute(select(Message).where(Message.session_id == sid)).scalars())
            assert len([m for m in msgs if m.role == "interviewer"]) == 2
            assert len([m for m in msgs if m.role == "candidate"]) == 1


@pytest.mark.asyncio
async def test_decision_begin_busy_real_sqlite_lock_hits_bounded_limit(env, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.decision_service.finalize_decision",
        _fake_finalize(calls),
    )
    async with env.client() as client:
        sid, gen_id, task_id = await _start_pending_generation(env, client)
        worker = env.app.state.worker
        lease = worker._claim_task_lease()
        assert lease is not None and lease.task_id == task_id

        from sqlalchemy import create_engine

        short_engine = create_engine(
            env.settings.database_url,
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )

        @event.listens_for(short_engine, "connect")
        def _short_connect(dbapi_connection, _record):
            cur = dbapi_connection.cursor()
            cur.execute("PRAGMA busy_timeout=50")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()
            dbapi_connection.isolation_level = None

        @event.listens_for(short_engine, "begin")
        def _short_begin(conn):
            conn.exec_driver_sql("BEGIN IMMEDIATE")

        short_factory = CountingFactory(make_session_factory(short_engine, write=True))
        monkeypatch.setattr(env.app.state.decision_service, "session_factory", short_factory)
        writer = sqlite3.connect(str(env.settings.data_dir / "zhimian-test.sqlite3"), timeout=0.2)
        try:
            writer.execute("BEGIN IMMEDIATE")
            with pytest.raises(OperationalError):
                await asyncio.wait_for(
                    env.app.state.decision_service.execute_generation(
                        gen_id,
                        worker_task_id=lease.task_id,
                        lease_generation=lease.generation,
                    ),
                    timeout=5.0,
                )
            assert short_factory.session_count == 3
            assert calls == []
        finally:
            writer.rollback()
            writer.close()
            short_engine.dispose()
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            task = db.get(BackgroundTask, task_id)
            assert gen is not None and gen.status == "pending"
            assert task is not None and task.status == "running" and task.attempts == 1
            assert list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            ) == []


@pytest.mark.asyncio
async def test_decision_persistent_busy_stops_at_limit_without_llm_or_state_change(env, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.decision_service.finalize_decision",
        _fake_finalize(calls),
    )
    async with env.client() as client:
        sid, gen_id, task_id = await _start_pending_generation(env, client)
        faulty = FaultySessionFactory(
            env.app.state.write_session_factory,
            fail_on="commit",
            call_numbers=None,
        )
        monkeypatch.setattr(env.app.state.decision_service, "session_factory", faulty)
        with pytest.raises(OperationalError):
            await env.app.state.decision_service.execute_generation(gen_id)
        assert faulty.session_count == 3
        assert calls == []
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            task = db.get(BackgroundTask, task_id)
            assert gen is not None and gen.status == "pending"
            assert task is not None and task.status == "pending" and task.attempts == 0
            assert list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            ) == []


@pytest.mark.asyncio
async def test_decision_non_busy_error_not_retried(env, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.decision_service.finalize_decision",
        _fake_finalize(calls),
    )
    async with env.client() as client:
        _, gen_id, _task_id = await _start_pending_generation(env, client)
        faulty = FaultySessionFactory(
            env.app.state.write_session_factory,
            fail_on="commit",
            call_numbers=None,
            exception_factory=lambda: OperationalError(
                "SELECT 1",
                {},
                sqlite3.OperationalError("no such table: missing"),
            ),
        )
        monkeypatch.setattr(env.app.state.decision_service, "session_factory", faulty)
        with pytest.raises(OperationalError, match="no such table"):
            await env.app.state.decision_service.execute_generation(gen_id)
        assert faulty.session_count == 1
        assert calls == []


@pytest.mark.asyncio
async def test_concurrent_execute_generation_calls_only_one_llm_and_one_decision(env, monkeypatch):
    calls: list[str] = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake(settings, llm, options, *, trigger_type, answer_text, generation_id, main_index=None, **kwargs):
        del settings, llm, trigger_type, answer_text, main_index, kwargs
        calls.append(generation_id)
        entered.set()
        await release.wait()
        return {
            "decision": "follow_up",
            "questionId": options["followUpId"],
            "parentQuestionId": options["currentQuestion"]["id"],
            "mainIndex": int(options["mainIndex"]),
            "text": "并发唯一追问",
            "triggerKeywords": [],
        }

    monkeypatch.setattr("app.services.decision_service.finalize_decision", fake)
    async with env.client() as client:
        sid, gen_id, _task_id = await _start_pending_generation(env, client)
        first = asyncio.create_task(env.app.state.decision_service.execute_generation(gen_id))
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        second_result = await env.app.state.decision_service.execute_generation(gen_id)
        assert second_result["status"] == "in_progress"
        release.set()
        first_result = await asyncio.wait_for(first, timeout=3.0)
        assert first_result["status"] == "completed"
        assert len(calls) == 1
        async with env.db() as db:
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            )
            assert len(events) == 1
            msgs = list(db.execute(select(Message).where(Message.session_id == sid)).scalars())
            assert len([m for m in msgs if m.role == "interviewer"]) == 2
            assert len([m for m in msgs if m.role == "candidate"]) == 1


@pytest.mark.asyncio
async def test_duplicate_submission_during_commit_busy_retry_single_llm_and_decision(env, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.decision_service.finalize_decision",
        _fake_finalize(calls, text="retry duplicate guard"),
    )
    hook_entered = threading.Event()

    def on_fail_hook():
        hook_entered.set()
        time.sleep(0.25)

    async with env.client() as client:
        sid, gen_id, task_id = await _start_pending_generation(env, client)
        faulty = FaultySessionFactory(
            env.app.state.write_session_factory,
            fail_on="commit",
            call_numbers={2},
            on_fail=on_fail_hook,
        )
        monkeypatch.setattr(env.app.state.decision_service, "session_factory", faulty)
        first_task = asyncio.create_task(env.app.state.decision_service.execute_generation(gen_id))
        await asyncio.wait_for(asyncio.to_thread(hook_entered.wait, 3.0), timeout=4.0)
        second_result = await asyncio.wait_for(
            env.app.state.decision_service.execute_generation(gen_id), timeout=3.0
        )
        assert second_result["status"] == "in_progress"
        first_result = await asyncio.wait_for(first_task, timeout=3.0)
        assert first_result["status"] == "completed"
        assert len(calls) == 1
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            task = db.get(BackgroundTask, task_id)
            assert gen is not None and gen.status == "completed"
            assert task is not None and task.status == "completed"
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            )
            assert len(events) == 1
            msgs = list(db.execute(select(Message).where(Message.session_id == sid)).scalars())
            assert len([m for m in msgs if m.role == "interviewer"]) == 2
            assert len([m for m in msgs if m.role == "candidate"]) == 1


# ---------------------------------------------------------------------------
# Knowledge four-phase build and startup slow Embedding
# ---------------------------------------------------------------------------

def _probe_write_lock(db_path: Path) -> str:
    conn = sqlite3.connect(str(db_path), timeout=0.25)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return "FREE"
    except sqlite3.OperationalError as exc:
        return f"LOCKED:{exc}"
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_startup_knowledge_seed_slow_embedding_has_no_db_transaction(tmp_path):
    db_path = tmp_path / "startup.sqlite3"
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        data_dir=tmp_path,
        worker_enabled=False,
        enforce_origin_check=False,
    )
    app = create_app(settings)
    rag = app.state.rag
    original_embed = rag.embedder.embed_texts
    entered = asyncio.Event()
    release = asyncio.Event()
    embed_calls = 0

    async def slow_first_embed(texts):
        nonlocal embed_calls
        embed_calls += 1
        if embed_calls == 1:
            entered.set()
            await release.wait()
        return await original_embed(texts)

    rag.embedder.embed_texts = slow_first_embed
    ready = asyncio.Event()
    stop = asyncio.Event()

    async def run_app():
        async with app.router.lifespan_context(app):
            ready.set()
            await stop.wait()

    task = asyncio.create_task(run_app())
    try:
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        probe_result = await asyncio.to_thread(_probe_write_lock, db_path)
        assert probe_result == "FREE"
        assert app.state.engine.pool.checkedout() == 0
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # httpx ASGI calls wait for startup; release first below then health.
            release.set()
            await asyncio.wait_for(ready.wait(), timeout=15.0)
            health = await client.get("/healthz")
            assert health.status_code == 200
        with app.state.read_session_factory() as db:
            ver = rag.active_version(db)
            assert ver is not None and ver.status == "active"
            assert ver.document_count > 0 and ver.chunk_count > 0
        assert embed_calls > 1
        assert app.state.engine.pool.checkedout() == 0
    finally:
        release.set()
        stop.set()
        try:
            await asyncio.wait_for(task, timeout=10.0)
        except Exception:
            task.cancel()
            with pytest.raises((asyncio.CancelledError, Exception)):
                await task


@pytest.mark.asyncio
async def test_knowledge_build_failure_preserves_active_and_repeat_is_idempotent(env, monkeypatch):
    rag = env.app.state.rag
    read_factory = env.app.state.read_session_factory
    write_factory = env.app.state.write_session_factory
    with read_factory() as db:
        initial = rag.active_version(db)
        assert initial is not None
        initial_id = initial.id

    docs_v1 = [
        {
            "job_id": "java-backend",
            "title": "R3 独立版本 v1",
            "content": "R3 知识版本一：条件、方案、取舍与验证方式。",
            "revision": "r3-v1",
        }
    ]
    docs_v2 = [
        {
            "job_id": "java-backend",
            "title": "R3 独立版本 v2",
            "content": "R3 知识版本二：并发、重试上限与租约 fencing。",
            "revision": "r3-v2",
        }
    ]
    original_embed = rag.embedder.embed_texts
    embed_calls: list[list[str]] = []
    fail_first = {"enabled": True}

    async def flaky_embed(texts):
        embed_calls.append(list(texts))
        if fail_first["enabled"]:
            fail_first["enabled"] = False
            raise RuntimeError("simulated embedding failure")
        return await original_embed(texts)

    monkeypatch.setattr(rag.embedder, "embed_texts", flaky_embed)
    with pytest.raises(RuntimeError, match="simulated embedding failure"):
        await rag.build_version_detached(read_factory, write_factory, docs_v1, description="r3 v1")
    with read_factory() as db:
        assert rag.active_version(db).id == initial_id
        assert db.get(KnowledgeVersion, rag._normalize_version_documents(docs_v1)[2]) is None

    built_v1 = await rag.build_version_detached(read_factory, write_factory, docs_v1, description="r3 v1")
    assert built_v1["status"] == "active" and built_v1["action"] == "build"
    assert built_v1["documentCount"] == 1 and built_v1["chunkCount"] >= 1
    assert built_v1["reused"] is False
    v1_id = built_v1["versionId"]
    v1_embeds = len(embed_calls)

    built_v2 = await rag.build_version_detached(read_factory, write_factory, docs_v2, description="r3 v2")
    assert built_v2["status"] == "active" and built_v2["action"] == "build"
    v2_id = built_v2["versionId"]
    embeds_after_v2 = len(embed_calls)
    assert embeds_after_v2 == v1_embeds + 1
    with read_factory() as db:
        assert db.get(KnowledgeVersion, v1_id).status == "retired"
        assert db.get(KnowledgeVersion, v2_id).status == "active"
        assert db.get(KnowledgeVersion, initial_id).status == "retired"
        version_count = int(db.scalar(select(func.count()).select_from(KnowledgeVersion)) or 0)

    reactivated = await rag.build_version_detached(read_factory, write_factory, docs_v1, description="back v1")
    assert reactivated["versionId"] == v1_id
    assert reactivated["action"] == "reactivate" and reactivated["embedded"] is False
    assert len(embed_calls) == embeds_after_v2
    again = await rag.build_version_detached(read_factory, write_factory, docs_v1, description="again")
    assert again["versionId"] == v1_id
    assert again["action"] == "noop" and again["embedded"] is False
    assert len(embed_calls) == embeds_after_v2
    with read_factory() as db:
        assert rag.active_version(db).id == v1_id
        assert db.get(KnowledgeVersion, v2_id).status == "retired"
        assert int(db.scalar(select(func.count()).select_from(KnowledgeVersion)) or 0) == version_count
        assert db.scalar(select(func.count()).select_from(KnowledgeDocument).where(KnowledgeDocument.version_id == v1_id)) == 1
        assert int(db.scalar(select(func.count()).select_from(KnowledgeChunk).where(KnowledgeChunk.version_id == v1_id)) or 0) >= 1


@pytest.mark.asyncio
async def test_knowledge_persist_busy_retry_reuses_vectors_without_reembedding(env, monkeypatch):
    rag = env.app.state.rag
    read_factory = env.app.state.read_session_factory
    original_embed = rag.embedder.embed_texts
    embed_calls: list[list[str]] = []

    async def counting_embed(texts):
        embed_calls.append(list(texts))
        return await original_embed(texts)

    monkeypatch.setattr(rag.embedder, "embed_texts", counting_embed)
    docs = [
        {
            "job_id": "web-frontend",
            "title": "R3 BUSY 持久化重试",
            "content": "Embedding 只在阶段 B 执行一次，阶段 C BUSY 重试复用向量。",
            "revision": "r3-persist-busy",
        }
    ]
    faulty = FaultySessionFactory(
        env.app.state.write_session_factory,
        fail_on="commit",
        call_numbers={1},
    )
    result = await rag.build_version_detached(read_factory, faulty, docs, description="busy persist")
    assert result["status"] == "active" and result["action"] == "build"
    assert len(embed_calls) == 1
    assert faulty.session_count == 2
    assert faulty.counts["commit"] == 2
    with read_factory() as db:
        ver = rag.active_version(db)
        assert ver is not None and ver.id == result["versionId"]
        assert int(
            db.scalar(
                select(func.count())
                .select_from(KnowledgeDocument)
                .where(KnowledgeDocument.version_id == ver.id)
            )
            or 0
        ) == 1


@pytest.mark.asyncio
async def test_knowledge_persist_failure_preserves_previous_active_without_partial_rows(env, monkeypatch):
    rag = env.app.state.rag
    read_factory = env.app.state.read_session_factory
    with read_factory() as db:
        initial_id = rag.active_version(db).id
    original_embed = rag.embedder.embed_texts

    async def counting_embed(texts):
        return await original_embed(texts)

    monkeypatch.setattr(rag.embedder, "embed_texts", counting_embed)
    docs = [
        {
            "job_id": "web-frontend",
            "title": "R3 持久化失败保护",
            "content": "阶段 C 失败时不能激活半成品，也不能破坏原有 active 版本。",
            "revision": "r3-persist-fail",
        }
    ]
    faulty = FaultySessionFactory(
        env.app.state.write_session_factory,
        fail_on="commit",
        call_numbers=None,
        exception_factory=lambda: RuntimeError("simulated persist failure"),
    )
    with pytest.raises(RuntimeError, match="simulated persist failure"):
        await rag.build_version_detached(read_factory, faulty, docs, description="persist fail")
    assert faulty.session_count == 1
    new_version_id = rag._normalize_version_documents(docs)[2]
    with read_factory() as db:
        assert rag.active_version(db).id == initial_id
        assert db.get(KnowledgeVersion, new_version_id) is None
        assert list(
            db.execute(select(KnowledgeDocument).where(KnowledgeDocument.version_id == new_version_id)).scalars()
        ) == []
        assert list(
            db.execute(select(KnowledgeChunk).where(KnowledgeChunk.version_id == new_version_id)).scalars()
        ) == []


@pytest.mark.asyncio
async def test_knowledge_detached_slow_embedding_keeps_write_lock_free(env, monkeypatch):
    rag = env.app.state.rag
    original_embed = rag.embedder.embed_texts
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_embed(texts):
        entered.set()
        await release.wait()
        return await original_embed(texts)

    monkeypatch.setattr(rag.embedder, "embed_texts", slow_embed)
    docs = [
        {
            "job_id": "java-backend",
            "title": "R3 慢速 Embedding",
            "content": "慢速 Embedding 期间不能持有数据库写锁或 Session。",
            "revision": "r3-slow",
        }
    ]
    task = asyncio.create_task(
        rag.build_version_detached(
            env.app.state.read_session_factory,
            env.app.state.write_session_factory,
            docs,
            description="slow",
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        probe = await asyncio.to_thread(_probe_write_lock, _db_path(env))
        assert probe == "FREE"
        assert env.app.state.engine.pool.checkedout() == 0
        async with env.client() as client:
            resp = await client.get("/healthz")
            assert resp.status_code == 200
    finally:
        release.set()
    result = await asyncio.wait_for(task, timeout=5.0)
    assert result["status"] == "active"


def _db_path(env) -> Path:
    return env.settings.data_dir / "zhimian-test.sqlite3"


# ---------------------------------------------------------------------------
# Ops scripts: isolated temp database evidence
# ---------------------------------------------------------------------------

def _script_env(tmp_path: Path, db_name: str = "script.sqlite3") -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "ZHIMIAN_DATABASE_URL": f"sqlite:///{(tmp_path / db_name).as_posix()}",
            "ZHIMIAN_DATA_DIR": str(tmp_path),
            "ZHIMIAN_QUESTION_BANK_PATH": str(QUESTION_BANK),
            "ZHIMIAN_WORKER_ENABLED": "false",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return env


def _run_script(script: str, env: dict[str, str]) -> dict[str, Any]:
    completed = subprocess.run(
        [str(VENV_PYTHON), str(BACKEND_DIR / "scripts" / script)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert completed.returncode == 0, (completed.returncode, completed.stdout, completed.stderr)
    return json.loads(completed.stdout)


def test_script_init_db_isolated_and_idempotent(tmp_path):
    env = _script_env(tmp_path, "init.sqlite3")
    first = _run_script("init_db.py", env)
    second = _run_script("init_db.py", env)
    assert first["rubricCount"] == 2 and second["rubricCount"] == 2
    assert first["seededRubricIds"] == second["seededRubricIds"]
    engine = create_engine_for(Settings(env="test", database_url=env["ZHIMIAN_DATABASE_URL"], data_dir=tmp_path))
    try:
        with make_session_factory(engine)() as db:
            from app.models import RubricVersion

            assert int(db.scalar(select(func.count()).select_from(RubricVersion)) or 0) == 2
    finally:
        engine.dispose()


def test_script_import_question_bank_isolated_and_idempotent(tmp_path):
    env = _script_env(tmp_path, "bank.sqlite3")
    first = _run_script("import_question_bank.py", env)
    second = _run_script("import_question_bank.py", env)
    assert first["reused"] is False and first["questionCount"] > 0
    assert second["reused"] is True and second["questionCount"] == first["questionCount"]
    assert first["versionCount"] == 1 and second["versionCount"] == 1
    assert first["activeVersions"] == second["activeVersions"]
    engine = create_engine_for(Settings(env="test", database_url=env["ZHIMIAN_DATABASE_URL"], data_dir=tmp_path))
    try:
        with make_session_factory(engine)() as db:
            from app.models import Question, QuestionBankVersion

            assert int(db.scalar(select(func.count()).select_from(Question)) or 0) == first["questionCount"]
            assert int(db.scalar(select(func.count()).select_from(QuestionBankVersion)) or 0) == 1
    finally:
        engine.dispose()


def test_script_seed_knowledge_isolated_and_idempotent(tmp_path):
    env = _script_env(tmp_path, "knowledge.sqlite3")
    first = _run_script("seed_knowledge.py", env)
    second = _run_script("seed_knowledge.py", env)
    assert first["status"] == "active" and first["verifiedDocumentCount"] > 0
    assert first["verifiedChunkCount"] > 0
    assert second["knowledgeVersion"] == first["knowledgeVersion"]
    assert second["versionCount"] == first["versionCount"] == 1
    assert second["activeVersions"] == first["activeVersions"]
    assert second["verifiedDocumentCount"] == first["verifiedDocumentCount"]
    assert second["verifiedChunkCount"] == first["verifiedChunkCount"]


@pytest.mark.asyncio
async def test_script_smoke_e2e_uses_isolated_paths(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("smoke_e2e_r3_test", BACKEND_DIR / "scripts" / "smoke_e2e.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    acceptance = tmp_path / "acceptance"
    monkeypatch.setattr(module, "ACCEPTANCE_DIR", acceptance)
    monkeypatch.setattr(module, "DB_PATH", acceptance / "e2e.sqlite3")
    monkeypatch.setattr(module, "AUDIO_DIR", acceptance / "audio")
    monkeypatch.setattr(module, "RESULT_PATH", acceptance / "e2e_result.json")
    result = await asyncio.wait_for(module.run_smoke(), timeout=60.0)
    assert result["ok"] is True
    assert result["report"]["status"] == "ready"
    assert result["sseEndedEventReplayed"] is True
    assert (acceptance / "e2e.sqlite3").is_file()
    assert (acceptance / "e2e_result.json").is_file()
