"""Shared FastAPI dependencies: DB transaction boundary, guest auth and internal auth."""
from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import run_with_busy_retry
from ..errors import AppError
from ..llm import LLMClient
from ..models import Guest
from ..rag.service import RagService
from ..security import require_internal_token, verify_guest_cookie_value
from ..services.interview_service import get_valid_guest


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_rag(request: Request) -> RagService:
    return request.app.state.rag


def get_llm(request: Request) -> LLMClient:
    return request.app.state.llm


def get_db(request: Request) -> Iterator[Session]:
    """Yield a short request-scoped session.

    GET/HEAD/OPTIONS use the deferred read factory (WAL readers never acquire
    the writer lock). State-changing methods use the BEGIN IMMEDIATE write
    factory so read-modify-write business rules stay serializable.
    """
    state = request.app.state
    method = request.method.upper()
    if method in ("GET", "HEAD", "OPTIONS"):
        factory = getattr(state, "read_session_factory", state.session_factory)
    else:
        factory = getattr(state, "write_session_factory", state.session_factory)
    def open_session() -> Session:
        session = factory()
        try:
            # Begin the transaction now so BUSY is retried with a bound before
            # the route handler runs; reads use deferred BEGIN and do not block.
            session.connection()
            return session
        except BaseException:
            session.close()
            raise

    db: Session = run_with_busy_retry(open_session)
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def get_guest(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Guest:
    raw_cookie = request.cookies.get(settings.guest_cookie_name)
    guest_id = verify_guest_cookie_value(raw_cookie, settings.secret_key)
    guest = get_valid_guest(db, guest_id or "")
    if guest is None:
        raise AppError(401, "GUEST_UNAUTHORIZED", "访客凭据无效或已过期，请重新建立访客身份", retryable=False)
    request.state.guest_id = guest.id
    return guest


def require_internal(
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
    settings: Settings = Depends(get_settings),
) -> None:
    require_internal_token(x_internal_token, settings.internal_token)