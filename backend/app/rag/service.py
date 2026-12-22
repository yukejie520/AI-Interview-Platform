"""RAG service: knowledge version building, indexing cache, retrieval records."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..config import Settings
from ..errors import AppError
from ..ids import new_id, now_ms, sha256_json, sha256_text
from ..models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeVersion,
    RetrievalRecord,
)
from .chunker import chunk_text
from .embeddings import (
    Embedder,
    EmbeddingContractError,
    build_embedder,
    validate_embedding_vectors,
)
from .index import IndexChunk, RagIndex

logger = logging.getLogger(__name__)


class RagService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.embedder: Embedder = build_embedder(settings)
        self._cache: dict[str, RagIndex] = {}
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}

    # ---- active version ----
    def active_version(self, db: Session) -> KnowledgeVersion | None:
        return db.execute(
            select(KnowledgeVersion).where(KnowledgeVersion.status == "active").order_by(KnowledgeVersion.activated_at.desc())
        ).scalars().first()

    def get_version(self, db: Session, version_id: str | None) -> KnowledgeVersion | None:
        if version_id:
            return db.get(KnowledgeVersion, version_id)
        return self.active_version(db)

    # ---- embedding integrity helpers ----
    def _provider_context(self, *, operation: str) -> dict[str, Any]:
        return {
            "provider": getattr(self.embedder, "provider", "unknown"),
            "model": getattr(self.embedder, "model", "unknown"),
            "operation": operation,
        }

    def _expected_embedding_dim(self, *, operation: str) -> int:
        configured = int(self.settings.embedding_dim)
        embedder_dim = int(getattr(self.embedder, "dim", 0))
        base = self._provider_context(operation=operation)
        if configured <= 0:
            raise EmbeddingContractError(
                "EMBEDDING_INVALID_DIMENSION",
                "Configured embedding dimension must be positive",
                context={**base, "expected_dim": configured},
            )
        if embedder_dim != configured:
            raise EmbeddingContractError(
                "EMBEDDING_CONFIG_DIMENSION_MISMATCH",
                f"Embedder dimension {embedder_dim} does not match configured embedding_dim {configured}",
                context={**base, "expected_dim": configured, "actual_dim": embedder_dim},
            )
        return configured

    async def _embed_validated(
        self,
        texts: list[str],
        *,
        expected_dim: int,
        operation: str,
    ) -> list[list[float]]:
        raw_vectors = await self.embedder.embed_texts(texts)
        return validate_embedding_vectors(
            raw_vectors,
            expected_count=len(texts),
            expected_dim=expected_dim,
            provider=getattr(self.embedder, "provider", "unknown"),
            model=getattr(self.embedder, "model", "unknown"),
            operation=operation,
        )

    def _validate_existing_version_compatibility(
        self,
        existing: KnowledgeVersion,
        *,
        expected_dim: int | None = None,
        operation: str = "version_reuse",
    ) -> None:
        expected = (
            self._expected_embedding_dim(operation=operation)
            if expected_dim is None
            else int(expected_dim)
        )
        base = {
            **self._provider_context(operation=operation),
            "version_id": existing.id,
            "expected_dim": expected,
        }
        current_provider = getattr(self.embedder, "provider", "unknown")
        current_model = getattr(self.embedder, "model", "unknown")
        if existing.embedding_provider != current_provider:
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_PROVIDER_MISMATCH",
                f"Existing knowledge version {existing.id} was built with provider "
                f"{existing.embedding_provider}, current embedder provider is "
                f"{current_provider}; refusing to reuse it",
                context={
                    **base,
                    "existing_provider": existing.embedding_provider,
                    "current_provider": current_provider,
                    "existing_model": existing.embedding_model,
                    "current_model": current_model,
                },
            )
        if existing.embedding_model != current_model:
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_MODEL_MISMATCH",
                f"Existing knowledge version {existing.id} was built with model "
                f"{existing.embedding_model}, current embedder model is "
                f"{current_model}; refusing to reuse it",
                context={
                    **base,
                    "existing_provider": existing.embedding_provider,
                    "current_provider": current_provider,
                    "existing_model": existing.embedding_model,
                    "current_model": current_model,
                },
            )
        actual_dim = int(existing.embedding_dim)
        if actual_dim != expected:
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_DIMENSION_MISMATCH",
                f"Existing knowledge version {existing.id} has dimension {actual_dim}, "
                f"expected {expected}; refusing to reuse it",
                context={**base, "actual_dim": actual_dim},
            )

    def _validate_index_embedding_identity(
        self,
        version: KnowledgeVersion,
        *,
        operation: str = "load_index",
    ) -> int:
        """Validate persisted version identity against the current Embedder.

        Must run before cache hits and before loading chunks: a cached index
        belongs to a vector space, not merely a dimension.  Failures are
        read-only and never evict the historical version's cache or modify
        persisted rows.
        """
        expected = self._expected_embedding_dim(operation=operation)
        current_provider = getattr(self.embedder, "provider", "unknown")
        current_model = getattr(self.embedder, "model", "unknown")
        base = {
            **self._provider_context(operation=operation),
            "version_id": version.id,
            "expected_dim": expected,
        }
        if version.embedding_provider != current_provider:
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_PROVIDER_MISMATCH",
                f"Knowledge version {version.id} uses provider {version.embedding_provider}, "
                f"current embedder provider is {current_provider}; refusing to load or query",
                context={
                    **base,
                    "existing_provider": version.embedding_provider,
                    "current_provider": current_provider,
                    "existing_model": version.embedding_model,
                    "current_model": current_model,
                    "actual_dim": int(version.embedding_dim),
                },
            )
        if version.embedding_model != current_model:
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_MODEL_MISMATCH",
                f"Knowledge version {version.id} uses model {version.embedding_model}, "
                f"current embedder model is {current_model}; refusing to load or query",
                context={
                    **base,
                    "existing_provider": version.embedding_provider,
                    "current_provider": current_provider,
                    "existing_model": version.embedding_model,
                    "current_model": current_model,
                    "actual_dim": int(version.embedding_dim),
                },
            )
        actual_dim = int(version.embedding_dim)
        if actual_dim != expected:
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_DIMENSION_MISMATCH",
                f"Knowledge version {version.id} has dimension {actual_dim}, "
                f"expected configured/embedder dimension {expected}; refusing to load or query",
                context={**base, "actual_dim": actual_dim},
            )
        return expected

    async def _embed_documents_for_version(
        self,
        normalized: list[dict[str, Any]],
        version_id: str,
        expected_dim: int,
        operation: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        doc_rows: list[dict[str, Any]] = []
        chunk_rows: list[dict[str, Any]] = []
        doc_count = 0
        for doc in normalized:
            doc_id = "kd_" + sha256_text(
                version_id
                + "|"
                + doc["job_id"]
                + "|"
                + doc["title"]
                + "|"
                + doc["content_hash"]
                + "|"
                + doc["revision"]
            )[:16]
            drafts = chunk_text(doc["content"])
            if not drafts:
                continue
            texts = [draft.text for draft in drafts]
            vectors = await self._embed_validated(
                texts,
                expected_dim=expected_dim,
                operation=operation,
            )
            if len(vectors) != len(drafts):
                raise EmbeddingContractError(
                    "EMBEDDING_COUNT_MISMATCH",
                    f"Embedding count mismatch: expected {len(drafts)}, got {len(vectors)}",
                    context={
                        **self._provider_context(operation=operation),
                        "expected_count": len(drafts),
                        "actual_count": len(vectors),
                        "document_id": doc_id,
                    },
                )
            doc_count += 1
            doc_rows.append(
                {
                    "id": doc_id,
                    "version_id": version_id,
                    "job_id": doc["job_id"],
                    "title": doc["title"],
                    "source_type": doc["source_type"],
                    "source_uri": doc.get("source_uri"),
                    "authority": doc["authority"],
                    "revision": doc["revision"],
                    "content_hash": doc["content_hash"],
                    "content": doc["content"],
                    "meta": doc["meta"],
                    "created_at": now_ms(),
                }
            )
            for draft_index, draft in enumerate(drafts):
                vec = vectors[draft_index]
                arr = np.asarray(vec, dtype=np.float32)
                if arr.ndim != 1 or arr.shape[0] != expected_dim:
                    raise EmbeddingContractError(
                        "EMBEDDING_DIMENSION_MISMATCH",
                        f"Embedding vector has invalid shape for chunk {draft_index}",
                        context={
                            **self._provider_context(operation=operation),
                            "expected_dim": expected_dim,
                            "actual_shape": list(arr.shape),
                            "document_id": doc_id,
                            "chunk_index": draft_index,
                        },
                    )
                if not bool(np.all(np.isfinite(arr))):
                    raise EmbeddingContractError(
                        "EMBEDDING_NON_FINITE",
                        f"Embedding vector contains non-finite values for chunk {draft_index}",
                        context={
                            **self._provider_context(operation=operation),
                            "document_id": doc_id,
                            "chunk_index": draft_index,
                        },
                    )
                norm = float(np.linalg.norm(arr))
                if not np.isfinite(norm):
                    raise EmbeddingContractError(
                        "EMBEDDING_NON_FINITE",
                        f"Embedding vector norm is not finite for chunk {draft_index}",
                        context={
                            **self._provider_context(operation=operation),
                            "document_id": doc_id,
                            "chunk_index": draft_index,
                        },
                    )
                if norm > 0:
                    arr = arr / norm
                chunk_id = "kc_" + sha256_text(
                    f"{doc_id}|{draft.index}|{sha256_text(draft.text)}"
                )[:16]
                chunk_rows.append(
                    {
                        "id": chunk_id,
                        "version_id": version_id,
                        "document_id": doc_id,
                        "job_id": doc["job_id"],
                        "chunk_index": draft.index,
                        "text": draft.text,
                        "char_start": draft.char_start,
                        "char_end": draft.char_end,
                        "heading": draft.heading,
                        "token_count": len(draft.text),
                        "content_hash": sha256_text(draft.text),
                        "embedding": arr.astype(np.float32).tobytes(),
                        "embedding_dim": int(arr.shape[0]),
                        "created_at": now_ms(),
                    }
                )
        return doc_rows, chunk_rows, doc_count

    def _invalidate_index_cache(self, version_id: str) -> None:
        with self._lock:
            self._cache.pop(version_id, None)

    # ---- build/ingest ----
    @staticmethod
    def _normalize_version_documents(documents: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str, str]:
        normalized = []
        for doc in documents:
            content = (doc.get("content") or "").strip()
            if not content:
                continue
            normalized.append(
                {
                    "job_id": doc["job_id"],
                    "title": doc["title"],
                    "source_type": doc.get("source_type", "manual"),
                    "source_uri": doc.get("source_uri"),
                    "authority": doc.get("authority", "secondary"),
                    "revision": str(doc.get("revision", "v1")),
                    "content": content,
                    "meta": doc.get("meta") or {},
                    "content_hash": sha256_text(content),
                }
            )
        normalized.sort(key=lambda d: (d["job_id"], d["title"], d["content_hash"]))
        content_hash = sha256_json([(d["job_id"], d["title"], d["content_hash"], d["revision"]) for d in normalized])
        version_id = f"kb-{content_hash[:12]}"
        return normalized, content_hash, version_id

    def prepare_version_build(
        self,
        db: Session,
        documents: list[dict[str, Any]],
        description: str = "",
    ) -> dict[str, Any]:
        """Phase A (read-only): normalize documents and inspect existing versions."""
        normalized, content_hash, version_id = self._normalize_version_documents(documents)
        expected_dim = self._expected_embedding_dim(operation="prepare_version_build")
        existing = db.get(KnowledgeVersion, version_id)
        if existing is not None and existing.status == "active":
            self._validate_existing_version_compatibility(
                existing,
                expected_dim=expected_dim,
                operation="prepare_version_build",
            )
            action = "noop"
        elif existing is not None and existing.status == "retired":
            self._validate_existing_version_compatibility(
                existing,
                expected_dim=expected_dim,
                operation="prepare_version_build",
            )
            action = "reactivate"
        else:
            # Missing, or a stale partial "building" row from an interrupted
            # legacy build: rebuild completely from prepared vectors.
            action = "build"
        return {
            "versionId": version_id,
            "contentHash": content_hash,
            "normalized": normalized,
            "description": description,
            "existing": existing is not None,
            "existingStatus": existing.status if existing is not None else None,
            "action": action,
            "embeddingDim": expected_dim,
        }

    async def compute_version_build(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Phase B (no database transaction): chunk and await Embedding."""
        expected_dim = int(plan.get("embeddingDim") or self._expected_embedding_dim(operation="build_version"))
        result = {
            **plan,
            "documentRows": [],
            "chunkRows": [],
            "docCount": 0,
            "chunkCount": 0,
            "embeddingDim": expected_dim,
            "embedded": False,
        }
        if plan["action"] in ("noop", "reactivate"):
            return result

        version_id = plan["versionId"]
        doc_rows, chunk_rows, doc_count = await self._embed_documents_for_version(
            plan["normalized"],
            version_id,
            expected_dim,
            "build_version",
        )
        result.update(
            {
                "documentRows": doc_rows,
                "chunkRows": chunk_rows,
                "docCount": doc_count,
                "chunkCount": len(chunk_rows),
                "embedded": True,
            }
        )
        return result

    def _validate_prepared_build(
        self,
        prepared: dict[str, Any],
        *,
        version_id: str,
        expected_dim: int,
    ) -> None:
        base = {
            **self._provider_context(operation="persist_version_build"),
            "version_id": version_id,
            "expected_dim": expected_dim,
        }
        prepared_dim = int(prepared.get("embeddingDim", expected_dim))
        if prepared_dim != expected_dim:
            raise EmbeddingContractError(
                "EMBEDDING_DIMENSION_MISMATCH",
                f"Prepared version dimension {prepared_dim} does not match configured {expected_dim}",
                context={**base, "prepared_dim": prepared_dim},
            )
        doc_rows = prepared.get("documentRows") or []
        chunk_rows = prepared.get("chunkRows") or []
        if int(prepared.get("docCount", -1)) != len(doc_rows):
            raise EmbeddingContractError(
                "EMBEDDING_DOCUMENT_COUNT_MISMATCH",
                "Prepared document count does not match document rows",
                context={**base, "declared": prepared.get("docCount"), "actual": len(doc_rows)},
            )
        if int(prepared.get("chunkCount", -1)) != len(chunk_rows):
            raise EmbeddingContractError(
                "EMBEDDING_CHUNK_COUNT_MISMATCH",
                "Prepared chunk count does not match chunk rows",
                context={**base, "declared": prepared.get("chunkCount"), "actual": len(chunk_rows)},
            )
        doc_ids: set[str] = set()
        for index, row in enumerate(doc_rows):
            if row.get("version_id") != version_id:
                raise EmbeddingContractError(
                    "EMBEDDING_VERSION_MISMATCH",
                    "Prepared document row belongs to another version",
                    context={**base, "row_index": index},
                )
            doc_ids.add(str(row.get("id")))
        seen_chunk_ids: set[str] = set()
        for index, row in enumerate(chunk_rows):
            chunk_ctx = {**base, "row_index": index, "chunk_id": row.get("id")}
            if row.get("version_id") != version_id:
                raise EmbeddingContractError(
                    "EMBEDDING_VERSION_MISMATCH",
                    "Prepared chunk row belongs to another version",
                    context=chunk_ctx,
                )
            if str(row.get("document_id")) not in doc_ids:
                raise EmbeddingContractError(
                    "EMBEDDING_ORPHAN_CHUNK",
                    "Prepared chunk references a missing document row",
                    context=chunk_ctx,
                )
            chunk_id = str(row.get("id"))
            if chunk_id in seen_chunk_ids:
                raise EmbeddingContractError(
                    "EMBEDDING_DUPLICATE_CHUNK",
                    "Prepared chunk IDs are not unique",
                    context=chunk_ctx,
                )
            seen_chunk_ids.add(chunk_id)
            if int(row.get("embedding_dim", 0)) != expected_dim:
                raise EmbeddingContractError(
                    "EMBEDDING_DIMENSION_MISMATCH",
                    "Prepared chunk embedding_dim does not match configured dimension",
                    context={
                        **chunk_ctx,
                        "expected_dim": expected_dim,
                        "actual_dim": row.get("embedding_dim"),
                    },
                )
            embedding = row.get("embedding")
            if not isinstance(embedding, (bytes, bytearray)) or len(embedding) != expected_dim * 4:
                raise EmbeddingContractError(
                    "EMBEDDING_BUFFER_LENGTH_MISMATCH",
                    "Prepared chunk embedding buffer has an invalid length",
                    context={
                        **chunk_ctx,
                        "expected_dim": expected_dim,
                        "actual_bytes": len(embedding) if isinstance(embedding, (bytes, bytearray)) else None,
                    },
                )
            arr = np.frombuffer(bytes(embedding), dtype=np.float32)
            if arr.ndim != 1 or arr.size != expected_dim or not bool(np.all(np.isfinite(arr))):
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_VECTOR",
                    "Prepared chunk embedding contains invalid or non-finite values",
                    context=chunk_ctx,
                )

    def persist_version_build(self, db: Session, prepared: dict[str, Any]) -> dict[str, Any]:
        """Phase C write body: atomically save and activate one complete version."""
        version_id = prepared["versionId"]
        expected_dim = self._expected_embedding_dim(operation="persist_version_build")
        self._validate_prepared_build(
            prepared,
            version_id=version_id,
            expected_dim=expected_dim,
        )
        existing = db.get(KnowledgeVersion, version_id)
        if existing is not None and existing.status in ("active", "retired"):
            self._validate_existing_version_compatibility(
                existing,
                expected_dim=expected_dim,
                operation="persist_version_build",
            )
            action = "noop" if existing.status == "active" else "reactivate"
            if existing.status != "active":
                db.execute(
                    update(KnowledgeVersion)
                    .where(KnowledgeVersion.status == "active", KnowledgeVersion.id != version_id)
                    .values(status="retired")
                )
                existing.status = "active"
                existing.activated_at = now_ms()
                db.flush()
                self._invalidate_index_cache(version_id)
            return {"versionId": version_id, "reused": True, "action": action}

        if existing is not None:
            # Stale partial build row: remove it inside this transaction before
            # inserting the complete prepared version. If anything fails the
            # whole transaction rolls back and the old active version remains.
            self._invalidate_index_cache(version_id)
            db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.version_id == version_id))
            db.execute(delete(KnowledgeDocument).where(KnowledgeDocument.version_id == version_id))
            db.execute(delete(KnowledgeVersion).where(KnowledgeVersion.id == version_id))
            db.flush()

        ver = KnowledgeVersion(
            id=version_id,
            status="building",
            description=prepared.get("description", ""),
            embedding_provider=getattr(self.embedder, "provider", "unknown"),
            embedding_model=getattr(self.embedder, "model", "unknown"),
            embedding_dim=expected_dim,
            chunker_version="chunker-v1",
            document_count=prepared["docCount"],
            chunk_count=prepared["chunkCount"],
            content_hash=prepared["contentHash"],
            created_at=now_ms(),
        )
        db.add(ver)
        db.flush()
        for row in prepared["documentRows"]:
            db.add(KnowledgeDocument(**row))
        for row in prepared["chunkRows"]:
            db.add(KnowledgeChunk(**row))
        db.execute(
            update(KnowledgeVersion)
            .where(KnowledgeVersion.status == "active", KnowledgeVersion.id != version_id)
            .values(status="retired")
        )
        ver.status = "active"
        ver.activated_at = now_ms()
        db.flush()
        self._invalidate_index_cache(version_id)
        return {"versionId": version_id, "reused": False, "action": "build"}

    async def build_version_detached(
        self,
        read_session_factory,
        write_session_factory,
        documents: list[dict[str, Any]],
        description: str = "",
    ) -> dict[str, Any]:
        """Four-phase immutable version build with no DB transaction across await.

        Phase A short read -> Phase B no DB + Embedding await -> Phase C short
        write (retried only around the DB transaction, reusing computed
        vectors) -> Phase D short read verification.
        """
        from ..db import run_in_transaction

        with read_session_factory() as db:
            plan = self.prepare_version_build(db, documents, description)
        computed = await self.compute_version_build(plan)
        if computed["action"] == "noop":
            persisted = {"versionId": plan["versionId"], "reused": True, "action": "noop"}
        else:
            persisted = run_in_transaction(
                write_session_factory,
                lambda write_db: self.persist_version_build(write_db, computed),
            )

        def verify(db: Session) -> dict[str, Any]:
            ver = db.get(KnowledgeVersion, plan["versionId"])
            if ver is None:
                raise RuntimeError(f"knowledge version missing after persistence: {plan['versionId']}")
            doc_count = db.scalar(
                select(func.count())
                .select_from(KnowledgeDocument)
                .where(KnowledgeDocument.version_id == ver.id)
            )
            chunk_count = db.scalar(
                select(func.count())
                .select_from(KnowledgeChunk)
                .where(KnowledgeChunk.version_id == ver.id)
            )
            return {
                "versionId": ver.id,
                "knowledgeVersion": ver.id,
                "status": ver.status,
                "documentCount": int(doc_count or 0),
                "chunkCount": int(chunk_count or 0),
                "embeddingProvider": ver.embedding_provider,
                "embeddingModel": ver.embedding_model,
                "embeddingDim": ver.embedding_dim,
                "contentHash": ver.content_hash,
            }

        with read_session_factory() as db:
            info = verify(db)
        info.update(
            {
                "action": persisted["action"],
                "reused": persisted["reused"],
                "embedded": bool(computed.get("embedded")),
            }
        )
        return info

    async def build_version(self, db: Session, documents: list[dict[str, Any]], description: str = "") -> str:
        """Legacy single-Session helper retained for direct callers/tests.

        Production HTTP/worker/startup/script paths use
        :meth:`build_version_detached` so Embedding awaits never hold a DB
        Session or transaction.
        """
        normalized, content_hash, version_id = self._normalize_version_documents(documents)
        expected_dim = self._expected_embedding_dim(operation="build_version")
        existing = db.get(KnowledgeVersion, version_id)
        if existing is not None and existing.status in ("active", "retired"):
            self._validate_existing_version_compatibility(
                existing,
                expected_dim=expected_dim,
                operation="build_version",
            )
            if existing.status == "active":
                return version_id
            db.execute(
                update(KnowledgeVersion)
                .where(KnowledgeVersion.status == "active")
                .values(status="retired")
            )
            existing.status = "active"
            existing.activated_at = now_ms()
            db.flush()
            self._invalidate_index_cache(version_id)
            return version_id

        # Validate and compute every chunk/vector in memory before mutating the
        # caller's session; an invalid embedding leaves no partial DB rows.
        doc_rows, chunk_rows, doc_count = await self._embed_documents_for_version(
            normalized,
            version_id,
            expected_dim,
            "build_version",
        )
        if existing is not None:
            # Stale partial "building" version: remove it inside this
            # transaction before inserting the complete validated version.
            self._invalidate_index_cache(version_id)
            db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.version_id == version_id))
            db.execute(delete(KnowledgeDocument).where(KnowledgeDocument.version_id == version_id))
            db.execute(delete(KnowledgeVersion).where(KnowledgeVersion.id == version_id))
            db.flush()

        ver = KnowledgeVersion(
            id=version_id,
            status="building",
            description=description,
            embedding_provider=getattr(self.embedder, "provider", "unknown"),
            embedding_model=getattr(self.embedder, "model", "unknown"),
            embedding_dim=expected_dim,
            chunker_version="chunker-v1",
            document_count=doc_count,
            chunk_count=len(chunk_rows),
            content_hash=content_hash,
            created_at=now_ms(),
        )
        db.add(ver)
        db.flush()
        for row in doc_rows:
            db.add(KnowledgeDocument(**row))
        for row in chunk_rows:
            db.add(KnowledgeChunk(**row))
        db.execute(
            update(KnowledgeVersion)
            .where(KnowledgeVersion.status == "active")
            .values(status="retired")
        )
        ver.status = "active"
        ver.activated_at = now_ms()
        db.flush()
        self._invalidate_index_cache(version_id)
        return version_id

    # ---- index loading ----
    def get_index(self, db: Session, version_id: str) -> RagIndex:
        version = db.get(KnowledgeVersion, version_id)
        if version is None or version.status not in ("active", "retired"):
            self._invalidate_index_cache(version_id)
            raise EmbeddingContractError(
                "EMBEDDING_VERSION_UNAVAILABLE",
                f"Knowledge version {version_id} is missing or not loadable",
                context={"version_id": version_id, "operation": "load_index"},
            )
        # Vector-space identity check: provider, model and dimension must all
        # match the current Embedder/configuration before cache lookup or DB
        # chunk loading. Failures here are read-only and keep historical rows
        # and any cached index untouched.
        expected_dim = self._validate_index_embedding_identity(version, operation="load_index")
        expected_chunk_count = int(version.chunk_count or 0)
        with self._lock:
            cached = self._cache.get(version_id)
        if cached is not None:
            cache_ok = len(cached.chunks) == expected_chunk_count and (
                not cached.chunks or int(cached.dimension) == expected_dim
            )
            if not cache_ok:
                self._invalidate_index_cache(version_id)
                logger.warning(
                    "RAG index cache rejected version_id=%s cached_dim=%s expected_dim=%s "
                    "cached_chunks=%s expected_chunks=%s",
                    version_id,
                    cached.dimension,
                    expected_dim,
                    len(cached.chunks),
                    expected_chunk_count,
                )
                raise EmbeddingContractError(
                    "EMBEDDING_CACHE_DIMENSION_MISMATCH",
                    f"Cached index for {version_id} does not match persisted version metadata",
                    context={
                        "version_id": version_id,
                        "operation": "load_index",
                        "expected_dim": expected_dim,
                        "cached_dim": int(cached.dimension),
                        "expected_chunk_count": expected_chunk_count,
                        "cached_chunk_count": len(cached.chunks),
                    },
                )
            return cached

        rows = db.execute(
            select(KnowledgeChunk, KnowledgeDocument)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.version_id == version_id)
        ).all()
        if len(rows) != expected_chunk_count:
            self._invalidate_index_cache(version_id)
            raise EmbeddingContractError(
                "EMBEDDING_CHUNK_COUNT_MISMATCH",
                f"Knowledge version {version_id} chunk count does not match persisted metadata",
                context={
                    "version_id": version_id,
                    "operation": "load_index",
                    "expected_chunk_count": expected_chunk_count,
                    "actual_chunk_count": len(rows),
                },
            )
        chunks: list[IndexChunk] = []
        for chunk, doc in rows:
            chunk_ctx = {
                "version_id": version_id,
                "operation": "load_index",
                "chunk_id": chunk.id,
                "expected_dim": expected_dim,
            }
            if not chunk.embedding:
                self._invalidate_index_cache(version_id)
                raise EmbeddingContractError(
                    "EMBEDDING_MISSING_VECTOR",
                    f"Knowledge chunk {chunk.id} has no embedding",
                    context=chunk_ctx,
                )
            if int(chunk.embedding_dim) != expected_dim:
                self._invalidate_index_cache(version_id)
                raise EmbeddingContractError(
                    "EMBEDDING_DIMENSION_MISMATCH",
                    f"Knowledge chunk {chunk.id} embedding_dim does not match version dimension",
                    context={**chunk_ctx, "actual_dim": int(chunk.embedding_dim)},
                )
            if len(chunk.embedding) != expected_dim * 4:
                self._invalidate_index_cache(version_id)
                raise EmbeddingContractError(
                    "EMBEDDING_BUFFER_LENGTH_MISMATCH",
                    f"Knowledge chunk {chunk.id} embedding buffer length is inconsistent",
                    context={**chunk_ctx, "actual_bytes": len(chunk.embedding)},
                )
            emb = np.frombuffer(chunk.embedding, dtype=np.float32)
            if emb.ndim != 1 or emb.size != expected_dim or not bool(np.all(np.isfinite(emb))):
                self._invalidate_index_cache(version_id)
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_VECTOR",
                    f"Knowledge chunk {chunk.id} contains invalid stored embedding values",
                    context=chunk_ctx,
                )
            chunks.append(
                IndexChunk(
                    id=chunk.id,
                    document_id=chunk.document_id,
                    job_id=chunk.job_id,
                    title=doc.title,
                    text=chunk.text,
                    heading=chunk.heading,
                    locator=f"{doc.title} · 片段 {chunk.chunk_index + 1}",
                    source_uri=doc.source_uri,
                    authority=doc.authority,
                    revision=doc.revision,
                    chunk_index=chunk.chunk_index,
                    content_hash=chunk.content_hash,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    tokens=_tokenize_cached(chunk.text),
                    embedding=emb,
                )
            )
        try:
            index = RagIndex(version_id, chunks, self.embedder)
        except EmbeddingContractError:
            self._invalidate_index_cache(version_id)
            raise
        except Exception as exc:
            self._invalidate_index_cache(version_id)
            raise EmbeddingContractError(
                "EMBEDDING_INDEX_BUILD_FAILED",
                f"Failed to build index for knowledge version {version_id}",
                context={"version_id": version_id, "operation": "load_index"},
            ) from exc
        if index.chunks and int(index.dimension) != expected_dim:
            self._invalidate_index_cache(version_id)
            raise EmbeddingContractError(
                "EMBEDDING_DIMENSION_MISMATCH",
                f"Index dimension does not match knowledge version {version_id}",
                context={
                    "version_id": version_id,
                    "operation": "load_index",
                    "expected_dim": expected_dim,
                    "actual_dim": int(index.dimension),
                },
            )
        with self._lock:
            self._cache[version_id] = index
        return index

    # ---- search ----
    def prepare_search(
        self,
        db: Session,
        *,
        job_id: str,
        query: str,
        top_k: int | None = None,
        knowledge_version: str | None = None,
        session_id: str | None = None,
        question_id: str | None = None,
    ) -> dict[str, Any]:
        """Read version/index synchronously inside a short read session.

        The returned plan is DB-independent and safe to use after the session
        closes. Call ``complete_search`` outside any database transaction.
        """
        started = time.perf_counter()
        k = min(max(top_k or self.settings.knowledge_top_k_default, 1), self.settings.knowledge_top_k_max)
        ver = self.get_version(db, knowledge_version)
        if ver is None or ver.status not in ("active", "retired"):
            raise AppError(503, "RETRIEVAL_UNAVAILABLE", "知识检索暂不可用", retryable=True)
        index = self.get_index(db, ver.id)
        return {
            "jobId": job_id,
            "query": query,
            "topK": k,
            "sessionId": session_id,
            "questionId": question_id,
            "knowledgeVersion": ver.id,
            "embeddingProvider": ver.embedding_provider,
            "embeddingModel": ver.embedding_model,
            "embeddingDim": int(ver.embedding_dim),
            "index": index,
            "started": started,
        }

    async def complete_search(self, prepared: dict[str, Any]) -> dict[str, Any]:
        """Run the external embedding await and pure search without any DB session."""
        index: RagIndex = prepared["index"]
        query = prepared["query"]
        qvec: np.ndarray | None = None
        if index.chunks:
            if int(index.dimension) <= 0:
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_DIMENSION",
                    "Knowledge index has no valid embedding dimension",
                    context={
                        **self._provider_context(operation="query_embedding"),
                        "knowledge_version": index.version_id,
                        "actual_dim": int(index.dimension),
                    },
                )
            # Guard against an already-prepared plan being used after the
            # current Embedder provider/model changed (even with same dim).
            current_provider = getattr(self.embedder, "provider", "unknown")
            current_model = getattr(self.embedder, "model", "unknown")
            prepared_provider = prepared.get("embeddingProvider")
            prepared_model = prepared.get("embeddingModel")
            prepared_dim = prepared.get("embeddingDim")
            if prepared_provider is not None and prepared_provider != current_provider:
                exc = EmbeddingContractError(
                    "EMBEDDING_VERSION_PROVIDER_MISMATCH",
                    f"Knowledge version {index.version_id} uses provider {prepared_provider}, "
                    f"current embedder provider is {current_provider}; refusing to query",
                    context={
                        **self._provider_context(operation="query_embedding"),
                        "knowledge_version": index.version_id,
                        "existing_provider": prepared_provider,
                        "current_provider": current_provider,
                    },
                )
                logger.warning(
                    "RAG query embedding rejected code=%s message=%s context=%s",
                    exc.code,
                    exc.message,
                    exc.context,
                )
                raise exc
            if prepared_model is not None and prepared_model != current_model:
                exc = EmbeddingContractError(
                    "EMBEDDING_VERSION_MODEL_MISMATCH",
                    f"Knowledge version {index.version_id} uses model {prepared_model}, "
                    f"current embedder model is {current_model}; refusing to query",
                    context={
                        **self._provider_context(operation="query_embedding"),
                        "knowledge_version": index.version_id,
                        "existing_model": prepared_model,
                        "current_model": current_model,
                    },
                )
                logger.warning(
                    "RAG query embedding rejected code=%s message=%s context=%s",
                    exc.code,
                    exc.message,
                    exc.context,
                )
                raise exc
            if prepared_dim is not None and int(prepared_dim) != int(index.dimension):
                exc = EmbeddingContractError(
                    "EMBEDDING_QUERY_DIMENSION_MISMATCH",
                    f"Prepared version dimension {prepared_dim} does not match index dimension {index.dimension}",
                    context={
                        **self._provider_context(operation="query_embedding"),
                        "knowledge_version": index.version_id,
                        "expected_dim": int(index.dimension),
                        "actual_dim": int(prepared_dim),
                    },
                )
                logger.warning(
                    "RAG query embedding rejected code=%s message=%s context=%s",
                    exc.code,
                    exc.message,
                    exc.context,
                )
                raise exc
            configured_dim = self._expected_embedding_dim(operation="query_embedding")
            if configured_dim != int(index.dimension):
                exc = EmbeddingContractError(
                    "EMBEDDING_QUERY_DIMENSION_MISMATCH",
                    f"Embedder configured dimension {configured_dim} does not match "
                    f"index dimension {index.dimension}",
                    context={
                        **self._provider_context(operation="query_embedding"),
                        "knowledge_version": index.version_id,
                        "expected_dim": int(index.dimension),
                        "actual_dim": configured_dim,
                    },
                )
                logger.warning(
                    "RAG query embedding rejected code=%s message=%s context=%s",
                    exc.code,
                    exc.message,
                    exc.context,
                )
                raise exc
            try:
                raw_vectors = await self.embedder.embed_texts([query])
                vectors = validate_embedding_vectors(
                    raw_vectors,
                    expected_count=1,
                    expected_dim=int(index.dimension),
                    provider=getattr(self.embedder, "provider", "unknown"),
                    model=getattr(self.embedder, "model", "unknown"),
                    operation="query_embedding",
                )
            except EmbeddingContractError as exc:
                logger.warning(
                    "RAG query embedding rejected code=%s message=%s context=%s",
                    exc.code,
                    exc.message,
                    exc.context,
                )
                raise
            qvec = np.asarray(vectors[0], dtype=np.float32)
        hits = index.search(
            query,
            job_id=prepared["jobId"],
            top_k=prepared["topK"],
            question_id=prepared["questionId"],
            query_vector=qvec,
        )
        latency_ms = int((time.perf_counter() - prepared["started"]) * 1000)
        return {"prepared": prepared, "hits": hits, "latencyMs": latency_ms}

    def record_search(self, db: Session, completed: dict[str, Any]) -> dict[str, Any]:
        """Persist a retrieval record inside the caller's short write transaction."""
        prepared = completed["prepared"]
        hits = completed["hits"]
        latency_ms = completed["latencyMs"]
        rec = RetrievalRecord(
            id=new_id("rt"),
            session_id=prepared["sessionId"],
            job_id=prepared["jobId"],
            question_id=prepared["questionId"],
            query=prepared["query"][:2000],
            top_k=prepared["topK"],
            knowledge_version=prepared["knowledgeVersion"],
            filters={"jobId": prepared["jobId"], "questionId": prepared["questionId"]},
            results=hits,
            status="ok" if hits else "empty",
            latency_ms=latency_ms,
            created_at=now_ms(),
        )
        db.add(rec)
        db.flush()
        return {
            "retrievalId": rec.id,
            "knowledgeVersion": prepared["knowledgeVersion"],
            "retrieval": "ok" if hits else "empty",
            "items": hits,
            "latencyMs": latency_ms,
        }

    async def search_detached(
        self,
        read_session_factory,
        write_session_factory,
        *,
        job_id: str,
        query: str,
        top_k: int | None = None,
        knowledge_version: str | None = None,
        session_id: str | None = None,
        question_id: str | None = None,
        executor: Any = None,
    ) -> dict[str, Any]:
        """Full retrieval using short read/write sessions around the embedding await.

        The short read and short write transactions run in a worker thread (or
        explicit executor) so SQLite lock waits never block the async event
        loop; each Session is created, used and closed inside that thread.
        """
        from ..db import run_in_transaction

        def read_phase() -> dict[str, Any]:
            with read_session_factory() as db:
                return self.prepare_search(
                    db,
                    job_id=job_id,
                    query=query,
                    top_k=top_k,
                    knowledge_version=knowledge_version,
                    session_id=session_id,
                    question_id=question_id,
                )

        def write_phase(completed: dict[str, Any]) -> dict[str, Any]:
            return run_in_transaction(
                write_session_factory,
                lambda write_db: self.record_search(write_db, completed),
            )

        try:
            loop = asyncio.get_running_loop()
            prepared = await loop.run_in_executor(executor, read_phase)
            completed = await self.complete_search(prepared)
            return await loop.run_in_executor(executor, write_phase, completed)
        except AppError:
            raise
        except Exception as exc:
            logger.exception("RAG search failed unexpectedly")
            raise AppError(503, "RETRIEVAL_UNAVAILABLE", "知识检索暂不可用", retryable=True) from exc

    async def search(
        self,
        db: Session,
        *,
        job_id: str,
        query: str,
        top_k: int | None = None,
        knowledge_version: str | None = None,
        session_id: str | None = None,
        question_id: str | None = None,
    ) -> dict[str, Any]:
        """Compatibility helper for callers that already own a DB transaction.

        New request/worker paths use ``search_detached`` (short DB scopes around
        the embedding await) so they never hold a transaction while awaiting.
        """
        try:
            prepared = self.prepare_search(
                db,
                job_id=job_id,
                query=query,
                top_k=top_k,
                knowledge_version=knowledge_version,
                session_id=session_id,
                question_id=question_id,
            )
            completed = await self.complete_search(prepared)
            return self.record_search(db, completed)
        except AppError:
            raise
        except Exception as exc:
            logger.exception("RAG search failed unexpectedly")
            raise AppError(503, "RETRIEVAL_UNAVAILABLE", "知识检索暂不可用", retryable=True) from exc

    # ---- evidence re-verification (used by Hallucination Guard) ----
    def refetch_evidence(self, db: Session, chunk_id: str, knowledge_version: str) -> dict[str, Any] | None:
        row = db.execute(
            select(KnowledgeChunk, KnowledgeDocument)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.id == chunk_id, KnowledgeChunk.version_id == knowledge_version)
        ).first()
        if not row:
            return None
        chunk, doc = row
        return {
            "chunkId": chunk.id,
            "documentId": doc.id,
            "jobId": chunk.job_id,
            "title": doc.title,
            "text": chunk.text,
            "contentHash": chunk.content_hash,
            "revision": doc.revision,
            "authority": doc.authority,
            "locator": f"{doc.title} · 片段 {chunk.chunk_index + 1}",
            "knowledgeVersion": chunk.version_id,
        }


_TOKEN_CACHE: dict[str, list[str]] = {}


def _tokenize_cached(text: str) -> list[str]:
    from .tokenize import tokenize

    cached = _TOKEN_CACHE.get(text)
    if cached is None:
        cached = tokenize(text)
        if len(_TOKEN_CACHE) < 20000:
            _TOKEN_CACHE[text] = cached
    return cached