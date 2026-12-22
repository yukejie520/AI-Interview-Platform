"""Build the versioned RAG knowledge base from the official question bank."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Question
from ..rag.service import RagService
from .question_bank import active_bank_version

_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def _first_source_uri(refs: str) -> str | None:
    match = _URL_RE.search(refs or "")
    if not match:
        return None
    return match.group(0).rstrip("，。；;、)）]】")


def _question_document(q: Question) -> dict[str, Any]:
    title = f"{q.id} · {q.knowledge_module or q.type_label} · {q.question[:80]}"
    content = "\n".join(
        [
            f"【题号】{q.id}",
            f"【岗位】{q.job_label} ({q.job_id})",
            f"【题型】{q.type_label} ({q.question_type})",
            f"【难度】{q.difficulty}",
            f"【知识模块】{q.knowledge_module}",
            "",
            "【面试问题】",
            q.question,
            "",
            "【参考答案／思路】",
            q.reference_answer,
            "",
            "【评分要点】",
            q.scoring_points,
            "",
            "【追问方向】",
            q.follow_up_hints,
            "",
            "【资料来源】",
            q.source_refs,
        ]
    ).strip()
    return {
        "job_id": q.job_id,
        "title": title[:300],
        "source_type": "question_bank",
        "source_uri": _first_source_uri(q.source_refs),
        "authority": "secondary",
        "revision": "bank-v1",
        "content": content,
        "meta": {
            "questionId": q.id,
            "questionType": q.question_type,
            "difficulty": q.difficulty,
            "knowledgeModule": q.knowledge_module,
            "isCore": bool(q.is_core),
            "bankVersion": q.bank_version,
            "sourceRefs": q.source_refs,
        },
    }


def build_question_bank_documents(db: Session, bank_version: str | None = None) -> tuple[list[dict[str, Any]], str]:
    if bank_version is None:
        bank = active_bank_version(db)
        if bank is None:
            raise RuntimeError("question bank is not imported")
        bank_version = bank.id
    rows = list(
        db.execute(
            select(Question)
            .where(Question.bank_version == bank_version)
            .order_by(Question.job_id, Question.id)
        ).scalars().all()
    )
    docs = [_question_document(q) for q in rows if (q.question or "").strip()]
    return docs, bank_version


async def seed_knowledge(
    rag: RagService,
    read_session_factory,
    write_session_factory,
    *,
    bank_version: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Build/reactivate the knowledge version using the four-phase protocol.

    Phase A reads the active question bank in a short read transaction; the
    returned documents are detached JSON-safe values. Phase B (chunking and
    Embedding) runs with no Session at all; Phase C persists in a short write
    transaction; Phase D re-reads and verifies the persisted version.
    """
    with read_session_factory() as db:
        docs, used_bank = build_question_bank_documents(db, bank_version)
    if not docs:
        raise RuntimeError("question bank contains no indexable questions")
    desc = description or f"Official ZHIMIAN question bank {used_bank}"
    built = await rag.build_version_detached(
        read_session_factory,
        write_session_factory,
        docs,
        description=desc,
    )
    return {
        "knowledgeVersion": built["versionId"],
        "questionBankVersion": used_bank,
        "documentCount": built["documentCount"],
        "chunkCount": built["chunkCount"],
        "embeddingProvider": built["embeddingProvider"],
        "embeddingModel": built["embeddingModel"],
    }