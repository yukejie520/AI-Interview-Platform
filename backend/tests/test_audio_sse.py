from __future__ import annotations

import json
import time
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.errors import AppError
from app.ids import now_ms
from app.models import (
    Answer,
    AudioResource,
    BackgroundTask,
    Message,
    TranscriptionConfirmation,
    TranscriptionTask,
)

MIN_WEBM = b"\x1a\x45\xdf\xa3"


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code, body
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["requestId"], str) and body["requestId"]
    assert body["requestId"] == response.headers["x-request-id"]
    assert isinstance(body["retryable"], bool)
    return body


def parse_sse(lines: list[str]) -> list[tuple[int, str, dict[str, Any]]]:
    events: list[tuple[int, str, dict[str, Any]]] = []
    event_id: int | None = None
    event_type: str | None = None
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


async def read_stream(client: httpx.AsyncClient, url: str, *, headers: dict[str, str] | None = None, params: dict[str, Any] | None = None) -> tuple[httpx.Response, list[tuple[int, str, dict[str, Any]]], str]:
    import asyncio

    async with client.stream("GET", url, headers=headers, params=params) as response:
        assert response.status_code == 200, await response.aread()
        chunks: list[str] = []

        async def _collect() -> None:
            async for line in response.aiter_lines():
                chunks.append(line)

        await asyncio.wait_for(_collect(), timeout=5.0)
        return response, parse_sse(chunks), "\n".join(chunks)


async def upload_audio(
    client: httpx.AsyncClient,
    session_id: str,
    snapshot: dict[str, Any],
    *,
    content: bytes = MIN_WEBM,
    content_type: str = "audio/webm",
    filename: str = "answer.webm",
    metadata: Any = None,
    metadata_raw: str | None = None,
    key: str | None = None,
) -> httpx.Response:
    if metadata is None:
        metadata = {
            "questionId": snapshot["currentQuestionId"],
            "turn": snapshot["turn"],
            "expectedVersion": snapshot["version"],
            "mimeType": "audio/webm",
            "durationMs": 1200,
        }
    raw = metadata_raw if metadata_raw is not None else json.dumps(metadata, ensure_ascii=False)
    return await client.post(
        f"/api/v1/interviews/{session_id}/audio",
        data={"metadata": raw},
        files={"file": (filename, content, content_type)},
        headers={"Idempotency-Key": key or f"aud-{uuid.uuid4().hex}"},
    )


async def create_ready_transcription(
    env,
    client: httpx.AsyncClient,
    session_id: str,
    snapshot: dict[str, Any],
    monkeypatch,
    text: str = "原始识别文本",
) -> tuple[str, str, str]:
    uploaded = await upload_audio(client, session_id, snapshot)
    assert uploaded.status_code == 201, uploaded.text
    audio_id = uploaded.json()["id"]
    started = await env.post(
        client,
        f"/api/v1/interviews/{session_id}/transcriptions",
        json={
            "audioId": audio_id,
            "questionId": snapshot["currentQuestionId"],
            "language": "zh-CN",
        },
    )
    assert started.status_code == 202, started.text
    task_id = started.json()["taskId"]

    async def fake_transcribe(settings, audio, language):
        return text

    monkeypatch.setattr("app.worker.transcribe_with_provider", fake_transcribe)
    await env.drain_worker()
    return audio_id, task_id, text


