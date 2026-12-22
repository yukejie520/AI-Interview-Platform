"""Audio ingestion, transcription tasks, confirmations and ASR provider adapter."""
from __future__ import annotations

import hashlib
import io
import wave
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import Settings
from ..errors import AppError
from ..ids import new_id, now_ms, sha256_text
from ..models import (
    AudioResource,
    BackgroundTask,
    InterviewSession,
    TranscriptionConfirmation,
    TranscriptionTask,
)
from .interview_service import _check_turn, append_event, own_session

logger = logging.getLogger(__name__)

MIME_ALIASES = {
    "audio/webm": "audio/webm",
    "video/webm": "audio/webm",
    "audio/ogg": "audio/ogg",
    "application/ogg": "audio/ogg",
    "audio/mp4": "audio/mp4",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "video/mp4": "audio/mp4",
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/mpeg": "audio/mpeg",
    "audio/mp3": "audio/mpeg",
    "audio/mpeg3": "audio/mpeg",
}
ALLOWED_MAGIC_KIND = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/wav": "wav",
    "audio/mpeg": "mpeg",
}


def _base_mime(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


def sniff_audio_kind(data: bytes) -> str | None:
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if data[:4] == b"OggS":
        return "ogg"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "mp4"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mpeg"
    return None


def _safe_audio_path(settings: Settings, session_id: str, audio_id: str) -> Path:
    root = settings.audio_dir.resolve()
    target = (root / session_id / f"{audio_id}.bin").resolve()
    if root not in target.parents:
        raise AppError(400, "INVALID_PATH", "非法音频路径", retryable=False)
    return target


def delete_audio_file(settings: Settings, session_id: str, audio_id: str) -> bool:
    """Best-effort deletion of an audio payload and any temporary sibling.

    Returns True when no file remains at the target path. This is used by the
    upload transaction compensator and by expiry cleanup.
    """
    try:
        target = _safe_audio_path(settings, session_id, audio_id)
    except AppError:
        return False
    ok = True
    for path in (target, target.with_suffix(".tmp")):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            ok = False
            logger.warning("audio cleanup failed path=%s", path, exc_info=True)
    return ok


def validate_audio_upload(
    settings: Settings,
    *,
    file_bytes: bytes,
    content_type: str | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Pure payload validation; performs no filesystem or database writes."""
    if len(file_bytes) == 0:
        raise AppError(422, "EMPTY_AUDIO", "音频文件为空", retryable=False)
    if len(file_bytes) > settings.audio_max_bytes:
        raise AppError(413, "AUDIO_TOO_LARGE", "音频超过 10 MiB 上限，请缩短录音", retryable=False)
    claimed_mime = _base_mime(metadata.get("mimeType") or content_type)
    canonical = MIME_ALIASES.get(claimed_mime)
    if canonical is None:
        raise AppError(415, "UNSUPPORTED_AUDIO", "无法解码此音频，请重录或改用文字", retryable=False)
    actual_kind = sniff_audio_kind(file_bytes)
    if actual_kind is None or actual_kind != ALLOWED_MAGIC_KIND[canonical]:
        raise AppError(415, "UNSUPPORTED_AUDIO", "音频内容与声明格式不一致，请重录或改用文字", retryable=False)
    duration_ms = int(metadata.get("durationMs") or 0)
    if duration_ms <= 0:
        raise AppError(422, "INVALID_AUDIO_DURATION", "缺少有效录音时长", retryable=False)
    if duration_ms > settings.audio_max_duration_ms:
        raise AppError(413, "AUDIO_TOO_LONG", "录音超过 180 秒上限，请缩短录音", retryable=False)
    return {"mimeType": canonical, "durationMs": duration_ms}


def write_new_audio_file(settings: Settings, session_id: str, file_bytes: bytes) -> tuple[str, Path]:
    """Write a new upload outside any database transaction.

    The target path uses a fresh ``aud_*`` id and is never overwritten.  The
    caller owns cleanup of the returned path if the later DB transaction fails.
    """
    last_collision: Exception | None = None
    for _ in range(5):
        audio_id = new_id("aud")
        target = _safe_audio_path(settings, session_id, audio_id)
        tmp = target.with_suffix(".tmp")
        if target.exists() or tmp.exists():
            continue
        created_tmp = False
        replaced = False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # xb guarantees this attempt only writes a temporary file it created.
            with open(tmp, "xb") as handle:
                created_tmp = True
                handle.write(file_bytes)
            if target.exists():
                raise FileExistsError(str(target))
            os.replace(tmp, target)
            replaced = True
            return audio_id, target
        except FileExistsError as exc:
            last_collision = exc
            if created_tmp:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    logger.warning("audio temp cleanup failed path=%s", tmp, exc_info=True)
            continue
        except Exception:
            if created_tmp:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    logger.warning("audio temp cleanup failed path=%s", tmp, exc_info=True)
            if replaced:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    logger.warning("audio target cleanup failed path=%s", target, exc_info=True)
            raise
    raise AppError(
        503,
        "AUDIO_STORAGE_UNAVAILABLE",
        "音频存储暂时不可用，请稍后重试",
        retryable=True,
    ) from last_collision


def cleanup_created_audio_file(path: Path) -> bool:
    """Best-effort removal of a file created by ``write_new_audio_file`` only."""
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        logger.warning("audio compensation cleanup failed path=%s", path, exc_info=True)
        return False


def record_audio_upload(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    audio_id: str,
    storage_path: Path,
    file_bytes: bytes,
    filename: str | None,
    metadata: dict[str, Any],
    validated: dict[str, Any],
) -> dict[str, Any]:
    """Validate session/turn and persist the AudioResource in the caller's short tx."""
    session = own_session(db, guest_id, session_id)
    _check_turn(
        session,
        str(metadata.get("questionId") or ""),
        int(metadata.get("turn", -1)),
        int(metadata.get("expectedVersion", -1)),
    )
    now = now_ms()
    expires = now + settings.audio_ttl_seconds * 1000
    canonical = validated["mimeType"]
    duration_ms = validated["durationMs"]
    row = AudioResource(
        id=audio_id,
        session_id=session.id,
        guest_id=guest_id,
        question_id=str(metadata.get("questionId")),
        filename=(filename or "audio")[:255],
        content_type=canonical,
        size_bytes=len(file_bytes),
        duration_ms=duration_ms,
        sha256=hashlib.sha256(file_bytes).hexdigest(),
        storage_path=str(storage_path),
        status="uploaded",
        expires_at=expires,
        created_at=now,
        deleted_at=None,
    )
    db.add(row)
    db.flush()
    return {"id": audio_id, "mimeType": canonical, "durationMs": duration_ms, "expiresAt": expires}


def upload_audio(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    file_bytes: bytes,
    filename: str | None,
    content_type: str | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Compatibility helper for callers that already own a transaction.

    HTTP uploads use the split validate/write/record phases in the route so the
    file is read and written outside any database transaction.
    """
    session = own_session(db, guest_id, session_id)
    _check_turn(
        session,
        str(metadata.get("questionId") or ""),
        int(metadata.get("turn", -1)),
        int(metadata.get("expectedVersion", -1)),
    )
    validated = validate_audio_upload(
        settings,
        file_bytes=file_bytes,
        content_type=content_type,
        metadata=metadata,
    )
    audio_id, target = write_new_audio_file(settings, session_id, file_bytes)
    try:
        return record_audio_upload(
            db,
            settings,
            guest_id=guest_id,
            session_id=session_id,
            audio_id=audio_id,
            storage_path=target,
            file_bytes=file_bytes,
            filename=filename,
            metadata=metadata,
            validated=validated,
        )
    except Exception:
        cleanup_created_audio_file(target)
        raise


def cleanup_expired_audio(db: Session, settings: Settings, *, limit: int = 200) -> int:
    """Mark expired uploads and remove their payloads; preserves audit rows.

    Callers own the transaction boundary. Rows whose payload cannot be removed
    stay in ``uploaded`` status so a later cleanup pass can retry.
    """
    now = now_ms()
    rows = list(
        db.execute(
            select(AudioResource)
            .where(AudioResource.status == "uploaded", AudioResource.expires_at <= now)
            .order_by(AudioResource.expires_at)
            .limit(limit)
        ).scalars().all()
    )
    cleaned = 0
    for audio in rows:
        if not delete_audio_file(settings, audio.session_id, audio.id):
            continue
        audio.status = "expired"
        audio.deleted_at = now
        cleaned += 1
    db.flush()
    return cleaned


def _own_audio(db: Session, guest_id: str, session_id: str, audio_id: str) -> AudioResource:
    own_session(db, guest_id, session_id)
    audio = db.get(AudioResource, audio_id)
    if audio is None or audio.session_id != session_id or audio.guest_id != guest_id:
        raise AppError(404, "AUDIO_NOT_FOUND", "录音不存在或不可访问", retryable=False)
    return audio


def start_transcription(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    audio_id: str,
    question_id: str,
    language: str | None,
    retry_of: str | None,
) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    audio = _own_audio(db, guest_id, session_id, audio_id)
    now = now_ms()
    if audio.status != "uploaded" or audio.expires_at <= now:
        if audio.status == "uploaded":
            audio.status = "expired"
        raise AppError(410, "AUDIO_EXPIRED", "录音已失效，请重新录制", retryable=False)
    if audio.question_id != question_id:
        raise AppError(409, "AUDIO_QUESTION_MISMATCH", "录音与当前问题不匹配", retryable=False)
    if session.status == "ended":
        raise AppError(409, "SESSION_ENDED", "面试已结束", retryable=False)
    if session.status == "paused":
        raise AppError(409, "SESSION_PAUSED", "面试已暂停", retryable=False, currentVersion=session.version)
    if session.status != "awaiting_answer" or session.current_question_id != question_id:
        raise AppError(409, "STALE_TURN", "问题或版本已改变，请刷新会话", retryable=False, currentVersion=session.version)
    if retry_of:
        old = db.get(TranscriptionTask, retry_of)
        if old is None or old.session_id != session.id or old.audio_id != audio_id:
            raise AppError(404, "TASK_NOT_FOUND", "转写任务不存在或不可访问", retryable=False)
        if old.status != "failed" or not old.retryable:
            raise AppError(409, "TASK_NOT_RETRYABLE", "该转写失败不可重试", retryable=False)
    existing = db.execute(
        select(TranscriptionTask).where(
            TranscriptionTask.session_id == session.id,
            TranscriptionTask.audio_id == audio_id,
            TranscriptionTask.question_id == question_id,
            TranscriptionTask.status.in_(["pending", "running", "ready"]),
        )
    ).scalars().first()
    if existing is not None:
        return {"taskId": existing.id, "audioId": audio_id, "status": existing.status, "text": existing.text if existing.status == "ready" else None, "pollAfterMs": 1000}
    task_id = new_id("asr")
    task = TranscriptionTask(
        id=task_id,
        session_id=session.id,
        audio_id=audio.id,
        question_id=question_id,
        language=(language or None),
        status="pending",
        text=None,
        revision=0,
        error_code=None,
        error_message=None,
        retryable=False,
        error_request_id=None,
        attempts=0,
        provider=settings.asr_provider,
        retry_of=retry_of,
        created_at=now,
        updated_at=now,
        completed_at=None,
    )
    db.add(task)
    db.add(
        BackgroundTask(
            id=new_id("task"), kind="transcription", ref_id=task_id, session_id=session.id,
            status="pending", attempts=0, max_attempts=settings.transcription_max_attempts,
            next_run_at=time.time(), lease_until=None, last_error=None,
            created_at=time.time(), updated_at=time.time(),
        )
    )
    db.flush()
    return {"taskId": task_id, "audioId": audio.id, "status": "pending", "text": None, "pollAfterMs": 1000}


def get_transcription(db: Session, guest_id: str, session_id: str, task_id: str) -> dict[str, Any]:
    own_session(db, guest_id, session_id)
    task = db.get(TranscriptionTask, task_id)
    if task is None or task.session_id != session_id:
        raise AppError(404, "TASK_NOT_FOUND", "转写任务不存在或不可访问", retryable=False)
    body: dict[str, Any] = {
        "taskId": task.id,
        "audioId": task.audio_id,
        "status": task.status,
        "text": task.text if task.status == "ready" else None,
        "revision": task.revision,
    }
    if task.status == "failed":
        body["error"] = {
            "code": task.error_code or "ASR_FAILED",
            "message": task.error_message or "语音识别失败",
            "requestId": task.error_request_id or "",
            "retryable": bool(task.retryable),
        }
    return body


def create_confirmation(
    db: Session,
    settings: Settings,
    *,
    guest_id: str,
    session_id: str,
    task_id: str,
    question_id: str,
    turn: int,
    expected_version: int,
    revision: int,
    final_text: str,
) -> dict[str, Any]:
    session = own_session(db, guest_id, session_id)
    _check_turn(session, question_id, turn, expected_version)
    task = db.get(TranscriptionTask, task_id)
    if task is None or task.session_id != session.id:
        raise AppError(404, "TASK_NOT_FOUND", "转写任务不存在或不可访问", retryable=False)
    if task.question_id != question_id:
        raise AppError(409, "TRANSCRIPT_CHANGED", "识别结果与当前问题不匹配，请重新确认", retryable=False)
    if task.status != "ready" or not task.text:
        raise AppError(409, "TRANSCRIPT_NOT_READY", "识别结果尚未就绪", retryable=task.status in ("pending", "running"), retryAfterMs=1000)
    if task.revision != revision:
        raise AppError(409, "TRANSCRIPT_CHANGED", "识别结果已变化，请重新确认", retryable=False)
    final = (final_text or "").strip()
    if not final or len(final) > settings.max_answer_chars:
        raise AppError(422, "INVALID_TRANSCRIPT", f"确认文本长度必须在 1–{settings.max_answer_chars} 字之间", retryable=False)
    now = now_ms()
    existing_confirmations = list(
        db.execute(
            select(TranscriptionConfirmation).where(TranscriptionConfirmation.task_id == task.id)
        ).scalars().all()
    )
    max_ver = 0
    for row in existing_confirmations:
        max_ver = max(max_ver, row.confirmation_version)
        if row.revoked_at is None and row.consumed_message_id is None:
            row.revoked_at = now
    conf = TranscriptionConfirmation(
        id=new_id("cf"),
        session_id=session.id,
        task_id=task.id,
        audio_id=task.audio_id,
        question_id=question_id,
        guest_id=guest_id,
        revision=revision,
        final_text=final,
        final_text_sha256=sha256_text(final),
        confirmation_version=max_ver + 1,
        expires_at=now + settings.confirmation_ttl_seconds * 1000,
        revoked_at=None,
        consumed_message_id=None,
        created_at=now,
    )
    db.add(conf)
    db.flush()
    return {
        "confirmationId": conf.id,
        "audioId": conf.audio_id,
        "taskId": conf.task_id,
        "revision": conf.revision,
        "finalText": conf.final_text,
        "finalTextSha256": conf.final_text_sha256,
        "expiresAt": conf.expires_at,
        "confirmationVersion": conf.confirmation_version,
    }


async def transcribe_with_provider(settings: Settings, audio: AudioResource, language: str | None) -> str:
    if settings.asr_provider == "unconfigured" or not settings.asr_api_key or not settings.asr_api_base:
        raise AppError(503, "ASR_UNAVAILABLE", "语音识别服务尚未配置，请改用文字回答", retryable=False)
    path = Path(audio.storage_path)
    if not path.exists():
        raise AppError(410, "AUDIO_EXPIRED", "录音文件已失效，请重新录制", retryable=False)
    data = path.read_bytes()
    deepseek = settings.asr_provider == "deepseek"
    # Opt-in; never dispatch DeepSeek keys to an arbitrary ASR base URL.
    if deepseek and settings.asr_api_base.rstrip("/") != "https://api.deepseek.com/v1":
        raise AppError(503, "ASR_UNAVAILABLE", "DeepSeek 语音服务地址配置不正确", retryable=False)
    if deepseek:
        # The workbench always sends WAV. Inspect the actual bytes, not browser-supplied duration/MIME.
        valid = False
        if len(data) <= 8 * 1024 * 1024:
            try:
                with wave.open(io.BytesIO(data), "rb") as wav:
                    frames, rate, channels = wav.getnframes(), wav.getframerate(), wav.getnchannels()
                    valid = (wav.getcomptype() == "NONE" and wav.getsampwidth() == 2 and channels in (1, 2)
                             and rate in {8000, 16000, 22050, 24000, 32000, 44100, 48000}
                             and 0 < frames <= rate * 120 and len(wav.readframes(frames)) == frames * channels * 2)
            except (wave.Error, EOFError, ValueError):
                pass
        if not valid:
            raise AppError(422, "ASR_AUDIO_UNSUPPORTED", "请使用 120 秒、8 MiB 以内的 16 位 PCM WAV", retryable=False)
    url = settings.asr_api_base.rstrip("/") + ("/tools/asr" if deepseek else "/audio/transcriptions")
    form: dict[str, str] = {"model": settings.asr_model}
    if language:
        form["language"] = language
    try:
        async with httpx.AsyncClient(timeout=settings.asr_timeout_seconds) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {settings.asr_api_key}"},
                files={"file": (audio.filename or "audio.webm", data, audio.content_type)},
                data=None if deepseek else form,
            )
    except httpx.TimeoutException as exc:
        raise AppError(504, "ASR_TIMEOUT", "语音识别超时", retryable=True) from exc
    except httpx.HTTPError as exc:
        raise AppError(502, "ASR_PROVIDER_ERROR", "语音识别服务暂时不可用", retryable=True) from exc
    if resp.status_code >= 400:
        retryable = resp.status_code == 429 or resp.status_code >= 500
        raise AppError(502, "ASR_PROVIDER_ERROR" if retryable else "ASR_REJECTED", "语音识别服务未能处理该音频", retryable=retryable)
    try:
        payload = resp.json()
        text = str(payload.get("text") or "").strip()
    except Exception as exc:
        raise AppError(502, "ASR_INVALID_RESPONSE", "语音识别返回格式无效", retryable=True) from exc
    if not text:
        raise AppError(422, "NO_SPEECH", "未识别到语音，请重录或使用文字", retryable=False)
    return text
