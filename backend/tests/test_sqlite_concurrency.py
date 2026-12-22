"""Permanent SQLite concurrency regressions for SSE, API reads/writes and workers."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session as OrmSession
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.db import is_sqlite_busy_error, run_with_busy_retry
from app.errors import AppError
from app.models import (
    AudioResource,
    BackgroundTask,
    Claim,
    ClaimEvidence,
    Generation,
    InterviewSession,
    Message,
    Question,
    Report,
    ReportVersion,
    RetrievalRecord,
    SessionEvent,
    TranscriptionTask,
    VerificationRecord,
)
from app.services.sse_polling import (
    SsePollingClosed,
    SsePollingOverloaded,
    SsePollingPool,
)
from app.worker import TaskWorker

MIN_WEBM = b"\x1a\x45\xdf\xa3"


def _db_path(env) -> Path:
    return env.settings.data_dir / "zhimian-test.sqlite3"


async def _write_lock_is_free(env) -> bool:
    """Try to acquire SQLite's writer lock briefly; fail if a writer is held."""
    def probe() -> bool:
        conn = sqlite3.connect(str(_db_path(env)), timeout=0.25)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
            return True
        except sqlite3.OperationalError:
            return False
        finally:
            conn.close()

    return await asyncio.to_thread(probe)


class SseConsumer:
    """Drive the SSE endpoint directly through ASGI so the stream stays open."""

    def __init__(
        self,
        env,
        client,
        session_id: str,
        *,
        after_event_id: int | None = 0,
        last_event_id: str | None = None,
    ):
        self.env = env
        self.client = client
        self.session_id = session_id
        self.after_event_id = after_event_id
        self.last_event_id = last_event_id
        self.chunks: list[bytes] = []
        self.status: int | None = None
        self.headers_sent = asyncio.Event()
        self.finished = asyncio.Event()
        self.error: BaseException | None = None
        self._receive_queue: asyncio.Queue[dict] = asyncio.Queue()
        self._task: asyncio.Task | None = None

    @property
    def lines(self) -> list[str]:
        return b"".join(self.chunks).decode("utf-8", errors="replace").splitlines()

    async def wait_for_text(self, needle: str, timeout: float = 4.0) -> None:
        async def _wait():
            while needle not in "\n".join(self.lines):
                if self.finished.is_set():
                    break
                await asyncio.sleep(0.02)

        await asyncio.wait_for(_wait(), timeout=timeout)
        assert needle in "\n".join(self.lines), "\n".join(self.lines)

    async def start(self) -> None:
        cookie = next((c.value for c in self.client.cookies.jar if c.name == "zhimian_guest"), None)
        assert cookie
        path = f"/api/v1/interviews/{self.session_id}/events"
        query = ""
        if self.last_event_id is not None:
            query = f"afterEventId={self.after_event_id}" if self.after_event_id is not None else ""
        elif self.after_event_id is not None:
            query = f"afterEventId={self.after_event_id}"
        headers = [
            (b"host", b"testserver"),
            (b"cookie", f"zhimian_guest={cookie}".encode()),
            (b"accept", b"text/event-stream"),
        ]
        if self.last_event_id is not None:
            headers.append((b"last-event-id", str(self.last_event_id).encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        self._receive_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        async def receive():
            return await self._receive_queue.get()

        async def send(message):
            if message["type"] == "http.response.start":
                self.status = message["status"]
                self.headers_sent.set()
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    self.chunks.append(message["body"])
                if not message.get("more_body", False):
                    self.finished.set()

        async def run():
            try:
                await self.env.app(scope, receive, send)
            except asyncio.CancelledError:
                pass
            except BaseException as exc:  # pragma: no cover
                self.error = exc
                self.headers_sent.set()
                self.finished.set()

        self._task = asyncio.create_task(run())
        await asyncio.wait_for(self.headers_sent.wait(), timeout=3.0)
        if self.error is not None:
            raise self.error
        assert self.status == 200

    async def stop(self) -> None:
        self._receive_queue.put_nowait({"type": "http.disconnect"})
        if self._task is not None and not self._task.done():
            self._task.cancel()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self.finished.set()

    async def wait_finished(self, timeout: float = 3.0) -> None:
        await asyncio.wait_for(self.finished.wait(), timeout=timeout)
        if self.error is not None:  # pragma: no cover
            raise self.error


async def _create_session(client, env) -> tuple[str, dict]:
    await env.create_guest(client)
    sid = (await env.create_interview(client))["id"]
    snap = await env.snapshot(client, sid)
    return sid, snap


async def _create_answered_and_ended(client, env) -> tuple[str, str]:
    sid, snap = await _create_session(client, env)
    await env.submit_answer(
        client,
        sid,
        text="我会先说明适用条件，再结合场景给出方案、取舍和验证方式。",
        snapshot=snap,
    )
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


@pytest.mark.asyncio
async def test_parallel_reads_complete_while_writer_lock_is_held(env, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, _ = await _create_session(client, env)
        writer = sqlite3.connect(str(_db_path(env)), timeout=0.2)
        try:
            writer.execute("BEGIN IMMEDIATE")
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *[client.get(f"/api/v1/interviews/{sid}") for _ in range(6)],
                    *[client.get(f"/api/v1/interviews/{sid}/messages") for _ in range(6)],
                    client.get(f"/api/v1/interviews/{sid}/generations/gen_missing"),
                ),
                timeout=2.0,
            )
            assert all(response.status_code in (200, 404) for response in responses)
            assert responses[0].status_code == 200
            assert responses[-1].status_code == 404
        finally:
            writer.rollback()
            writer.close()
    assert "database is locked" not in caplog.text.lower()


@pytest.mark.asyncio
async def test_sse_active_with_concurrent_messages_reads(env, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, _ = await _create_session(client, env)
        sse = SseConsumer(env, client, sid)
        await sse.start()
        try:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *[client.get(f"/api/v1/interviews/{sid}/messages") for _ in range(10)],
                    *[client.get(f"/api/v1/interviews/{sid}") for _ in range(4)],
                ),
                timeout=3.0,
            )
            assert all(response.status_code == 200 for response in responses)
            await asyncio.sleep(0.35)  # allow at least one SSE poll cycle
        finally:
            await sse.stop()
    assert "database is locked" not in caplog.text.lower()
    assert "SSE polling failed" not in caplog.text