@pytest.mark.asyncio
async def test_voice_upload_transcription_confirmation_and_answer_chain(env, monkeypatch):
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)

        audio_id, task_id, original = await create_ready_transcription(
            env, client, sid, snap, monkeypatch, text="我原本说的转写文本"
        )

        task_resp = await client.get(f"/api/v1/interviews/{sid}/transcriptions/{task_id}")
        assert task_resp.status_code == 200
        assert task_resp.json() == {
            "taskId": task_id,
            "audioId": audio_id,
            "status": "ready",
            "text": original,
            "revision": 1,
        }

        edited = "我编辑后确认的最终回答"
        confirmed = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "revision": 1,
                "finalText": edited,
            },
        )
        assert confirmed.status_code == 201, confirmed.text
        conf_body = confirmed.json()
        assert set(conf_body) == {"confirmationId", "audioId", "taskId", "revision", "finalText"}
        assert conf_body["finalText"] == edited

        wrong_text = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "voice",
                "finalText": "与确认不一致的文本",
                "confirmationId": conf_body["confirmationId"],
            },
        )
        assert_error(wrong_text, 409, "CONFIRMATION_MISMATCH")

        accepted = await env.submit_answer(
            client,
            sid,
            text=edited,
            modality="voice",
            confirmation_id=conf_body["confirmationId"],
            snapshot=snap,
        )
        assert accepted["status"] == "generating"

        async with env.db() as db:
            answer = db.execute(select(Answer).where(Answer.session_id == sid)).scalar_one()
            message = db.get(Message, answer.message_id)
            conf = db.get(TranscriptionConfirmation, conf_body["confirmationId"])
            task = db.get(TranscriptionTask, task_id)
            assert answer.modality == "voice"
            assert answer.original_text == original
            assert answer.final_text == edited
            assert answer.answer_revision == 1
            assert answer.confirmation_id == conf_body["confirmationId"]
            assert message is not None
            assert message.original_text == original
            assert message.final_text == edited
            assert message.confirmation_id == conf_body["confirmationId"]
            assert conf is not None
            assert conf.consumed_message_id == message.id
            assert task is not None and task.revision == 1


@pytest.mark.asyncio
async def test_confirmation_versioning_revocation_and_expiry(env, monkeypatch):
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        _, task_id, _ = await create_ready_transcription(env, client, sid, snap, monkeypatch)

        base = {
            "questionId": snap["currentQuestionId"],
            "turn": snap["turn"],
            "expectedVersion": snap["version"],
            "revision": 1,
        }
        first = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={**base, "finalText": "第一版确认"},
        )
        assert first.status_code == 201, first.text
        first_id = first.json()["confirmationId"]

        second = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={**base, "finalText": "第二版确认"},
        )
        assert second.status_code == 201, second.text
        second_id = second.json()["confirmationId"]

        async with env.db() as db:
            rows = list(
                db.execute(
                    select(TranscriptionConfirmation)
                    .where(TranscriptionConfirmation.task_id == task_id)
                    .order_by(TranscriptionConfirmation.confirmation_version)
                ).scalars()
            )
            assert [r.confirmation_version for r in rows] == [1, 2]
            assert rows[0].revoked_at is not None
            assert rows[1].revoked_at is None

        revoked_answer = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "voice",
                "finalText": "第一版确认",
                "confirmationId": first_id,
            },
        )
        assert_error(revoked_answer, 409, "CONFIRMATION_MISMATCH")

        missing = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "voice",
                "finalText": "第二版确认",
            },
        )
        assert_error(missing, 422, "CONFIRMATION_REQUIRED")

        unknown = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "voice",
                "finalText": "第二版确认",
                "confirmationId": "cf_missing",
            },
        )
        assert_error(unknown, 404, "CONFIRMATION_NOT_FOUND")

        async with env.db() as db:
            conf = db.get(TranscriptionConfirmation, second_id)
            assert conf is not None
            conf.expires_at = now_ms() - 1
            db.commit()

        expired = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "voice",
                "finalText": "第二版确认",
                "confirmationId": second_id,
            },
        )
        assert_error(expired, 410, "CONFIRMATION_EXPIRED")

        third = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={**base, "finalText": "第三版确认"},
        )
        assert third.status_code == 201, third.text
        third_id = third.json()["confirmationId"]
        async with env.db() as db:
            rows = list(
                db.execute(
                    select(TranscriptionConfirmation)
                    .where(TranscriptionConfirmation.task_id == task_id)
                    .order_by(TranscriptionConfirmation.confirmation_version)
                ).scalars()
            )
            assert [r.confirmation_version for r in rows] == [1, 2, 3]

        accepted = await env.submit_answer(
            client,
            sid,
            text="第三版确认",
            modality="voice",
            confirmation_id=third_id,
            snapshot=snap,
        )
        assert accepted["status"] == "generating"


