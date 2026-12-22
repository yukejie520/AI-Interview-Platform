"""FastAPI application factory for 知面 ZHIMIAN.

Importing this module must not touch the filesystem or database. All resource
initialisation happens inside the ASGI lifespan; pure ASGI middleware preserves
streaming SSE responses and guarantees a request id on every response.
"""
from __future__ import annotations

import asyncio
import json
import math
import threading
import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.engine import make_url
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .api import internal, public_interactions, public_sessions
from .config import Settings, load_settings
from .db import create_engine_for, init_db, make_session_factory, session_scope
from .errors import AppError, error_body
from .ids import new_id, now_ms
from .llm import LLMClient
from .rag.service import RagService
from .security import SlidingWindowRateLimiter
from .services.decision_service import DecisionService
from .services.knowledge_seed import seed_knowledge
from .services.question_bank import active_bank_version, import_question_bank
from .services.rubric import seed_rubrics
from .services.sse_polling import SsePollingPool
from .worker import HeartbeatPoolShutdownError, TaskWorker

logger = logging.getLogger(__name__)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PUBLIC_PREFIX = "/api/v1"
_CORS_ALLOW_METHODS = "GET, POST, OPTIONS"
_CORS_ALLOW_HEADERS = "Content-Type, Idempotency-Key, X-Request-Id, Last-Event-ID, Accept"
_CORS_EXPOSE_HEADERS = "X-Request-Id"


def _header_value(scope: Scope, name: bytes) -> str | None:
    target = name.lower()
    for key, value in scope.get("headers", []):
        if key.lower() == target:
            return value.decode("latin-1")
    return None


def request_id_from_scope(scope: Scope) -> str:
    state = scope.get("state")
    if isinstance(state, dict):
        value = state.get("request_id")
        if isinstance(value, str) and value:
            return value
    return "req_unknown"


async def _send_json(
    send: Send,
    status_code: int,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    raw_headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
    ]
    if isinstance(headers, dict):
        items: list[tuple[str, str]] = list(headers.items())
    elif headers:
        items = list(headers)
    else:
        items = []
    for key, value in items:
        raw_headers.append((key.lower().encode("latin-1"), str(value).encode("latin-1")))
    await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})


