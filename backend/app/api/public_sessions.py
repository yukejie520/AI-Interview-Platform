"""Public guest, interview lifecycle and report routes (G1, S1-S5, R1-R2)."""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.orm import Session

from ..config import Settings
from ..errors import AppError
from ..models import Guest
from ..schemas import EndRequest, ExpectedVersionRequest, GuestCreateRequest, InterviewCreateRequest
from ..security import issue_guest_cookie_value, verify_guest_cookie_value
from ..services.idempotency import make_request_hash, require_idempotency_key, run_idempotent
from ..services.interview_service import (
    create_interview,
    create_or_reuse_guest,
    end_interview,
    get_published_report,
    get_report_status,
    get_snapshot,
    own_session,
    pause_interview,
    resume_interview,
)
from .deps import get_db, get_guest, get_settings

router = APIRouter(prefix="/api/v1", tags=["public"])

from .assessment import install as install_assessment
install_assessment(router)


def _secure_cookie(settings: Settings) -> bool:
    return settings.env not in ("dev", "test")


def _anonymous_partition_key(request: Request, settings: Settings) -> str:
    """Stable anonymous bucket; never depends on the cookie being issued."""
    client = request.client.host if request.client is not None else "unknown"
    user_agent = request.headers.get("user-agent", "")
    language = request.headers.get("accept-language", "")
    material = "\x1f".join((client, user_agent, language))
    return "anon_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]


@router.post("/guests")
def create_guest(
    request: Request,
    response: Response,
    payload: GuestCreateRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    body = payload or GuestCreateRequest()
    key = require_idempotency_key(idempotency_key, settings)
    anonymous_owner = _anonymous_partition_key(request, settings)
    request_hash = make_request_hash(body=body.model_dump())
    limiter = request.app.state.rate_limiter

    def execute_once() -> tuple[int, dict]:
        allowed, retry_after_ms = limiter.check(anonymous_owner)
        if not allowed:
            raise AppError(
                429,
                "GUEST_RATE_LIMITED",
                "创建过于频繁",
                retryable=True,
                retryAfterMs=retry_after_ms,
                headers={"Retry-After": str(max(1, (retry_after_ms + 999) // 1000))},
            )
        raw_cookie = request.cookies.get(settings.guest_cookie_name)
        existing_id = verify_guest_cookie_value(raw_cookie, settings.secret_key)
        guest = create_or_reuse_guest(
            db,
            settings,
            existing_guest_id=existing_id,
            reuse=bool(body.reuse),
        )
        return 200, {"guestId": guest.id, "expiresAt": guest.expires_at}

    status, result = run_idempotent(
        db,
        settings,
        owner_id=anonymous_owner,
        scope="POST:/api/v1/guests",
        key=key,
        request_hash=request_hash,
        fn=execute_once,
    )
    cookie_value = issue_guest_cookie_value(str(result["guestId"]), settings.secret_key)
    response.set_cookie(
        key=settings.guest_cookie_name,
        value=cookie_value,
        max_age=settings.guest_ttl_seconds,
        httponly=True,
        secure=_secure_cookie(settings),
        samesite="lax",
        path="/",
    )
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/interviews")
def create_new_interview(
    payload: InterviewCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if settings.env != "test":
        raise AppError(409, "INTERVIEW_CONSENT_REQUIRED", "请从面试准备页开始，并先确认本场模型用途。", retryable=False)
    key = require_idempotency_key(idempotency_key, settings)
    request_hash = make_request_hash(body=payload.model_dump())
    status, body = run_idempotent(
        db,
        settings,
        owner_id=guest.id,
        scope="POST:/api/v1/interviews",
        key=key,
        request_hash=request_hash,
        fn=lambda: (201, create_interview(db, settings, guest_id=guest.id, job_id=payload.jobId)),
    )
    response.status_code = status
    return body


@router.get("/interviews")
def history(
    response: Response,
    limit: int = Query(default=10, ge=1, le=30),
    offset: int = Query(default=0, ge=0, le=1000000),
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
):
    from ..services.interview_history import list_finished
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return list_finished(db, guest.id, limit, offset)


@router.get("/interviews/{session_id}")
def read_interview(
    session_id: str,
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    return get_snapshot(db, guest.id, session_id, settings)


@router.post("/interviews/{session_id}/pause")
def pause(
    session_id: str,
    payload: ExpectedVersionRequest,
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
        scope="POST:/api/v1/interviews/{sessionId}/pause",
        key=key,
        request_hash=request_hash,
        fn=lambda: (200, pause_interview(db, guest.id, session_id, payload.expectedVersion)),
    )
    response.status_code = status
    return body


@router.post("/interviews/{session_id}/resume")
def resume(
    session_id: str,
    payload: ExpectedVersionRequest,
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
        scope="POST:/api/v1/interviews/{sessionId}/resume",
        key=key,
        request_hash=request_hash,
        fn=lambda: (200, resume_interview(db, guest.id, session_id, payload.expectedVersion)),
    )
    response.status_code = status
    return body


@router.post("/interviews/{session_id}/end")
def end(
    session_id: str,
    payload: EndRequest,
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
        scope="POST:/api/v1/interviews/{sessionId}/end",
        key=key,
        request_hash=request_hash,
        fn=lambda: (
            200,
            end_interview(
                db,
                settings,
                guest_id=guest.id,
                session_id=session_id,
                expected_version=payload.expectedVersion,
                reason=payload.reason,
            ),
        ),
    )
    response.status_code = status
    return body


@router.get("/interviews/{session_id}/report/status")
def report_status(
    session_id: str,
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
):
    body = get_report_status(db, guest.id, session_id)
    return body


@router.get("/interviews/{session_id}/reports/{report_id}")
def published_report(
    session_id: str,
    report_id: str,
    response: Response,
    guest: Guest = Depends(get_guest),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return get_published_report(db, guest.id, session_id, report_id)