@pytest.mark.asyncio
async def test_transcription_version_and_turn_guards(env, monkeypatch):
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        audio_id, task_id, _ = await create_ready_transcription(env, client, sid, snap, monkeypatch)
        base_conf = {
            "questionId": snap["currentQuestionId"],
            "turn": snap["turn"],
            "expectedVersion": snap["version"],
            "revision": 1,
            "finalText": "确认文本",
        }

        wrong_revision = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={**base_conf, "revision": 2},
        )
        assert_error(wrong_revision, 409, "TRANSCRIPT_CHANGED")

        wrong_version = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={**base_conf, "expectedVersion": snap["version"] + 1},
        )
        assert_error(wrong_version, 409, "STALE_TURN")

        blank = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions/{task_id}/confirmations",
            json={**base_conf, "finalText": "   "},
        )
        assert_error(blank, 422, "INVALID_TRANSCRIPT")

        wrong_question_start = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions",
            json={"audioId": audio_id, "questionId": "q_wrong"},
        )
        assert_error(wrong_question_start, 409, "AUDIO_QUESTION_MISMATCH")

        missing_audio = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions",
            json={"audioId": "aud_missing", "questionId": snap["currentQuestionId"]},
        )
        assert_error(missing_audio, 404, "AUDIO_NOT_FOUND")

        async with env.db() as db:
            audio = db.get(AudioResource, audio_id)
            assert audio is not None
            audio.status = "expired"
            db.commit()
        expired = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions",
            json={"audioId": audio_id, "questionId": snap["currentQuestionId"]},
        )
        assert_error(expired, 410, "AUDIO_EXPIRED")


@pytest.mark.asyncio
async def test_upload_audio_validation_and_idempotency(env):
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        base_meta = {
            "questionId": snap["currentQuestionId"],
            "turn": snap["turn"],
            "expectedVersion": snap["version"],
            "mimeType": "audio/webm",
            "durationMs": 1000,
        }

        bad_meta = await upload_audio(client, sid, snap, metadata_raw="{not-json")
        assert_error(bad_meta, 422, "INVALID_METADATA")

        empty = await upload_audio(client, sid, snap, content=b"", metadata=base_meta)
        assert_error(empty, 422, "EMPTY_AUDIO")

        bad_mime = await upload_audio(
            client, sid, snap, content=b"not-audio", content_type="text/plain",
            metadata={**base_meta, "mimeType": "text/plain"},
        )
        assert_error(bad_mime, 415, "UNSUPPORTED_AUDIO")

        mismatch_magic = await upload_audio(
            client, sid, snap, content=b"OggS-directory-not-webm",
            content_type="audio/webm", metadata=base_meta,
        )
        assert_error(mismatch_magic, 415, "UNSUPPORTED_AUDIO")

        zero_duration = await upload_audio(
            client, sid, snap, metadata={**base_meta, "durationMs": 0}
        )
        assert_error(zero_duration, 422, "INVALID_AUDIO_DURATION")

        too_long = await upload_audio(
            client, sid, snap, metadata={**base_meta, "durationMs": env.settings.audio_max_duration_ms + 1}
        )
        assert_error(too_long, 413, "AUDIO_TOO_LONG")

        key = "audio-idem-fixed"
        first = await upload_audio(client, sid, snap, metadata=base_meta, key=key)
        assert first.status_code == 201, first.text
        body = first.json()
        assert set(body) == {"id", "mimeType", "durationMs", "expiresAt"}
        replay = await upload_audio(client, sid, snap, metadata=base_meta, key=key)
        assert replay.status_code == 201
        assert replay.json() == body

        conflict = await upload_audio(
            client, sid, snap, metadata=base_meta, key=key, filename="different.webm"
        )
        assert_error(conflict, 409, "IDEMPOTENCY_CONFLICT")

        env.settings.audio_max_bytes = 8
        oversized_before_metadata = await upload_audio(
            client, sid, snap, content=b"x" * 9, metadata_raw="{broken-metadata", key="too-large"
        )
        assert_error(oversized_before_metadata, 413, "AUDIO_TOO_LARGE")