@pytest.mark.asyncio
async def test_sse_active_with_concurrent_answer_submission(env, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        sse = SseConsumer(env, client, sid)
        await sse.start()
        try:
            accepted = await env.submit_answer(
                client,
                sid,
                text="SSE 活跃期间提交的真实文字回答。",
                snapshot=snap,
            )
            assert accepted["status"] == "generating"
            await env.drain_worker(max_steps=10)
            after = await asyncio.wait_for(client.get(f"/api/v1/interviews/{sid}"), timeout=2.0)
            messages = await asyncio.wait_for(
                client.get(f"/api/v1/interviews/{sid}/messages"), timeout=2.0
            )
            assert after.status_code == 200 and after.json()["answered"] == 1
            assert messages.status_code == 200
            await asyncio.sleep(0.35)
        finally:
            await sse.stop()
    assert "database is locked" not in caplog.text.lower()
    assert "SSE polling failed" not in caplog.text


@pytest.mark.asyncio
async def test_concurrent_answer_and_skip_produce_one_winner_not_lock_error(env, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        answer_payload = {
            "questionId": snap["currentQuestionId"],
            "turn": snap["turn"],
            "expectedVersion": snap["version"],
            "modality": "text",
            "finalText": "并发提交的回答",
        }
        skip_payload = {
            "questionId": snap["currentQuestionId"],
            "turn": snap["turn"],
            "expectedVersion": snap["version"],
        }
        answer_resp, skip_resp = await asyncio.wait_for(
            asyncio.gather(
                client.post(
                    f"/api/v1/interviews/{sid}/answers",
                    json=answer_payload,
                    headers={"Idempotency-Key": f"ans-{uuid.uuid4().hex}"},
                ),
                client.post(
                    f"/api/v1/interviews/{sid}/skip",
                    json=skip_payload,
                    headers={"Idempotency-Key": f"skip-{uuid.uuid4().hex}"},
                ),
            ),
            timeout=3.0,
        )
        statuses = sorted([answer_resp.status_code, skip_resp.status_code])
        assert statuses == [202, 409], (answer_resp.text, skip_resp.text)
        conflict = answer_resp if answer_resp.status_code == 409 else skip_resp
        assert conflict.json()["code"] == "STALE_TURN"
        await env.drain_worker(max_steps=10)
    assert "database is locked" not in caplog.text.lower()


@pytest.mark.asyncio
async def test_sse_end_and_report_generation_with_parallel_reads(env, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, _ = await _create_session(client, env)
        await env.submit_answer(
            client,
            sid,
            text="用于生成报告的回答：说明条件、方案与验证方法。",
            snapshot=await env.snapshot(client, sid),
        )
        await env.drain_worker(max_steps=10)
        sse = SseConsumer(env, client, sid)
        await sse.start()
        try:
            mid = await env.snapshot(client, sid)
            ended = await env.post(
                client,
                f"/api/v1/interviews/{sid}/end",
                json={"expectedVersion": mid["version"], "reason": "user"},
            )
            assert ended.status_code == 200, ended.text
            worker_task = asyncio.create_task(env.drain_worker(max_steps=20))
            reads = await asyncio.wait_for(
                asyncio.gather(
                    *[client.get(f"/api/v1/interviews/{sid}") for _ in range(6)],
                    *[client.get(f"/api/v1/interviews/{sid}/messages") for _ in range(6)],
                    *[client.get(f"/api/v1/interviews/{sid}/report/status") for _ in range(4)],
                ),
                timeout=3.0,
            )
            assert all(response.status_code == 200 for response in reads)
            await asyncio.wait_for(worker_task, timeout=5.0)
            await sse.wait_finished(timeout=3.0)
            assert any("event: session.ended" in line for line in sse.lines)
            status = await client.get(f"/api/v1/interviews/{sid}/report/status")
            assert status.status_code == 200
            assert status.json()["status"] in {"ready", "insufficient_data", "failed", "review_required"}
        finally:
            await sse.stop()
    assert "database is locked" not in caplog.text.lower()
    assert "SSE polling failed" not in caplog.text


@pytest.mark.asyncio
async def test_slow_llm_worker_does_not_hold_write_transaction(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_chat_json(*, system: str, user: str, temperature: float | None = None, timeout: float | None = None):
        del system, temperature, timeout
        payload = json.loads(user)
        entered.set()
        await release.wait()
        return {
            "results": [
                {
                    "claimId": item["claimId"],
                    "verdict": "supported" if item["proposedStatus"] in ("MET", "PARTIAL") else "insufficient",
                }
                for item in payload.get("items", [])
            ]
        }

    async with env.client() as client:
        sid, report_id = await _create_answered_and_ended(client, env)
        env.settings.llm_provider = "openai_compat"
        env.settings.llm_api_key = "test-key"
        monkeypatch.setattr(env.app.state.llm, "chat_json", slow_chat_json)

        worker_task = asyncio.create_task(env.drain_worker(max_steps=20))
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        try:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    client.get(f"/api/v1/interviews/{sid}"),
                    client.get(f"/api/v1/interviews/{sid}/messages"),
                    client.get(f"/api/v1/interviews/{sid}/report/status"),
                ),
                timeout=1.5,
            )
            assert all(response.status_code == 200 for response in responses)
            assert await asyncio.wait_for(_write_lock_is_free(env), timeout=1.0)
        finally:
            release.set()
        await asyncio.wait_for(worker_task, timeout=5.0)
        status = await client.get(f"/api/v1/interviews/{sid}/report/status")
        assert status.status_code == 200
        assert status.json()["status"] in {"ready", "insufficient_data", "failed", "review_required"}
        assert report_id
    assert "database is locked" not in caplog.text.lower()


@pytest.mark.asyncio
async def test_slow_asr_worker_does_not_hold_write_transaction(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        await release.wait()
        return "慢速模拟识别结果"

    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        uploaded = await client.post(
            f"/api/v1/interviews/{sid}/audio",
            data={
                "metadata": json.dumps(
                    {
                        "questionId": snap["currentQuestionId"],
                        "turn": snap["turn"],
                        "expectedVersion": snap["version"],
                        "mimeType": "audio/webm",
                        "durationMs": 1200,
                    }
                )
            },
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
        monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)

        worker_task = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        try:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    client.get(f"/api/v1/interviews/{sid}"),
                    client.get(f"/api/v1/interviews/{sid}/messages"),
                    client.get(f"/api/v1/interviews/{sid}/transcriptions/{task_id}"),
                ),
                timeout=1.5,
            )
            assert all(response.status_code == 200 for response in responses)
            assert responses[2].json()["status"] == "running"
            assert await asyncio.wait_for(_write_lock_is_free(env), timeout=1.0)
        finally:
            release.set()
        assert await asyncio.wait_for(worker_task, timeout=5.0) is True

        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            assert tr is not None and tr.status == "ready" and tr.text == "慢速模拟识别结果"
        assert "database is locked" not in caplog.text.lower()


@pytest.mark.asyncio
async def test_internal_search_slow_embedding_does_not_hold_transaction(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    entered = asyncio.Event()
    release = asyncio.Event()
    rag = env.app.state.rag
    original_embed = rag.embedder.embed_texts

    async def slow_embed(texts):
        entered.set()
        await release.wait()
        return await original_embed(texts)

    monkeypatch.setattr(rag.embedder, "embed_texts", slow_embed)

    async with env.client() as client:
        sid, _ = await _create_session(client, env)
        headers = {"X-Internal-Token": env.settings.internal_token}
        search_task = asyncio.create_task(
            client.post(
                "/internal/v1/knowledge/search",
                json={"sessionId": sid, "jobId": "java-backend", "query": "HashMap 扩容", "topK": 2},
                headers=headers,
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        try:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    client.get(f"/api/v1/interviews/{sid}"),
                    client.get(f"/api/v1/interviews/{sid}/messages"),
                ),
                timeout=1.5,
            )
            assert all(response.status_code == 200 for response in responses)
            assert await asyncio.wait_for(_write_lock_is_free(env), timeout=1.0)
        finally:
            release.set()
        response = await asyncio.wait_for(search_task, timeout=5.0)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["retrieval"] in {"ok", "empty"}
        assert set(body) == {"knowledgeVersion", "retrieval", "items"}
        async with env.db() as db:
            records = list(db.execute(select(RetrievalRecord).where(RetrievalRecord.session_id == sid)).scalars())
            assert records
    assert "database is locked" not in caplog.text.lower()


def test_sqlite_busy_bounded_retry_and_error_handling():
    sleeps: list[float] = []
    calls = 0

    def always_busy():
        nonlocal calls
        calls += 1
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        run_with_busy_retry(always_busy, attempts=3, base_delay=0.01, sleep=sleeps.append)
    assert calls == 3
    assert sleeps == [0.01, 0.02]

    sleeps.clear()
    attempts = 0

    def succeeds_third():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert run_with_busy_retry(succeeds_third, attempts=3, base_delay=0.01, sleep=sleeps.append) == "ok"
    assert attempts == 3
    assert sleeps == [0.01, 0.02]

    non_busy_calls = 0

    def non_busy():
        nonlocal non_busy_calls
        non_busy_calls += 1
        raise ValueError("not a lock")

    with pytest.raises(ValueError, match="not a lock"):
        run_with_busy_retry(non_busy, attempts=3, base_delay=0.01, sleep=lambda _: None)
    assert non_busy_calls == 1
    assert is_sqlite_busy_error(sqlite3.OperationalError("database is locked"))
    assert not is_sqlite_busy_error(ValueError("locked wording only in generic error"))


# ---------------------------------------------------------------------------
# P0-06C-R3 additions: audio upload, worker fencing, SSE capacity/auth
# ---------------------------------------------------------------------------

async def _wait_until(predicate, *, timeout: float = 4.0, interval: float = 0.02):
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


async def _wait_pool_idle(env, *, timeout: float = 5.0) -> None:
    pool = env.app.state.sse_poller
    await _wait_until(
        lambda: pool.snapshot()["active"] == 0 and pool.snapshot()["waiting"] == 0,
        timeout=timeout,
    )
    await _wait_until(lambda: env.app.state.engine.pool.checkedout() == 0, timeout=timeout)


def _audio_metadata(snap: dict, **overrides) -> dict:
    meta = {
        "questionId": snap["currentQuestionId"],
        "turn": snap["turn"],
        "expectedVersion": snap["version"],
        "mimeType": "audio/webm",
        "durationMs": 1200,
    }
    meta.update(overrides)
    return meta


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


def _parse_sse_events(lines: list[str]) -> list[tuple[int, str, dict]]:
    events: list[tuple[int, str, dict]] = []
    event_id = None
    event_type = None
    for line in lines:
        if line.startswith("id: "):
            event_id = int(line[4:])
        elif line.startswith("event: "):
            event_type = line[7:]
        elif line.startswith("data: "):
            assert event_id is not None and event_type is not None
            events.append((event_id, event_type, json.loads(line[6:])))
            event_id = None
            event_type = None
    return events


async def _create_rich_answered_and_ended(client, env) -> tuple[str, str]:
    await env.create_guest(client)
    sid = (await env.create_interview(client))["id"]
    snap = await env.snapshot(client, sid)
    async with env.db() as db:
        q = db.get(Question, snap["currentQuestionId"])
        assert q is not None
        answer = (
            "我会先说明适用条件，再结合场景给出方案、取舍和验证方式。\n"
            f"{q.reference_answer}\n{q.scoring_points}\n"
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


# ------------------------------- audio upload ------------------------------

@pytest.mark.asyncio
async def test_audio_upload_slow_read_does_not_hold_write_lock_or_block_gets(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    original_read = StarletteUploadFile.read

    async def slow_read(self, size=-1):
        entered.set()
        await release.wait()
        return await original_read(self, size)

    monkeypatch.setattr(StarletteUploadFile, "read", slow_read)
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        meta = json.dumps(_audio_metadata(snap))
        upload = asyncio.create_task(
            client.post(
                f"/api/v1/interviews/{sid}/audio",
                data={"metadata": meta},
                files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
                headers={"Idempotency-Key": f"aud-{uuid.uuid4().hex}"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        try:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    client.get(f"/api/v1/interviews/{sid}"),
                    client.get(f"/api/v1/interviews/{sid}/messages"),
                ),
                timeout=2.0,
            )
            assert all(resp.status_code == 200 for resp in responses)
            assert await _write_lock_is_free(env)
        finally:
            release.set()
        uploaded = await asyncio.wait_for(upload, timeout=5.0)
        assert uploaded.status_code == 201, uploaded.text
        body = uploaded.json()
        async with env.db() as db:
            row = db.get(AudioResource, body["id"])
            assert row is not None and row.session_id == sid
            assert Path(row.storage_path).is_file()
            assert Path(row.storage_path).read_bytes() == MIN_WEBM


@pytest.mark.asyncio
async def test_concurrent_same_key_audio_upload_creates_one_row_and_one_file(env):
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        key = f"same-key-{uuid.uuid4().hex}"
        meta = json.dumps(_audio_metadata(snap))

        async def do_upload():
            return await client.post(
                f"/api/v1/interviews/{sid}/audio",
                data={"metadata": meta},
                files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
                headers={"Idempotency-Key": key},
            )

        first, second = await asyncio.wait_for(asyncio.gather(do_upload(), do_upload()), timeout=5.0)
        assert first.status_code == 201 and second.status_code == 201, (first.text, second.text)
        assert first.json() == second.json()
        audio_id = first.json()["id"]
        async with env.db() as db:
            rows = list(
                db.execute(select(AudioResource).where(AudioResource.session_id == sid)).scalars()
            )
            assert len(rows) == 1 and rows[0].id == audio_id
            stored_path = Path(rows[0].storage_path)
            assert stored_path.is_file()
        session_dir = env.settings.audio_dir / sid
        files = [p for p in session_dir.rglob("*") if p.is_file()]
        assert files == [stored_path]


@pytest.mark.asyncio
async def test_audio_upload_commit_failure_cleans_new_file_and_preserves_existing(env, monkeypatch):
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        session_dir = env.settings.audio_dir / sid
        session_dir.mkdir(parents=True, exist_ok=True)
        sentinel = session_dir / "keep-existing.bin"
        sentinel.write_bytes(b"existing-file-must-survive")
        original_commit = OrmSession.commit
        failed = {"done": False}

        def fail_commit(self):
            if not failed["done"]:
                failed["done"] = True
                raise RuntimeError("simulated commit failure")
            return original_commit(self)

        monkeypatch.setattr(OrmSession, "commit", fail_commit)
        response = await client.post(
            f"/api/v1/interviews/{sid}/audio",
            data={"metadata": json.dumps(_audio_metadata(snap))},
            files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
            headers={"Idempotency-Key": f"aud-{uuid.uuid4().hex}"},
        )
        assert response.status_code == 500
        assert sentinel.read_bytes() == b"existing-file-must-survive"
        remaining = sorted(p.name for p in session_dir.iterdir() if p.is_file())
        assert remaining == ["keep-existing.bin"]
        async with env.db() as db:
            assert list(db.execute(select(AudioResource).where(AudioResource.session_id == sid)).scalars()) == []


@pytest.mark.asyncio
async def test_audio_upload_commit_failure_with_cleanup_failure_is_logged(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        session_dir = env.settings.audio_dir / sid
        session_dir.mkdir(parents=True, exist_ok=True)
        sentinel = session_dir / "keep-existing.bin"
        sentinel.write_bytes(b"existing")
        original_commit = OrmSession.commit
        original_unlink = Path.unlink
        failed = {"done": False}

        def fail_commit(self):
            if not failed["done"]:
                failed["done"] = True
                raise RuntimeError("simulated commit failure")
            return original_commit(self)

        def fail_unlink(self, *args, **kwargs):
            if self.parent == session_dir and self.name.startswith("aud_"):
                raise OSError("simulated cleanup failure")
            return original_unlink(self, *args, **kwargs)

        monkeypatch.setattr(OrmSession, "commit", fail_commit)
        monkeypatch.setattr(Path, "unlink", fail_unlink)
        response = await client.post(
            f"/api/v1/interviews/{sid}/audio",
            data={"metadata": json.dumps(_audio_metadata(snap))},
            files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
            headers={"Idempotency-Key": f"aud-{uuid.uuid4().hex}"},
        )
        assert response.status_code == 500
        assert sentinel.read_bytes() == b"existing"
        assert "audio compensation cleanup failed" in caplog.text
        async with env.db() as db:
            assert list(db.execute(select(AudioResource).where(AudioResource.session_id == sid)).scalars()) == []


@pytest.mark.asyncio
async def test_audio_upload_file_write_failure_leaves_no_row_or_partial_file(env, monkeypatch):
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        session_dir = env.settings.audio_dir / sid
        session_dir.mkdir(parents=True, exist_ok=True)
        sentinel = session_dir / "keep-existing.bin"
        sentinel.write_bytes(b"existing")

        def failing_replace(src, dst):
            raise OSError("simulated disk full")

        monkeypatch.setattr("app.services.audio_service.os.replace", failing_replace)
        response = await client.post(
            f"/api/v1/interviews/{sid}/audio",
            data={"metadata": json.dumps(_audio_metadata(snap))},
            files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
            headers={"Idempotency-Key": f"aud-{uuid.uuid4().hex}"},
        )
        assert response.status_code == 500
        assert sentinel.read_bytes() == b"existing"
        assert sorted(p.name for p in session_dir.iterdir() if p.is_file()) == ["keep-existing.bin"]
        async with env.db() as db:
            assert list(db.execute(select(AudioResource).where(AudioResource.session_id == sid)).scalars()) == []


# ------------------------------- SSE auth/capacity -------------------------

@pytest.mark.asyncio
async def test_sse_auth_priority_and_cursor_errors(env):
    async with env.client() as client:
        for params in ({"afterEventId": 0}, {"afterEventId": "abc"}):
            unauth = await client.get("/api/v1/interviews/sess_missing/events", params=params)
            assert unauth.status_code == 401
            assert unauth.json()["code"] == "GUEST_UNAUTHORIZED"

        sid, _snap = await _create_session(client, env)
        invalid = await client.get(
            f"/api/v1/interviews/{sid}/events", params={"afterEventId": "abc"}
        )
        assert invalid.status_code == 400
        assert invalid.json()["code"] == "INVALID_CURSOR"

        async with env.client() as other_client:
            await env.create_guest(other_client)
            forbidden = await other_client.get(f"/api/v1/interviews/{sid}/events")
            assert forbidden.status_code == 404
            assert forbidden.json()["code"] == "SESSION_NOT_FOUND"

        sse = SseConsumer(env, client, sid)
        await sse.start()
        try:
            await sse.wait_for_text("event: session.updated")
        finally:
            await sse.stop()
        await _wait_pool_idle(env)


@pytest.mark.asyncio
async def test_sse_reconnect_with_last_event_id_receives_only_new_events(env):
    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        first = SseConsumer(env, client, sid, after_event_id=0)
        await first.start()
        try:
            await first.wait_for_text("event: session.updated")
            first_events = _parse_sse_events(first.lines)
            assert first_events
            last_seen = first_events[-1][0]
        finally:
            await first.stop()
        await _wait_pool_idle(env)

        await env.submit_answer(
            client,
            sid,
            text="重新连接后应该只收到新事件，不能重复旧事件。",
            snapshot=snap,
        )
        await env.drain_worker(max_steps=10)

        second = SseConsumer(env, client, sid, after_event_id=0, last_event_id=str(last_seen))
        await second.start()
        try:
            await second.wait_for_text("event: reply.completed")
            events = _parse_sse_events(second.lines)
            ids = [item[0] for item in events]
            assert ids == sorted(ids) and len(ids) == len(set(ids))
            assert all(item_id > last_seen for item_id in ids)
            types = [item[1] for item in events]
            assert "answer.accepted" in types and "reply.completed" in types
        finally:
            await second.stop()
        await _wait_pool_idle(env)


@pytest.mark.asyncio
async def test_sse_disconnect_releases_poll_resources_and_stops_new_polls(env, caplog):
    caplog.set_level(logging.WARNING)
    async with env.client() as client:
        sid, _ = await _create_session(client, env)
        pool = env.app.state.sse_poller
        pool.reset_stats()
        sse = SseConsumer(env, client, sid)
        await sse.start()
        await _wait_until(lambda: pool.snapshot()["completed"] >= 2, timeout=3.0)
        started_stop = time.perf_counter()
        await sse.stop()
        await _wait_pool_idle(env, timeout=4.0)
        release_ms = (time.perf_counter() - started_stop) * 1000.0
        snapshot = pool.snapshot()
        assert snapshot["active"] == 0 and snapshot["waiting"] == 0
        assert env.app.state.engine.pool.checkedout() == 0
        completed_after_idle = snapshot["completed"]
        await asyncio.sleep(0.6)
        assert pool.snapshot()["completed"] == completed_after_idle
        print(
            "SSE_DISCONNECT_RELEASE_MS="
            f"{release_ms:.1f} completed={completed_after_idle} active={snapshot['active']} waiting={snapshot['waiting']}"
        )
        assert release_ms < 3000.0
    assert "database is locked" not in caplog.text.lower()
    assert "SSE polling failed" not in caplog.text


@pytest.mark.asyncio
async def test_sse_polling_pool_capacity_limit_threads_and_cancel_release():
    pool = SsePollingPool(max_workers=1, queue_max=1, thread_name_prefix="test-sse-r3")
    gate = threading.Event()
    names: list[str] = []

    def slow():
        names.append(threading.current_thread().name)
        gate.wait(2.0)
        return "ok"

    first = asyncio.create_task(pool.run(slow))
    await _wait_until(lambda: pool.snapshot()["active"] == 1)
    second = asyncio.create_task(pool.run(slow))
    await _wait_until(lambda: pool.snapshot()["waiting"] == 1)
    with pytest.raises(SsePollingOverloaded):
        await pool.run(slow)
    snapshot = pool.snapshot()
    assert snapshot["rejected"] == 1
    assert snapshot["max_active_observed"] == 1
    assert snapshot["max_waiting_observed"] == 1
    gate.set()
    assert await asyncio.gather(first, second) == ["ok", "ok"]
    await _wait_until(lambda: pool.snapshot()["active"] == 0)
    assert all(name.startswith("test-sse-r3") for name in names)

    # queue_max=0 still allows one active worker and rejects while busy.
    zero_pool = SsePollingPool(max_workers=1, queue_max=0, thread_name_prefix="test-sse-zero")
    zero_gate = threading.Event()
    zero_task = asyncio.create_task(zero_pool.run(lambda: zero_gate.wait(2.0)))
    await _wait_until(lambda: zero_pool.snapshot()["active"] == 1)
    with pytest.raises(SsePollingOverloaded):
        await zero_pool.run(lambda: "never")
    zero_gate.set()
    await zero_task

    # Cancelling a waiting coroutine must not cancel an in-flight DB thread;
    # the active slot is released only after that thread finishes.
    cancel_pool = SsePollingPool(max_workers=1, queue_max=1, thread_name_prefix="test-sse-cancel")
    cancel_gate = threading.Event()
    cancel_started = threading.Event()

    def slow_cancel():
        cancel_started.set()
        cancel_gate.wait(2.0)
        return "finished"

    running = asyncio.create_task(cancel_pool.run(slow_cancel))
    await _wait_until(lambda: cancel_started.is_set())
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert cancel_pool.snapshot()["active"] == 1
    cancel_gate.set()
    await _wait_until(lambda: cancel_pool.snapshot()["active"] == 0)
    assert cancel_pool.snapshot()["completed"] == 1

    pool.shutdown()
    zero_pool.shutdown()
    cancel_pool.shutdown()
    with pytest.raises(SsePollingClosed):
        await pool.run(lambda: "after-close")


@pytest.mark.asyncio
async def test_sse_route_capacity_backoff_with_small_pool(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(env.settings, "sse_poll_backoff_base_seconds", 0.03)
    monkeypatch.setattr(env.settings, "sse_poll_backoff_max_seconds", 0.1)
    original_pool = env.app.state.sse_poller
    small_pool = SsePollingPool(max_workers=1, queue_max=0, thread_name_prefix="test-sse-small")
    env.app.state.sse_poller = small_pool
    try:
        async with env.client() as client:
            sid, _ = await _create_session(client, env)
            c1 = SseConsumer(env, client, sid)
            c2 = SseConsumer(env, client, sid)
            await asyncio.wait_for(asyncio.gather(c1.start(), c2.start()), timeout=5.0)
            try:
                await asyncio.sleep(0.35)
                assert small_pool.snapshot()["rejected"] >= 1
                assert small_pool.snapshot()["max_active_observed"] <= 1
            finally:
                await asyncio.gather(c1.stop(), c2.stop())
            await _wait_until(
                lambda: small_pool.snapshot()["active"] == 0 and small_pool.snapshot()["waiting"] == 0,
                timeout=4.0,
            )
        assert "SSE polling failed" not in caplog.text
    finally:
        env.app.state.sse_poller = original_pool
        small_pool.shutdown()


@pytest.mark.asyncio
async def test_sse_capacity_benchmark_10_50_100(env, caplog):
    caplog.set_level(logging.WARNING)
    metrics: list[dict] = []
    async with env.client() as client:
        sid, _ = await _create_session(client, env)
        pool = env.app.state.sse_poller
        engine = env.app.state.engine
        for n in (10, 50, 100):
            await _wait_pool_idle(env)
            pool.reset_stats()
            max_checked_out = {"value": 0}
            stop_sampler = asyncio.Event()

            async def sampler():
                while not stop_sampler.is_set():
                    max_checked_out["value"] = max(
                        max_checked_out["value"], engine.pool.checkedout()
                    )
                    await asyncio.sleep(0.005)

            sampler_task = asyncio.create_task(sampler())
            consumers = [SseConsumer(env, client, sid) for _ in range(n)]
            connect_started = time.perf_counter()
            await asyncio.wait_for(
                asyncio.gather(*(consumer.start() for consumer in consumers)),
                timeout=20.0,
            )
            connect_ms = (time.perf_counter() - connect_started) * 1000.0
            await asyncio.sleep(0.6)
            stop_started = time.perf_counter()
            await asyncio.gather(*(consumer.stop() for consumer in consumers))
            await _wait_pool_idle(env, timeout=10.0)
            release_ms = (time.perf_counter() - stop_started) * 1000.0
            stop_sampler.set()
            await sampler_task
            snapshot = pool.snapshot()
            record = {
                "connections": n,
                "connect_ms": round(connect_ms, 2),
                "release_ms": round(release_ms, 2),
                "max_active": snapshot["max_active_observed"],
                "max_workers": snapshot["max_workers"],
                "max_waiting": snapshot["max_waiting_observed"],
                "queue_max": snapshot["queue_max"],
                "avg_wait_ms": snapshot["avg_wait_ms"],
                "p95_wait_ms": snapshot["p95_wait_ms"],
                "avg_duration_ms": snapshot["avg_duration_ms"],
                "p95_duration_ms": snapshot["p95_duration_ms"],
                "completed": snapshot["completed"],
                "rejected": snapshot["rejected"],
                "max_db_connections": max_checked_out["value"],
                "lock_errors": "database is locked" in caplog.text.lower(),
                "poll_failed_logs": "SSE polling failed" in caplog.text,
            }
            metrics.append(record)
            print("SSE_CAPACITY_METRIC=" + json.dumps(record, ensure_ascii=False, sort_keys=True))
            assert snapshot["active"] == 0 and snapshot["waiting"] == 0
            assert snapshot["max_active_observed"] <= pool.max_workers
            assert snapshot["max_waiting_observed"] <= pool.queue_max
            assert engine.pool.checkedout() == 0
    assert len(metrics) == 3
    assert "database is locked" not in caplog.text.lower()
    assert "SSE polling failed" not in caplog.text


# ------------------------------- Worker fencing/recovery ----------------

@pytest.mark.asyncio
async def test_audio_commit_busy_retry_same_key_race_deletes_loser_file(env, monkeypatch):
    """Exact COMMIT-BUSY race: A rolls back, B commits, A retry gets B's receipt.

    Uses a real temporary SQLite database and real filesystem. The first
    Session.commit raises a SQLAlchemy OperationalError wrapping SQLite BUSY;
    A's transaction is really rolled back by the route, then B commits for real,
    and A's retry replays B's idempotent response.
    """
    import app.api.public_interactions as pi

    retry_window_entered = threading.Event()
    b_finished = threading.Event()
    original_sleep = time.sleep

    def synchronized_sleep(delay: float) -> None:
        # A is inside run_with_busy_retry after its rollback; let B commit
        # before A's next attempt. This only stretches the backoff wait.
        retry_window_entered.set()
        if not b_finished.wait(timeout=10.0):
            raise RuntimeError("timed out waiting for request B during BUSY retry")
        original_sleep(delay)

    original_run_with_busy_retry = pi.run_with_busy_retry

    def routed_retry(operation, **kwargs):
        kwargs.setdefault("sleep", synchronized_sleep)
        return original_run_with_busy_retry(operation, **kwargs)

    captured_files: list[tuple[str, Path]] = []
    original_write_file = pi.write_new_audio_file

    def tracking_write_file(settings, session_id, file_bytes):
        audio_id, path = original_write_file(settings, session_id, file_bytes)
        captured_files.append((audio_id, path))
        return audio_id, path

    original_commit = OrmSession.commit
    fail_state = {"armed": True, "failed": False}

    def commit_with_first_busy(self):
        if fail_state["armed"]:
            fail_state["armed"] = False
            fail_state["failed"] = True
            sqlite_exc = sqlite3.OperationalError("database is locked")
            sqlite_exc.sqlite_errorcode = 5
            raise OperationalError("INSERT INTO audio_resources ...", {}, sqlite_exc)
        return original_commit(self)

    async with env.client() as client:
        sid, snap = await _create_session(client, env)
        # Arm fault injection only after guest/session setup commits finish.
        monkeypatch.setattr(pi, "run_with_busy_retry", routed_retry)
        monkeypatch.setattr(pi, "write_new_audio_file", tracking_write_file)
        monkeypatch.setattr(OrmSession, "commit", commit_with_first_busy)
        key = f"race-key-{uuid.uuid4().hex}"
        meta = json.dumps(_audio_metadata(snap))

        async def upload():
            return await client.post(
                f"/api/v1/interviews/{sid}/audio",
                data={"metadata": meta},
                files={"file": ("answer.webm", MIN_WEBM, "audio/webm")},
                headers={"Idempotency-Key": key},
            )

        task_a = asyncio.create_task(upload())
        try:
            await asyncio.wait_for(
                asyncio.to_thread(retry_window_entered.wait, 5.0),
                timeout=6.0,
            )
            assert len(captured_files) == 1
            audio_id_a, path_a = captured_files[0]

            # Confirm A's real SQLite transaction was fully rolled back before
            # B is allowed to commit.
            conn = sqlite3.connect(str(env.settings.data_dir / "zhimian-test.sqlite3"), timeout=0.2)
            try:
                count_a = conn.execute(
                    "SELECT COUNT(*) FROM audio_resources WHERE id = ?", (audio_id_a,)
                ).fetchone()[0]
                assert count_a == 0
            finally:
                conn.close()

            response_b = await asyncio.wait_for(upload(), timeout=5.0)
            assert response_b.status_code == 201, response_b.text
        finally:
            b_finished.set()

        response_a = await asyncio.wait_for(task_a, timeout=10.0)
        assert fail_state["failed"] is True
        assert response_a.status_code == 201, response_a.text
        assert response_a.json() == response_b.json()
        assert len(captured_files) == 2
        audio_id_a, path_a = captured_files[0]
        audio_id_b, path_b = captured_files[1]
        assert audio_id_a != audio_id_b
        assert response_a.json()["id"] == audio_id_b

        async with env.db() as db:
            rows = list(
                db.execute(select(AudioResource).where(AudioResource.session_id == sid)).scalars()
            )
            assert len(rows) == 1
            assert rows[0].id == audio_id_b
            assert Path(rows[0].storage_path) == path_b
            assert path_b.is_file()
            assert path_b.read_bytes() == MIN_WEBM
            assert not path_a.exists()
        session_dir = env.settings.audio_dir / sid
        files = sorted(p.name for p in session_dir.rglob("*") if p.is_file())
        assert files == [path_b.name]


@pytest.mark.asyncio
async def test_worker_cancel_releases_lease_and_retry_recovers(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        await release.wait()
        return "cancelled result"

    async def fast_transcribe(settings, audio, language):
        del settings, audio, language
        return "recovered result"

    async with env.client() as client:
        sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
        worker_task = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        worker_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker_task
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "pending" and bg.lease_until is None
            assert bg.attempts == 1
            assert tr is not None and tr.status == "running"

        monkeypatch.setattr("app.worker.transcribe_with_provider", fast_transcribe)
        assert await asyncio.wait_for(env.app.state.worker.run_once(), timeout=5.0) is True
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            assert tr is not None and tr.status == "ready" and tr.text == "recovered result"
            assert tr.revision == 1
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
async def test_worker_lease_expiry_discards_late_transcription_failure_and_keeps_winner(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def provider(settings, audio, language):
        del settings, audio, language
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set()
            await release.wait()
            raise RuntimeError("late worker failure")
        return "B winner transcript"

    monkeypatch.setattr("app.worker.transcribe_with_provider", provider)
    async with env.client() as client:
        sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        worker_a_task = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        async with env.db() as db:
            bg = db.execute(
                select(BackgroundTask).where(
                    BackgroundTask.kind == "transcription",
                    BackgroundTask.ref_id == task_id,
                )
            ).scalar_one()
            bg.lease_until = time.time() - 5.0
            db.commit()

        worker_b = _second_worker(env)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=5.0) is True
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready" and tr.text == "B winner transcript"
            assert tr.revision == 1 and tr.retryable is False
            assert bg is not None and bg.status == "completed" and bg.attempts == 2

        release.set()
        assert await asyncio.wait_for(worker_a_task, timeout=5.0) is True
        async with env.db() as db:
            tr = db.get(TranscriptionTask, task_id)
            bg = db.get(BackgroundTask, bg_id)
            assert tr is not None and tr.status == "ready" and tr.text == "B winner transcript"
            assert tr.revision == 1 and tr.error_code is None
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
            assert events[0].payload["revision"] == 1
        # A finished task cannot be executed again.
        assert await env.app.state.worker.run_once() is False


@pytest.mark.asyncio
async def test_two_workers_competing_for_same_task_only_one_executes(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_transcribe(settings, audio, language):
        del settings, audio, language
        entered.set()
        await release.wait()
        return "single winner"

    monkeypatch.setattr("app.worker.transcribe_with_provider", slow_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        worker_b = _second_worker(env)
        task_a = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=2.0) is False
        release.set()
        assert await asyncio.wait_for(task_a, timeout=5.0) is True
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "completed" and bg.attempts == 1
            assert tr is not None and tr.status == "ready" and tr.text == "single winner"
            assert len(list(db.execute(select(SessionEvent).where(SessionEvent.event_type == "asr.updated")).scalars())) == 1


@pytest.mark.asyncio
async def test_worker_lease_expiry_discards_late_generation_result(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def fake(settings, llm, options, *, trigger_type, answer_text, generation_id, main_index=None, **kwargs):
        del settings, llm, trigger_type, answer_text, main_index, kwargs
        calls.append(generation_id)
        if len(calls) == 1:
            entered.set()
            await release.wait()
            text = "A LATE MUST BE DISCARDED"
        else:
            text = "B WINNER REPLY"
        if options.get("canFollow"):
            return {
                "decision": "follow_up",
                "questionId": options["followUpId"],
                "parentQuestionId": options["currentQuestion"]["id"],
                "mainIndex": int(options["mainIndex"]),
                "text": text,
                "triggerKeywords": [],
            }
        if options.get("canNext"):
            return {
                "decision": "next_question",
                "questionId": options["nextQuestion"]["id"],
                "parentQuestionId": None,
                "mainIndex": int(options["nextQuestion"]["mainIndex"]),
                "text": text,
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

    monkeypatch.setattr("app.services.decision_service.finalize_decision", fake)
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        accepted = await env.submit_answer(
            client,
            sid,
            text="这是一段足够长的回答，用来验证旧 Worker 的迟到生成结果必须被丢弃。",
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
            task_id = bg.id

        task_a = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        async with env.db() as db:
            bg = db.get(BackgroundTask, task_id)
            bg.lease_until = time.time() - 5.0
            db.commit()
        worker_b = _second_worker(env)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=5.0) is True
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            bg = db.get(BackgroundTask, task_id)
            assert gen is not None and gen.status == "completed"
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            interviewer = list(
                db.execute(
                    select(Message).where(
                        Message.session_id == sid, Message.role == "interviewer"
                    ).order_by(Message.seq)
                ).scalars()
            )
            assert any(m.text == "B WINNER REPLY" for m in interviewer)
            assert all(m.text != "A LATE MUST BE DISCARDED" for m in interviewer)

        release.set()
        assert await asyncio.wait_for(task_a, timeout=5.0) is True
        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            assert gen is not None and gen.status == "completed"
            interviewer = list(
                db.execute(
                    select(Message).where(
                        Message.session_id == sid, Message.role == "interviewer"
                    ).order_by(Message.seq)
                ).scalars()
            )
            assert len(interviewer) == 2
            assert any(m.text == "B WINNER REPLY" for m in interviewer)
            assert all(m.text != "A LATE MUST BE DISCARDED" for m in interviewer)
            events = list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "reply.completed",
                    )
                ).scalars()
            )
            assert len(events) == 1
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_worker_lease_expiry_discards_late_report_result(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def fake_chat_json(*, system, user, temperature=None, timeout=None):
        del system, temperature, timeout
        calls["n"] += 1
        data = json.loads(user)
        if calls["n"] == 1:
            entered.set()
            await release.wait()
        return {
            "results": [
                {
                    "claimId": item["claimId"],
                    "verdict": "supported" if item["proposedStatus"] in ("MET", "PARTIAL") else "insufficient",
                }
                for item in data.get("items", [])
            ]
        }

    monkeypatch.setattr(env.app.state.llm, "chat_json", fake_chat_json)
    async with env.client() as client:
        sid, report_id = await _create_rich_answered_and_ended(client, env)
        # Enable the LLM verification path only for report tasks, after the
        # local answer-generation task has already finished.
        monkeypatch.setattr(env.settings, "llm_provider", "openai_compat")
        monkeypatch.setattr(env.settings, "llm_api_key", "test-key")
        async with env.db() as db:
            bg = db.execute(
                select(BackgroundTask).where(
                    BackgroundTask.kind == "report",
                    BackgroundTask.ref_id == report_id,
                )
            ).scalar_one()
            task_id = bg.id

        task_a = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        async with env.db() as db:
            bg = db.get(BackgroundTask, task_id)
            bg.lease_until = time.time() - 5.0
            db.commit()
        worker_b = _second_worker(env)
        assert await asyncio.wait_for(worker_b.run_once(), timeout=8.0) is True
        async with env.db() as db:
            report = db.get(Report, report_id)
            bg = db.get(BackgroundTask, task_id)
            rvs = list(
                db.execute(
                    select(ReportVersion).where(ReportVersion.report_id == report_id)
                ).scalars()
            )
            claims = list(db.execute(select(Claim).where(Claim.report_id == report_id)).scalars())
            verifications = list(
                db.execute(
                    select(VerificationRecord).where(VerificationRecord.report_id == report_id)
                ).scalars()
            )
            assert report is not None
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            assert report.status in {"ready", "insufficient_data"}
            winner_rv_ids = sorted(rv.id for rv in rvs)
            winner_claim_count = len(claims)
            winner_verification_count = len(verifications)
            assert winner_claim_count >= 1
            assert winner_verification_count == winner_claim_count

        release.set()
        assert await asyncio.wait_for(task_a, timeout=6.0) is True
        async with env.db() as db:
            report = db.get(Report, report_id)
            bg = db.get(BackgroundTask, task_id)
            rvs = list(
                db.execute(
                    select(ReportVersion).where(ReportVersion.report_id == report_id)
                ).scalars()
            )
            claims = list(db.execute(select(Claim).where(Claim.report_id == report_id)).scalars())
            verifications = list(
                db.execute(
                    select(VerificationRecord).where(VerificationRecord.report_id == report_id)
                ).scalars()
            )
            assert report is not None and report.status in {"ready", "insufficient_data"}
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            assert sorted(rv.id for rv in rvs) == winner_rv_ids
            assert len(claims) == winner_claim_count
            assert len(verifications) == winner_verification_count
            if report.status == "ready":
                assert len(rvs) == 1
            session = db.get(InterviewSession, sid)
            assert session is not None and session.report_status == report.status
        assert calls["n"] == 2


@pytest.mark.asyncio
async def test_worker_event_and_task_status_are_atomic_on_apply_failure(env, monkeypatch):
    async def fast_transcribe(settings, audio, language):
        del settings, audio, language
        return "atomic transcript"

    monkeypatch.setattr("app.worker.transcribe_with_provider", fast_transcribe)
    import app.worker as worker_module

    original_append_event = worker_module.append_event
    failed = {"done": False}

    def failing_append_event(db, session, event_type, payload):
        if event_type == "asr.updated" and not failed["done"]:
            failed["done"] = True
            raise RuntimeError("simulated event append failure")
        return original_append_event(db, session, event_type, payload)

    monkeypatch.setattr("app.worker.append_event", failing_append_event)
    async with env.client() as client:
        sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        assert await asyncio.wait_for(env.app.state.worker.run_once(), timeout=5.0) is True
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "pending" and bg.lease_until is None
            assert tr is not None and tr.status == "running"
            assert tr.text is None and tr.revision == 0
            assert list(
                db.execute(
                    select(SessionEvent).where(
                        SessionEvent.session_id == sid,
                        SessionEvent.event_type == "asr.updated",
                    )
                ).scalars()
            ) == []
            bg.next_run_at = time.time() - 1
            db.commit()

        assert await asyncio.wait_for(env.app.state.worker.run_once(), timeout=5.0) is True
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            assert tr is not None and tr.status == "ready" and tr.text == "atomic transcript"
            assert tr.revision == 1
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
            assert events[0].payload["revision"] == 1


@pytest.mark.asyncio
async def test_worker_expired_running_task_is_reclaimed_after_simulated_interruption(env, monkeypatch):
    async def fast_transcribe(settings, audio, language):
        del settings, audio, language
        return "recovered after interruption"

    monkeypatch.setattr("app.worker.transcribe_with_provider", fast_transcribe)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and tr is not None
            # Simulate a process dying after claim+prepare: task/tr running,
            # lease expired, no process cleanup ran.
            bg.status = "running"
            bg.attempts = 1
            bg.lease_until = time.time() - 5.0
            bg.next_run_at = time.time() - 5.0
            tr.status = "running"
            tr.attempts = 1
            db.commit()
        assert await asyncio.wait_for(env.app.state.worker.run_once(), timeout=5.0) is True
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "completed" and bg.attempts == 2
            assert tr is not None and tr.status == "ready"
            assert tr.text == "recovered after interruption"
            assert tr.revision == 1


@pytest.mark.asyncio
async def test_worker_non_retryable_failure_is_not_replayed(env, monkeypatch):
    calls = {"n": 0}

    async def permanent_failure(settings, audio, language):
        del settings, audio, language
        calls["n"] += 1
        raise AppError(422, "NO_SPEECH", "未识别到语音，请重录或使用文字", retryable=False)

    monkeypatch.setattr("app.worker.transcribe_with_provider", permanent_failure)
    async with env.client() as client:
        _sid, _snap, task_id, bg_id = await _start_transcription(client, env)
        assert await asyncio.wait_for(env.app.state.worker.run_once(), timeout=5.0) is True
        assert await env.app.state.worker.run_once() is False
        assert calls["n"] == 1
        async with env.db() as db:
            bg = db.get(BackgroundTask, bg_id)
            tr = db.get(TranscriptionTask, task_id)
            assert bg is not None and bg.status == "failed"
            assert tr is not None and tr.status == "failed" and tr.retryable is False
            assert tr.error_code == "NO_SPEECH"


@pytest.mark.asyncio
async def test_worker_report_exception_marks_report_and_task_failed_under_lease(env, monkeypatch):
    async def failing_generate(provider, settings, rag, snapshot, report):
        del provider, settings, rag, snapshot, report
        raise RuntimeError("simulated report pipeline failure")

    async with env.client() as client:
        sid, report_id = await _create_rich_answered_and_ended(client, env)
        monkeypatch.setattr("app.worker.generate_claims", failing_generate)
        assert await asyncio.wait_for(env.app.state.worker.run_once(), timeout=5.0) is True
        async with env.db() as db:
            report = db.get(Report, report_id)
            session = db.get(InterviewSession, sid)
            task = db.execute(
                select(BackgroundTask).where(
                    BackgroundTask.kind == "report",
                    BackgroundTask.ref_id == report_id,
                )
            ).scalar_one()
            assert report is not None and report.status == "failed"
            assert report.error_code == "REPORT_INTERNAL_ERROR"
            assert session is not None and session.report_status == "failed"
            assert task.status == "pending" and task.attempts == 1
            assert "REPORT_INTERNAL_ERROR" in (task.last_error or "")
            assert list(db.execute(select(Claim).where(Claim.report_id == report_id)).scalars()) == []
            assert list(
                db.execute(select(VerificationRecord).where(VerificationRecord.report_id == report_id)).scalars()
            ) == []
            assert list(db.execute(select(ReportVersion).where(ReportVersion.report_id == report_id)).scalars()) == []
