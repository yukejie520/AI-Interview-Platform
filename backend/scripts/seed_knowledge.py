"""Build (or reactivate) the immutable RAG knowledge version from the active bank.

Run after import_question_bank.py:
    .venv/Scripts/python backend/scripts/seed_knowledge.py

The build uses the four-phase protocol: short read -> Embedding with no DB
session -> short write -> short read verification.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import func, select  # noqa: E402

from app.config import load_settings  # noqa: E402
from app.db import create_engine_for, init_db, make_session_factory, run_in_transaction  # noqa: E402
from app.models import KnowledgeChunk, KnowledgeDocument, KnowledgeVersion  # noqa: E402
from app.rag.service import RagService  # noqa: E402
from app.services.knowledge_seed import seed_knowledge  # noqa: E402
from app.services.question_bank import active_bank_version, import_question_bank  # noqa: E402
from app.services.rubric import seed_rubrics  # noqa: E402


async def _seed() -> dict:
    settings = load_settings()
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        read_factory = make_session_factory(engine)
        write_factory = make_session_factory(engine, write=True)
        rag = RagService(settings)

        def ensure_bank(db):
            seed_rubrics(db)
            if active_bank_version(db) is None:
                import_question_bank(db, settings.question_bank_path)

        # Short write transaction for rubric/bank presence (idempotent).
        run_in_transaction(write_factory, ensure_bank)

        # Four-phase knowledge build: the Embedding await happens in phase B
        # with no Session or database transaction open.
        result = await seed_knowledge(rag, read_factory, write_factory)

        with read_factory() as db:
            ver = db.get(KnowledgeVersion, result["knowledgeVersion"])
            doc_count = db.scalar(
                select(func.count()).select_from(KnowledgeDocument).where(
                    KnowledgeDocument.version_id == result["knowledgeVersion"]
                )
            )
            chunk_count = db.scalar(
                select(func.count()).select_from(KnowledgeChunk).where(
                    KnowledgeChunk.version_id == result["knowledgeVersion"]
                )
            )
            versions = list(
                db.execute(select(KnowledgeVersion).order_by(KnowledgeVersion.created_at)).scalars().all()
            )
            return {
                **result,
                "verifiedDocumentCount": int(doc_count or 0),
                "verifiedChunkCount": int(chunk_count or 0),
                "status": ver.status if ver is not None else None,
                "contentHash": ver.content_hash if ver is not None else None,
                "embeddingDim": ver.embedding_dim if ver is not None else None,
                "chunkerVersion": ver.chunker_version if ver is not None else None,
                "versionCount": len(versions),
                "activeVersions": [v.id for v in versions if v.status == "active"],
                "retiredVersions": [v.id for v in versions if v.status == "retired"],
            }
    finally:
        engine.dispose()


def main() -> int:
    result = asyncio.run(_seed())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