class RequestIdMiddleware:
    """Outermost HTTP middleware: validate/create X-Request-Id and guard 500s."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied = _header_value(scope, b"x-request-id")
        request_id = supplied if supplied and _REQUEST_ID_RE.fullmatch(supplied) else new_id("req")
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = request_id

        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                raw_headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-request-id"
                ]
                raw_headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception(
                "Unhandled request error request_id=%s method=%s path=%s",
                request_id,
                scope.get("method", ""),
                scope.get("path", ""),
            )
            if response_started:
                raise
            await send_with_request_id(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            body = json.dumps(
                error_body("INTERNAL_ERROR", "服务器内部错误", request_id, retryable=False),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            await send({"type": "http.response.body", "body": body})


class PublicOriginCorsMiddleware:
    """Origin enforcement and CORS for public routes only (not /internal/*)."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.allowed_origins = set(settings.allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if path != _PUBLIC_PREFIX and not path.startswith(_PUBLIC_PREFIX + "/"):
            await self.app(scope, receive, send)
            return

        origin = _header_value(scope, b"origin")
        if not origin:
            await self.app(scope, receive, send)
            return

        allowed = origin in self.allowed_origins
        if not allowed:
            if self.settings.enforce_origin_check:
                request_id = request_id_from_scope(scope)
                await _send_json(
                    send,
                    403,
                    error_body("ORIGIN_FORBIDDEN", "请求来源不在允许列表中", request_id, retryable=False),
                )
            else:
                await self.app(scope, receive, send)
            return

        cors_headers = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Expose-Headers": _CORS_EXPOSE_HEADERS,
        }
        method = str(scope.get("method") or "GET").upper()
        if method == "OPTIONS":
            headers = {
                **cors_headers,
                "Access-Control-Allow-Methods": _CORS_ALLOW_METHODS,
                "Access-Control-Allow-Headers": _CORS_ALLOW_HEADERS,
                "Access-Control-Max-Age": "600",
                "Vary": "Origin, Access-Control-Request-Method, Access-Control-Request-Headers",
            }
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in raw_headers}
                for key, value in cors_headers.items():
                    raw = key.lower().encode("latin-1")
                    if raw not in present:
                        raw_headers.append((raw, value.encode("latin-1")))
                # Merge Vary without dropping existing values.
                vary_raw = b"vary"
                existing_vary = next((v.decode("latin-1") for k, v in raw_headers if k.lower() == vary_raw), "")
                vary_tokens = [part.strip() for part in existing_vary.split(",") if part.strip()]
                if "Origin" not in vary_tokens:
                    vary_tokens.append("Origin")
                raw_headers = [(k, v) for k, v in raw_headers if k.lower() != vary_raw]
                raw_headers.append((vary_raw, ", ".join(vary_tokens).encode("latin-1")))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)


def _validation_details(exc: RequestValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for item in exc.errors():
        loc = item.get("loc")
        details.append(
            {
                "loc": list(loc) if isinstance(loc, (tuple, list)) else [str(loc)],
                "msg": str(item.get("msg") or "参数无效"),
                "type": str(item.get("type") or "value_error"),
            }
        )
    return details


def _http_error_payload(exc: StarletteHTTPException, request_id: str) -> dict[str, Any]:
    detail: Any = exc.detail
    if isinstance(detail, dict):
        code = str(detail.get("code") or f"HTTP_{exc.status_code}")
        message = str(detail.get("message") or detail.get("detail") or "请求失败")
        retryable = bool(detail.get("retryable", False))
        preserved_request_id = detail.get("requestId")
        response_request_id = str(preserved_request_id or request_id)
        extras = {
            k: v
            for k, v in detail.items()
            if k not in {"code", "message", "requestId", "retryable"} and v is not None
        }
        return error_body(code, message, response_request_id, retryable=retryable, **extras)

    if exc.status_code == 404:
        code, message = "NOT_FOUND", "请求的资源不存在"
    elif exc.status_code == 405:
        code, message = "METHOD_NOT_ALLOWED", "请求方法不允许"
    elif exc.status_code == 401:
        code, message = "UNAUTHORIZED", "未授权"
    elif exc.status_code == 403:
        code, message = "FORBIDDEN", "禁止访问"
    elif exc.status_code >= 500:
        code, message = "HTTP_SERVER_ERROR", "服务暂时不可用"
    else:
        code, message = f"HTTP_{exc.status_code}", str(detail or "请求失败")
    return error_body(code, message, request_id, retryable=exc.status_code >= 500)


def _ensure_runtime_directories(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        db_path = Path(url.database)
        db_path.parent.mkdir(parents=True, exist_ok=True)


def _request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    return str(value) if value else new_id("req")


def _join_database_pools(state, can_dispose: bool):
    """Both joins start immediately. The last finisher owns disposal, even if
    the ASGI loop has exited. Future completion means actual thread exit."""
    finished = Future()
    lock = threading.Lock()
    pending = {"sse", "db"}
    failures = []
    def join(name, shutdown):
        try:
            shutdown()
        except BaseException as exc:
            with lock:
                failures.append(exc)
        with lock:
            pending.remove(name)
            if pending:
                return
        try:
            if failures:
                raise failures[0]
            if can_dispose:
                state.engine.dispose()
                state.shutdown_state = "CLOSED"
            else:
                state.shutdown_state = "DRAINED_ENGINE_RETAINED"
            finished.set_result(None)
        except BaseException as exc:
            state.shutdown_state = "FAILED_ENGINE_RETAINED"
            logger.exception("Database executor cleanup failed")
            finished.set_exception(exc)

    operations = {"sse": state.sse_poller.join,
                  "db": lambda: state.db_executor.shutdown(wait=True, cancel_futures=True)}
    state.shutdown_join = finished
    state.shutdown_threads = [
        threading.Thread(target=join, args=(name, operation), name=f"zhimian-close-{name}")
        for name, operation in operations.items()
    ]
    for thread in state.shutdown_threads:
        thread.start()
    return finished


async def _shutdown_database_resources(state, budget: float) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + budget
    state.sse_poller.begin_shutdown()
    state.worker.heartbeat_pool.begin_shutdown()
    state.shutdown_state = "STOPPING_PRODUCERS"
    allow_dispose = True

    async def drain():
        safe = False
        try:
            await state.worker.stop()
            await state.worker.heartbeat_pool.aclose(max(0.0, end - loop.time()))
            safe = True
        finally:
            state.shutdown_state = "JOINING_EXECUTORS"
            actual_completion = _join_database_pools(state, safe and allow_dispose)
            try:
                await asyncio.shield(asyncio.wrap_future(actual_completion))
            finally:
                # Future resolution can wake this loop before its publishing
                # helper has returned. Do not report drain completion until
                # both retained join threads have also exited.
                while any(thread.is_alive() for thread in state.shutdown_threads):
                    await asyncio.sleep(.001)

    task = state.shutdown_task = asyncio.create_task(drain(), name="zhimian-db-cleanup")
    def observe(done):
        if not done.cancelled() and (exc := done.exception()) is not None:
            logger.error("Shutdown cleanup failed: %s", exc)
    task.add_done_callback(observe)
    done, _ = await asyncio.wait({task}, timeout=max(0.0, end - loop.time()))
    if done:
        task.result()
        return
    # Fail closed if producers have not established safe quiescence by deadline.
    # Preserve the heartbeat pool's error contract (and manual disposal policy).
    stopping_producers = state.shutdown_state == "STOPPING_PRODUCERS"
    if stopping_producers:
        allow_dispose = False
    error = HeartbeatPoolShutdownError if stopping_producers else TimeoutError
    message = f"shutdown deadline expired: {state.shutdown_state}; cleanup retained, not cancelled"
    logger.error(message)
    raise error(message)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    budget = cfg.worker_heartbeat_shutdown_timeout_seconds
    if not math.isfinite(budget) or budget <= 0:
        raise ValueError("shutdown budget must be finite and positive")
    engine = create_engine_for(cfg)
    read_session_factory = make_session_factory(engine)
    write_session_factory = make_session_factory(engine, write=True)
    # Legacy alias: direct scripts/tests use short write sessions; HTTP GET
    # routes and SSE polling use read_session_factory explicitly.
    session_factory = write_session_factory
    llm = LLMClient(cfg)
    rag = RagService(cfg)
    rate_limiter = SlidingWindowRateLimiter(cfg.guest_rate_limit_per_minute)
    db_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="zhimian-db")
    decision_service = DecisionService(cfg, write_session_factory, llm, executor=db_executor)
    worker = TaskWorker(
        cfg,
        write_session_factory,
        rag,
        llm,
        decision_service,
        read_session_factory=read_session_factory,
        executor=db_executor,
    )
    sse_poller = SsePollingPool(
        max_workers=cfg.sse_poll_max_workers,
        queue_max=cfg.sse_poll_queue_max,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        _ensure_runtime_directories(cfg)
        init_db(engine)

        with session_scope(session_factory) as db:
            seed_rubrics(db)

        with session_scope(session_factory) as db:
            if active_bank_version(db) is None:
                try:
                    import_question_bank(db, cfg.question_bank_path)
                except Exception:
                    db.rollback()
                    logger.warning(
                        "Question bank import failed; starting in degraded mode path=%s",
                        cfg.question_bank_path,
                        exc_info=True,
                    )

        # P2-3: quick read check, then four-phase seed with no Session held
        # across the Embedding await (phase B happens outside all transactions).
        with read_session_factory() as db:
            needs_knowledge_seed = rag.active_version(db) is None
        if needs_knowledge_seed:
            try:
                await seed_knowledge(rag, read_session_factory, write_session_factory)
            except Exception:
                logger.warning("Knowledge base seed failed; RAG starts empty", exc_info=True)

        try:
            if cfg.worker_enabled:
                await worker.start()
            yield
        finally:
            await _shutdown_database_resources(application.state, budget)

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        lifespan=lifespan,
        docs_url="/docs" if cfg.env != "prod" else None,
        redoc_url="/redoc" if cfg.env != "prod" else None,
        openapi_url="/openapi.json" if cfg.env != "prod" else None,
    )
    application.state.settings = cfg
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.read_session_factory = read_session_factory
    application.state.write_session_factory = write_session_factory
    application.state.db_executor = db_executor
    application.state.sse_poller = sse_poller
    application.state.llm = llm
    application.state.rag = rag
    application.state.rate_limiter = rate_limiter
    application.state.decision_service = decision_service
    application.state.worker = worker

    @application.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.payload(_request_id(request)),
            headers=exc.headers or None,
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_body(
                "VALIDATION_ERROR",
                "请求参数校验失败",
                _request_id(request),
                retryable=False,
                details=_validation_details(exc),
            ),
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_http_error_payload(exc, _request_id(request)),
            headers=exc.headers or None,
        )

    @application.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        rid = _request_id(request)
        logger.exception("Unhandled exception request_id=%s path=%s", rid, request.url.path)
        return JSONResponse(
            status_code=500,
            content=error_body("INTERNAL_ERROR", "服务器内部错误", rid, retryable=False),
        )

    @application.get("/healthz", include_in_schema=True, tags=["ops"])
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "zhimian-backend",
            "version": cfg.app_version,
            "time": now_ms(),
        }

    application.include_router(public_sessions.router)
    application.include_router(public_interactions.router)
    application.include_router(internal.router)

    # add_middleware inserts at the front; therefore RequestId is added last
    # and becomes the outermost middleware around Origin/CORS and routing.
    application.add_middleware(PublicOriginCorsMiddleware, settings=cfg)
    application.add_middleware(RequestIdMiddleware)
    return application


app = create_app()
