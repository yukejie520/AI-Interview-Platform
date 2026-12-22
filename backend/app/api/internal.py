"""Service-to-service Agent and RAG endpoints (I1-I3)."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..errors import AppError
from ..models import InterviewSession, Message
from ..schemas import DecisionRequest, KnowledgeSearchRequest
from ..services.interview_service import compute_elapsed_ms, message_to_dict
from ..services.question_bank import JOB_LABELS
from .deps import get_db, get_rag, get_settings, require_internal

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal"],
    dependencies=[Depends(require_internal)],
)


@router.get("/interviews/{session_id}/context")
def get_context(
    session_id: str,
    version: int = Query(...),
    throughSeq: int = Query(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    session = db.get(InterviewSession, session_id)
    if session is None:
        raise AppError(404, "SESSION_NOT_FOUND", "会话不存在或不可访问", retryable=False)
    if version != session.version or throughSeq != session.last_seq:
        raise AppError(
            409,
            "CONTEXT_STALE",
            "会话已更新，放弃旧任务",
            retryable=False,
            currentVersion=session.version,
        )
    rows = list(
        db.execute(
            select(Message)
            .where(Message.session_id == session.id, Message.seq <= throughSeq)
            .order_by(Message.seq)
        ).scalars().all()
    )
    remaining_ms = max(0, settings.interview_total_ms - compute_elapsed_ms(session))
    return {
        "sessionId": session.id,
        "version": session.version,
        "jobId": session.job_id,
        "currentQuestionId": session.current_question_id,
        "turn": session.turn,
        "history": [message_to_dict(m) for m in rows],
        "summary": "",
        "mainIndex": session.current_main_index,
        "followUpsUsed": session.follow_ups_used,
        "remainingMs": remaining_ms,
        "questionBankVersion": session.question_bank_version,
        "rubricVersion": session.rubric_version,
    }


@router.post("/interviews/{session_id}/decisions")
async def submit_decision(
    session_id: str,
    payload: DecisionRequest,
    request: Request,
):
    return await request.app.state.decision_service.process_internal_decision(session_id, payload)


def _project_knowledge_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for item in items:
        source = item.get("source") if isinstance(item.get("source"), dict) else {}
        projected.append(
            {
                "evidenceId": item.get("evidenceId"),
                "excerpt": item.get("excerpt"),
                "source": {
                    "documentId": source.get("documentId"),
                    "title": source.get("title"),
                    "locator": source.get("locator"),
                    "revision": source.get("revision"),
                },
                "score": item.get("score"),
            }
        )
    return projected


@router.post("/knowledge/search")
async def search_knowledge(
    payload: KnowledgeSearchRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    rag=Depends(get_rag),
):
    # Validation order is contract-significant. Validation uses a short read
    # session; external Embedding is awaited only after that session closes.
    if payload.jobId not in JOB_LABELS:
        raise AppError(422, "UNKNOWN_JOB", "不支持该岗位", retryable=False)
    top_k = payload.topK if payload.topK is not None else settings.knowledge_top_k_default
    if top_k < 1 or top_k > settings.knowledge_top_k_max:
        raise AppError(422, "INVALID_TOP_K", "topK 超出允许范围", retryable=False)
    state = request.app.state
    read_factory = getattr(state, "read_session_factory", state.session_factory)
    write_factory = getattr(state, "write_session_factory", state.session_factory)
    executor = getattr(state, "db_executor", None)
    if payload.sessionId is not None:
        def validate_session_scope() -> None:
            with read_factory() as db:
                session = db.get(InterviewSession, payload.sessionId)
                if session is None:
                    raise AppError(404, "SESSION_NOT_FOUND", "会话不存在或不可访问", retryable=False)
                if session.job_id != payload.jobId:
                    raise AppError(409, "JOB_MISMATCH", "岗位与会话不一致", retryable=False)

        await asyncio.get_running_loop().run_in_executor(executor, validate_session_scope)

    result = await rag.search_detached(
        read_factory,
        write_factory,
        job_id=payload.jobId,
        query=payload.query,
        top_k=top_k,
        knowledge_version=payload.knowledgeVersion,
        session_id=payload.sessionId,
        question_id=payload.questionId,
        executor=executor,
    )
    return {
        "knowledgeVersion": result.get("knowledgeVersion"),
        "retrieval": result.get("retrieval", "ok"),
        "items": _project_knowledge_items(result.get("items") or []),
    }
