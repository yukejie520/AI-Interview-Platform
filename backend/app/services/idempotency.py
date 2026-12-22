"""Idempotency receipts for public write endpoints and internal generation decisions."""
from __future__ import annotations

import json
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..errors import AppError
from ..ids import new_id, now_ms, sha256_json
from ..models import IdempotencyRecord

MAX_KEY_LENGTH = 128


def require_idempotency_key(key: str | None, settings: Settings) -> str | None:
    if key is None or not key.strip():
        if settings.require_idempotency_key:
            raise AppError(400, "IDEMPOTENCY_KEY_REQUIRED", "缺少 Idempotency-Key 请求头")
        return None
    key = key.strip()
    if len(key) > MAX_KEY_LENGTH:
        raise AppError(400, "IDEMPOTENCY_KEY_INVALID", "Idempotency-Key 过长")
    return key


def make_request_hash(
    *,
    path_params: dict[str, Any] | None = None,
    body: Any = None,
    query: dict[str, Any] | None = None,
) -> str:
    return sha256_json({"path": path_params or {}, "body": body, "query": query or {}})


def find_idempotent_replay(
    db: Session,
    *,
    owner_id: str,
    scope: str,
    key: str | None,
    request_hash: str,
    now: int | None = None,
) -> tuple[int, dict[str, Any]] | None:
    """Return a stored replay, raising on key reuse with a different payload."""
    if key is None:
        return None
    current = now if now is not None else now_ms()
    rec = db.execute(
        select(IdempotencyRecord).where(
            IdempotencyRecord.guest_id == owner_id,
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.key == key,
        )
    ).scalar_one_or_none()
    if rec is None:
        return None
    if rec.expires_at <= current:
        db.delete(rec)
        db.flush()
        return None
    if rec.request_hash != request_hash:
        raise AppError(409, "IDEMPOTENCY_CONFLICT", "同一 Idempotency-Key 的请求内容不一致")
    return rec.status_code, json.loads(rec.response_body)


def store_idempotent_result(
    db: Session,
    settings: Settings,
    *,
    owner_id: str,
    scope: str,
    key: str | None,
    request_hash: str,
    status_code: int,
    body: dict[str, Any],
) -> None:
    """Persist one receipt; callers bind it to the business write transaction."""
    if key is None:
        return
    now = now_ms()
    resource_id = (
        body.get("id")
        or body.get("generationId")
        or body.get("messageId")
        or body.get("taskId")
        or body.get("confirmationId")
        or body.get("guestId")
        or body.get("retryOf")
        or ""
    )
    db.add(
        IdempotencyRecord(
            id=new_id("idm"),
            guest_id=owner_id,
            scope=scope,
            key=key,
            request_hash=request_hash,
            status_code=status_code,
            response_body=json.dumps(body, ensure_ascii=False),
            resource_id=str(resource_id)[:64] or None,
            created_at=now,
            expires_at=now + settings.idempotency_ttl_seconds * 1000,
        )
    )
    db.flush()


def run_idempotent(
    db: Session,
    settings: Settings,
    *,
    owner_id: str,
    scope: str,
    key: str | None,
    request_hash: str,
    fn: Callable[[], tuple[int, dict[str, Any]]],
) -> tuple[int, dict[str, Any]]:
    """Execute ``fn`` at most once per (owner, scope, key); replay stored response.

    Receipt lookup always happens before business state checks. The receipt is
    written in the same transaction as the effect (the caller commits).
    """
    replay = find_idempotent_replay(
        db,
        owner_id=owner_id,
        scope=scope,
        key=key,
        request_hash=request_hash,
    )
    if replay is not None:
        return replay
    status_code, body = fn()
    store_idempotent_result(
        db,
        settings,
        owner_id=owner_id,
        scope=scope,
        key=key,
        request_hash=request_hash,
        status_code=status_code,
        body=body,
    )
    return status_code, body
