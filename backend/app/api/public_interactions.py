"""Public candidate interactions: answers, messages, generations, audio and SSE (C1-C5, V1-V4, E1)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import run_with_busy_retry
from ..errors import AppError
from ..ids import now_ms
from ..models import Guest, InterviewSession, Message, SessionEvent
from ..schemas import (
    AnswerSubmitRequest,
    AudioMetadata,
    ConfirmationRequest,
    ExpectedVersionRequest,
    SkipRequest,
    TranscriptionStartRequest,
)
from ..security import verify_guest_cookie_value
from ..services.audio_service import (
    cleanup_created_audio_file,
    create_confirmation,
    get_transcription,
    record_audio_upload,
    start_transcription,
    validate_audio_upload,
    write_new_audio_file,
)
from ..services.idempotency import make_request_hash, require_idempotency_key, run_idempotent
from ..services.interview_service import (
    get_generation,
    get_valid_guest,
    list_messages,
    message_to_dict,
    own_session,
    retry_generation,
    skip_question,
    submit_answer,
)
from ..services.sse_polling import SsePollingClosed, SsePollingOverloaded
from .deps import get_db, get_guest, get_settings

router = APIRouter(prefix="/api/v1", tags=["public-interactions"])

logger = logging.getLogger(__name__)

_CONFIRMATION_PUBLIC_FIELDS = ("confirmationId", "audioId", "taskId", "revision", "finalText")


def _parse_optional_int(raw: str | None, *, default: int | None, name: str) -> int | None:
    if raw is None:
        return default
    try:
        value = int(raw, 10)
    except (TypeError, ValueError):
        raise AppError(400, "INVALID_CURSOR", f"{name} 游标无效", retryable=False)
    return value


def _parse_messages_query(request: Request) -> tuple[int, int | None, int]:
    after_seq = _parse_optional_int(request.query_params.get("afterSeq"), default=0, name="afterSeq")
    through_seq = _parse_optional_int(request.query_params.get("throughSeq"), default=None, name="throughSeq")
    limit = _parse_optional_int(request.query_params.get("limit"), default=30, name="limit")
    assert after_seq is not None and limit is not None
    if after_seq < 0 or limit < 1 or limit > 100 or (through_seq is not None and through_seq < 0):
        raise AppError(400, "INVALID_CURSOR", "消息游标无效", retryable=False)
    return after_seq, through_seq, limit


# ---------------------------------------------------------------------------
# C1-C5
# ---------------------------------------------------------------------------

@router.post("/interviews/{session_id}/answers")
def submit_answer_route(
    session_id: str,
    payload: AnswerSubmitRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    own_session(db, guest.id, session_id)
    key = require_idempotency_key(idempotency_key, settings)
    # Preserve previous request fingerprints when callers omit the new flag.
    body_data=payload.model_dump(exclude={"confirmForTeaching"})
    if payload.confirmForTeaching is True: body_data["confirmForTeaching"]=True
    request_hash = make_request_hash(path_params={"sessionId": session_id}, body=body_data)
    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews/{sessionId}/answers",
        key=key,
        request_hash=request_hash,
        fn=lambda: (
            202,
            submit_answer(
                db,
                settings,
                guest_id=guest.id,
                session_id=session_id,
                question_id=payload.questionId,
                turn=payload.turn,
                expected_version=payload.expectedVersion,
                modality=payload.modality,
                original_text=payload.originalText,
                final_text=payload.finalText,
                confirmation_id=payload.confirmationId,
                confirm_for_teaching=payload.confirmForTeaching is True,
            ),
        ),
    )
    response.status_code = status
    return body


@router.post("/interviews/{session_id}/skip")
def skip_route(
    session_id: str,
    payload: SkipRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    own_session(db, guest.id, session_id)
    key = require_idempotency_key(idempotency_key, settings)
    request_hash = make_request_hash(path_params={"sessionId": session_id}, body=payload.model_dump())
    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews/{sessionId}/skip",
        key=key,
        request_hash=request_hash,
        fn=lambda: (
            202,
            skip_question(
                db,
                settings,
                guest_id=guest.id,
                session_id=session_id,
                question_id=payload.questionId,
                turn=payload.turn,
                expected_version=payload.expectedVersion,
            ),
        ),
    )
    response.status_code = status
    return body


@router.get("/interviews/{session_id}/messages")
def messages_route(
    session_id: str,
    request: Request,
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
):
    after_seq, through_seq, limit = _parse_messages_query(request)
    return list_messages(
        db,
        guest.id,
        session_id,
        after_seq=after_seq,
        through_seq=through_seq,
        limit=limit,
    )


@router.get("/interviews/{session_id}/generations/{generation_id}")
def generation_route(
    session_id: str,
    generation_id: str,
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
):
    return get_generation(db, guest.id, session_id, generation_id)


@router.post("/interviews/{session_id}/generations/{generation_id}/retry")
def retry_generation_route(
    session_id: str,
    generation_id: str,
    payload: ExpectedVersionRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    own_session(db, guest.id, session_id)
    key = require_idempotency_key(idempotency_key, settings)
    request_hash = make_request_hash(
        path_params={"sessionId": session_id, "generationId": generation_id},
        body=payload.model_dump(),
    )
    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews/{sessionId}/generations/{generationId}/retry",
        key=key,
        request_hash=request_hash,
        fn=lambda: (
            202,
            retry_generation(
                db,
                settings,
                guest_id=guest.id,
                session_id=session_id,
                generation_id=generation_id,
                expected_version=payload.expectedVersion,
            ),
        ),
    )
    response.status_code = status
    return body


@router.post("/interviews/{session_id}/generations/{generation_id}/continue-plan")
def continue_plan_route(
    session_id: str,
    generation_id: str,
    payload: ExpectedVersionRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    own_session(db, guest.id, session_id)
    key = require_idempotency_key(idempotency_key, settings)
    request_hash = make_request_hash(
        path_params={"sessionId": session_id, "generationId": generation_id},
        body=payload.model_dump(),
    )
    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews/{sessionId}/generations/{generationId}/continue-plan",
        key=key,
        request_hash=request_hash,
        fn=lambda: (
            202,
            retry_generation(
                db,
                settings,
                guest_id=guest.id,
                session_id=session_id,
                generation_id=generation_id,
                expected_version=payload.expectedVersion,
                continue_plan=True,
            ),
        ),
    )
    response.status_code = status
    return body


# ---------------------------------------------------------------------------
# V1-V4
# ---------------------------------------------------------------------------

def _parse_audio_metadata(raw: str) -> AudioMetadata:
    if not raw or not raw.strip():
        raise AppError(422, "INVALID_METADATA", "音频元数据不能为空", retryable=False)
    try:
        decoded = json.loads(raw)
        if not isinstance(decoded, dict):
            raise ValueError("metadata must be an object")
        return AudioMetadata.model_validate(decoded)
    except (ValueError, TypeError, ValidationError):
        raise AppError(422, "INVALID_METADATA", "音频元数据格式无效", retryable=False)


@router.post("/interviews/{session_id}/audio")
async def upload_audio_route(
    session_id: str,
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    metadata: str = Form(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    settings: Settings = Depends(get_settings),
):
    state = request.app.state
    read_factory = getattr(state, "read_session_factory", state.session_factory)
    write_factory = getattr(state, "write_session_factory", state.session_factory)
    loop = asyncio.get_running_loop()
    executor = getattr(state, "db_executor", None)

    # Guest authentication and session ownership use a short read transaction
    # in a worker thread. No Session or transaction exists while reading the
    # uploaded bytes, hashing or writing the new file below.
    def authenticate_upload_owner() -> str:
        def attempt() -> str:
            with read_factory() as db:
                raw_cookie = request.cookies.get(settings.guest_cookie_name)
                verified_guest_id = verify_guest_cookie_value(raw_cookie, settings.secret_key)
                guest = get_valid_guest(db, verified_guest_id or "")
                if guest is None:
                    raise AppError(
                        401,
                        "GUEST_UNAUTHORIZED",
                        "访客凭据无效或已过期，请重新建立访客身份",
                        retryable=False,
                    )
                own_session(db, guest.id, session_id)
                return guest.id

        return run_with_busy_retry(attempt)

    guest_id = await loop.run_in_executor(executor, authenticate_upload_owner)
    key = require_idempotency_key(idempotency_key, settings)

    filename = file.filename or ""
    content_type = file.content_type or ""
    try:
        file_bytes = await file.read(settings.audio_max_bytes + 1)
    finally:
        await file.close()
    if len(file_bytes) > settings.audio_max_bytes:
        raise AppError(413, "AUDIO_TOO_LARGE", "音频超过 10 MiB 上限，请缩短录音", retryable=False)
    meta = _parse_audio_metadata(metadata)
    meta_dict = meta.model_dump()
    file_sha = hashlib.sha256(file_bytes).hexdigest()
    request_hash = make_request_hash(
        path_params={"sessionId": session_id},
        body={
            "fileSha256": file_sha,
            "filename": filename,
            "contentType": content_type,
            "metadata": meta_dict,
        },
    )
    validated = validate_audio_upload(
        settings,
        file_bytes=file_bytes,
        content_type=content_type,
        metadata=meta_dict,
    )

    # File creation happens outside any DB transaction, after all payload
    # validation. The returned path is newly created and never overwrites an
    # existing upload; only this path may be compensated on later failure.
    audio_id, target_path = write_new_audio_file(settings, session_id, file_bytes)

    def attempt_upload() -> tuple[int, dict[str, Any], bool]:
        def attempt() -> tuple[int, dict[str, Any], bool]:
            db = write_factory()
            try:
                def execute_once() -> tuple[int, dict[str, Any]]:
                    result = record_audio_upload(
                        db,
                        settings,
                        guest_id=guest_id,
                        session_id=session_id,
                        audio_id=audio_id,
                        storage_path=target_path,
                        file_bytes=file_bytes,
                        filename=filename,
                        metadata=meta_dict,
                        validated=validated,
                    )
                    return 201, result

                status, body = run_idempotent(
                    db,
                    settings,
                    owner_id=guest_id,
                    scope="POST:/api/v1/interviews/{sessionId}/audio",
                    key=key,
                    request_hash=request_hash,
                    fn=execute_once,
                )
                db.commit()
                # Attempt-local ownership decision, computed only after this
                # transaction commits. No state is carried across BUSY retries:
                # keep this request's pre-created file only when the committed
                # response owns this request's audio_id. A retry that replays
                # another request's idempotent receipt must delete our file.
                keep_current_file = body.get("id") == audio_id
                return status, body, keep_current_file
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

        return run_with_busy_retry(attempt)

    def finalize_after_future(future: asyncio.Future) -> None:
        try:
            _status, _body, keep_current_file = future.result()
        except BaseException:
            cleanup_created_audio_file(target_path)
            return
        if not keep_current_file:
            cleanup_created_audio_file(target_path)

    future = loop.run_in_executor(executor, attempt_upload)
    try:
        status, body, keep_current_file = await asyncio.shield(future)
    except asyncio.CancelledError:
        # The executor thread owns its Session and will finish/close it. Once
        # it settles, remove the newly written file only if this upload did not
        # commit its own audio record.
        future.add_done_callback(finalize_after_future)
        raise
    except BaseException:
        cleanup_created_audio_file(target_path)
        raise
    if not keep_current_file:
        cleanup_created_audio_file(target_path)
    response.status_code = status
    return body


@router.post("/interviews/{session_id}/transcriptions")
def start_transcription_route(
    session_id: str,
    payload: TranscriptionStartRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    own_session(db, guest.id, session_id)
    key = require_idempotency_key(idempotency_key, settings)
    request_hash = make_request_hash(path_params={"sessionId": session_id}, body=payload.model_dump())
    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews/{sessionId}/transcriptions",
        key=key,
        request_hash=request_hash,
        fn=lambda: (
            202,
            start_transcription(
                db,
                settings,
                guest_id=guest.id,
                session_id=session_id,
                audio_id=payload.audioId,
                question_id=payload.questionId,
                language=payload.language,
                retry_of=payload.retryOf,
            ),
        ),
    )
    response.status_code = status
    return body


@router.get("/interviews/{session_id}/transcriptions/{task_id}")
def transcription_route(
    session_id: str,
    task_id: str,
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
):
    return get_transcription(db, guest.id, session_id, task_id)


@router.post("/interviews/{session_id}/transcriptions/{task_id}/confirmations")
def confirmation_route(
    session_id: str,
    task_id: str,
    payload: ConfirmationRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    own_session(db, guest.id, session_id)
    key = require_idempotency_key(idempotency_key, settings)
    request_hash = make_request_hash(
        path_params={"sessionId": session_id, "taskId": task_id},
        body=payload.model_dump(),
    )

    def execute_once() -> tuple[int, dict[str, Any]]:
        full = create_confirmation(
            db,
            settings,
            guest_id=guest.id,
            session_id=session_id,
            task_id=task_id,
            question_id=payload.questionId,
            turn=payload.turn,
            expected_version=payload.expectedVersion,
            revision=payload.revision,
            final_text=payload.finalText,
        )
        projected = {field: full[field] for field in _CONFIRMATION_PUBLIC_FIELDS}
        return 201, projected

    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews/{sessionId}/transcriptions/{taskId}/confirmations",
        key=key,
        request_hash=request_hash,
        fn=execute_once,
    )
    response.status_code = status
    return body


# ---------------------------------------------------------------------------
# E1: SSE replay + live tail
# ---------------------------------------------------------------------------

def _parse_event_cursor_values(header_cursor: str | None, query_cursor: str | None) -> int:
    if header_cursor is not None:
        raw = header_cursor.strip()
        name = "Last-Event-ID"
    else:
        raw = query_cursor.strip() if query_cursor is not None else "0"
        name = "afterEventId"
    try:
        cursor = int(raw, 10)
    except (TypeError, ValueError):
        raise AppError(400, "INVALID_CURSOR", f"{name} 事件游标无效", retryable=False)
    if cursor < 0:
        raise AppError(400, "INVALID_CURSOR", f"{name} 事件游标无效", retryable=False)
    return cursor


def _parse_event_cursor(request: Request) -> int:
    return _parse_event_cursor_values(
        request.headers.get("last-event-id"),
        request.query_params.get("afterEventId"),
    )


def _project_event(db: Session, event: SessionEvent) -> dict[str, Any]:
    payload = event.payload or {}
    base: dict[str, Any] = {
        "sessionId": payload.get("sessionId") or event.session_id,
        "eventId": event.id,
        "version": event.version,
    }
    et = event.event_type
    if et == "answer.accepted":
        base.update(
            {
                "messageId": payload.get("messageId"),
                "seq": payload.get("seq"),
                "generationId": payload.get("generationId"),
            }
        )
    elif et == "reply.started":
        base["generationId"] = payload.get("generationId")
        if payload.get("retryOf") is not None:
            base["retryOf"] = payload.get("retryOf")
    elif et == "reply.completed":
        base.update(
            {
                "generationId": payload.get("generationId"),
                "decision": payload.get("decision"),
                "message": None,
            }
        )
        message_id = payload.get("messageId")
        if message_id:
            msg = db.get(Message, message_id)
            if msg is not None and msg.session_id == event.session_id:
                base["message"] = message_to_dict(msg)
    elif et == "reply.failed":
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        base.update(
            {
                "generationId": payload.get("generationId"),
                "code": error.get("code") or payload.get("code") or "GENERATION_FAILED",
                "message": error.get("message") or payload.get("message") or "回复生成失败",
                "requestId": error.get("requestId") or payload.get("requestId") or "",
                "retryable": bool(error.get("retryable", payload.get("retryable", False))),
            }
        )
    elif et == "session.updated":
        base.update(
            {
                "status": payload.get("status"),
                "turn": payload.get("turn"),
                "elapsedMs": payload.get("elapsedMs"),
            }
        )
    elif et == "session.ended":
        base.update(
            {
                "endedAt": payload.get("endedAt"),
                "reportStatus": payload.get("reportStatus"),
            }
        )
    elif et == "asr.updated":
        base.update(
            {
                "taskId": payload.get("taskId"),
                "status": payload.get("status"),
            }
        )
    else:
        for key, value in payload.items():
            if key not in base:
                base[key] = value
    return base


def _format_sse(event_type: str, data: dict[str, Any]) -> bytes:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"id: {data['eventId']}\nevent: {event_type}\ndata: {text}\n\n".encode("utf-8")


def _overload_delay(base: float, cap: float, streak: int) -> float:
    if not (math.isfinite(base) and math.isfinite(cap) and 0 < base <= cap):
        raise ValueError("SSE backoff requires finite 0 < base <= cap")
    if type(streak) is not int or streak < 1:
        raise ValueError("SSE overload streak must be a positive integer")
    # Compare exponents before scaling, including subnormal base and max float.
    mantissa, exponent = math.frexp(base)
    cap_mantissa, cap_exponent = math.frexp(cap)
    shift = streak - 1
    gap = cap_exponent - exponent
    if shift > gap or (shift == gap and mantissa >= cap_mantissa):
        return cap
    return math.ldexp(base, shift)


async def _watch_initial_auth(request, operation):
    """One receive consumer until streaming starts; cancellation is request-only."""
    async def disconnected():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    validation = asyncio.create_task(operation)
    watcher = asyncio.create_task(disconnected())
    try:
        await asyncio.wait((watcher, validation), return_when=asyncio.FIRST_COMPLETED)
        if watcher.done():
            watcher.result()
            return None
        return validation.result()
    finally:
        for task in (watcher, validation):
            task.cancel()
        await asyncio.gather(watcher, validation, return_exceptions=True)


@router.get("/interviews/{session_id}/events")
async def events_route(
    session_id: str,
    request: Request,
):
    settings: Settings = request.app.state.settings
    cookie_name = settings.guest_cookie_name
    secret = settings.secret_key
    state = request.app.state
    read_session_factory = getattr(state, "read_session_factory", state.session_factory)
    sse_poller = getattr(state, "sse_poller", None)
    if sse_poller is None:  # pragma: no cover - defensive fallback for embedders
        from ..services.sse_polling import SsePollingPool

        sse_poller = SsePollingPool(
            max_workers=getattr(settings, "sse_poll_max_workers", 4),
            queue_max=getattr(settings, "sse_poll_queue_max", 128),
        )
        state.sse_poller = sse_poller
    raw_cookie = request.cookies.get(cookie_name)
    header_cursor = request.headers.get("last-event-id")
    query_cursor = request.query_params.get("afterEventId")
    configured_base = settings.sse_poll_backoff_base_seconds
    configured_max = settings.sse_poll_backoff_max_seconds
    _overload_delay(configured_base, configured_max, 1)  # validate before clamping
    max_backoff = configured_max
    base_backoff = min(max_backoff, max(0.01, configured_base))

    # Long-lived SSE responses must not inherit a FastAPI yield dependency.
    # Validation uses a dedicated bounded read-only pool (not the default
    # asyncio executor) and closes the Session before any streaming starts.
    # Error priority: guest auth (401) -> session ownership (404 existing
    # contract) -> cursor syntax (400) -> cursor range (410).
    def validate_stream_request() -> tuple[str, int]:
        def attempt() -> tuple[str, int]:
            with read_session_factory() as db:
                verified_guest_id = verify_guest_cookie_value(raw_cookie, secret)
                guest = get_valid_guest(db, verified_guest_id or "")
                if guest is None:
                    raise AppError(
                        401,
                        "GUEST_UNAUTHORIZED",
                        "访客凭据无效或已过期，请重新建立访客身份",
                        retryable=False,
                    )
                live_session = own_session(db, guest.id, session_id)
                cursor = _parse_event_cursor_values(header_cursor, query_cursor)
                if cursor > live_session.last_event_id:
                    raise AppError(
                        410,
                        "EVENT_CURSOR_EXPIRED",
                        "历史事件已过期，请重新同步",
                        retryable=False,
                    )
                return guest.id, cursor

        return run_with_busy_retry(attempt)

    # Capacity backoff for the initial validation before the stream opens.
    async def validate_with_backoff():
        streak = 0
        while True:
            try:
                return await sse_poller.run(validate_stream_request)
            except SsePollingOverloaded:
                streak += 1
                await asyncio.sleep(_overload_delay(base_backoff, max_backoff, streak))

    validated = await _watch_initial_auth(request, validate_with_backoff())
    if validated is None:
        return Response(status_code=499)
    guest_id, cursor = validated

    def poll_stream_events(current_cursor: int) -> tuple[list[bytes], int, bool] | None:
        def attempt():
            with read_session_factory() as poll_db:
                current_guest_id = verify_guest_cookie_value(raw_cookie, secret)
                current_guest = get_valid_guest(poll_db, current_guest_id or "")
                if current_guest is None or current_guest.id != guest_id:
                    return None
                live_session = own_session(poll_db, guest_id, session_id)
                rows = list(
                    poll_db.execute(
                        select(SessionEvent)
                        .where(
                            SessionEvent.session_id == session_id,
                            SessionEvent.id > current_cursor,
                        )
                        .order_by(SessionEvent.id)
                        .limit(200)
                    ).scalars().all()
                )
                emitted: list[bytes] = []
                new_cursor = current_cursor
                ended = False
                for event in rows:
                    emitted.append(_format_sse(event.event_type, _project_event(poll_db, event)))
                    new_cursor = event.id
                    if event.event_type == "session.ended":
                        ended = True
                if live_session.status == "ended" and not emitted and new_cursor >= live_session.last_event_id:
                    ended = True
                return emitted, new_cursor, ended

        return run_with_busy_retry(attempt)

    async def event_stream():
        nonlocal cursor
        last_sent = time.monotonic()
        overload_streak = 0
        try:
            while True:
                if await request.is_disconnected():
                    # Do not submit any new poll after the client went away.
                    break
                try:
                    result = await sse_poller.run(lambda: poll_stream_events(cursor))
                except SsePollingOverloaded:
                    overload_streak += 1
                    delay = _overload_delay(base_backoff, max_backoff, overload_streak)
                    await asyncio.sleep(delay)
                    continue
                except SsePollingClosed:
                    break
                except AppError:
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("SSE polling failed session_id=%s", session_id)
                    break
                overload_streak = 0
                if result is None:
                    break
                emitted, cursor, ended = result
                for chunk in emitted:
                    yield chunk
                    last_sent = time.monotonic()
                if ended:
                    break
                if not emitted and time.monotonic() - last_sent >= 15.0:
                    yield b": heartbeat\n\n"
                    last_sent = time.monotonic()
                if not emitted:
                    await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