@pytest.mark.asyncio
async def test_transcription_pause_retry_and_terminal_failure(env, monkeypatch):
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        uploaded = await upload_audio(client, sid, snap)
        assert uploaded.status_code == 201
        audio_id = uploaded.json()["id"]
        start_payload = {"audioId": audio_id, "questionId": snap["currentQuestionId"]}

        paused_resp = await env.post(client, f"/api/v1/interviews/{sid}/pause", json={"expectedVersion": snap["version"]})
        assert paused_resp.status_code == 200
        paused_start = await env.post(client, f"/api/v1/interviews/{sid}/transcriptions", json=start_payload)
        body = assert_error(paused_start, 409, "SESSION_PAUSED")
        assert body["currentVersion"] == paused_resp.json()["version"]

        resumed = await env.post(
            client,
            f"/api/v1/interviews/{sid}/resume",
            json={"expectedVersion": paused_resp.json()["version"]},
        )
        assert resumed.status_code == 200
        started = await env.post(client, f"/api/v1/interviews/{sid}/transcriptions", json=start_payload)
        assert started.status_code == 202, started.text
        task_id = started.json()["taskId"]

        calls = {"n": 0}

        async def flaky(settings, audio, language):
            calls["n"] += 1
            raise AppError(503, "ASR_TIMEOUT", "识别服务超时", retryable=True)

        monkeypatch.setattr("app.worker.transcribe_with_provider", flaky)
        await env.drain_worker()
        first = (await client.get(f"/api/v1/interviews/{sid}/transcriptions/{task_id}")).json()
        assert first["status"] == "pending"
        assert first["text"] is None

        async with env.db() as db:
            bg = db.execute(
                select(BackgroundTask).where(BackgroundTask.ref_id == task_id)
            ).scalar_one()
            bg.next_run_at = time.time() - 1
            db.commit()

        await env.drain_worker()
        assert calls["n"] == 2
        failed = (await client.get(f"/api/v1/interviews/{sid}/transcriptions/{task_id}")).json()
        assert failed["status"] == "failed"
        assert failed["error"]["code"] == "ASR_TIMEOUT"
        assert failed["error"]["retryable"] is True

        retried = await env.post(
            client,
            f"/api/v1/interviews/{sid}/transcriptions",
            json={**start_payload, "retryOf": task_id},
        )
        assert retried.status_code == 202, retried.text
        assert retried.json()["taskId"] != task_id
        assert retried.json()["status"] == "pending"


@pytest.mark.asyncio
async def test_sse_replay_cursor_priority_and_terminal_close(env):
    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        await env.submit_answer(
            client,
            sid,
            text="这是一段用于触发面试官回复并生成 SSE 事件的回答。",
            snapshot=snap,
        )
        await env.drain_worker()
        mid = await env.snapshot(client, sid)
        ended = await env.post(
            client,
            f"/api/v1/interviews/{sid}/end",
            json={"expectedVersion": mid["version"], "reason": "user"},
        )
        assert ended.status_code == 200, ended.text
        ended_snap = await env.snapshot(client, sid)
        last_id = ended_snap["lastEventId"]
        assert last_id >= 3

        response, events, raw = await read_stream(
            client, f"/api/v1/interviews/{sid}/events"
        )
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        ids = [e[0] for e in events]
        types = [e[1] for e in events]
        assert ids == sorted(ids) and len(ids) == len(set(ids))
        assert ids[-1] == last_id
        assert "answer.accepted" in types
        assert "reply.started" in types
        assert "reply.completed" in types
        assert "session.ended" in types
        assert "reply.delta" not in types
        assert "event: session.ended" in raw

        _, replay_empty, _ = await read_stream(
            client, f"/api/v1/interviews/{sid}/events", params={"afterEventId": last_id}
        )
        assert replay_empty == []

        header_id = ids[-2]
        _, header_events, _ = await read_stream(
            client,
            f"/api/v1/interviews/{sid}/events",
            headers={"Last-Event-ID": str(header_id)},
            params={"afterEventId": 0},
        )
        assert header_events == [events[-1]]

        invalid = await client.get(
            f"/api/v1/interviews/{sid}/events", params={"afterEventId": "abc"}
        )
        assert_error(invalid, 400, "INVALID_CURSOR")
        future = await client.get(
            f"/api/v1/interviews/{sid}/events", params={"afterEventId": last_id + 1}
        )
        assert_error(future, 410, "EVENT_CURSOR_EXPIRED")

