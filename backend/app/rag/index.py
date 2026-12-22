"""Hybrid retrieval index: BM25 + cosine vector search + RRF fusion + rule rerank."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .embeddings import Embedder, EmbeddingContractError
from .tokenize import tokenize

_AUTHORITY_BOOST = {"primary": 1.15, "secondary": 1.0, "tertiary": 0.9}


@dataclass
class IndexChunk:
    id: str
    document_id: str
    job_id: str
    title: str
    text: str
    heading: str | None
    locator: str | None
    source_uri: str | None
    authority: str
    revision: str
    chunk_index: int
    content_hash: str
    char_start: int
    char_end: int
    tokens: list[str] = field(default_factory=list)
    embedding: np.ndarray | None = None


@dataclass
class _BM25Stats:
    avgdl: float
    doc_freq: dict[str, int]
    n: int


class RagIndex:
    def __init__(self, version_id: str, chunks: list[IndexChunk], embedder: Embedder) -> None:
        self.version_id = version_id
        self.chunks = chunks
        self.embedder = embedder
        self._stats = self._build_stats()
        self.dimension = 0
        arrays: list[np.ndarray] = []
        for chunk_index, chunk in enumerate(chunks):
            ctx = {
                "version_id": version_id,
                "operation": "build_index",
                "chunk_id": chunk.id,
                "chunk_index": chunk_index,
            }
            if chunk.embedding is None:
                raise EmbeddingContractError(
                    "EMBEDDING_MISSING_VECTOR",
                    f"Index chunk {chunk.id} has no embedding",
                    context=ctx,
                )
            try:
                arr = np.asarray(chunk.embedding, dtype=np.float32)
            except (TypeError, ValueError) as exc:
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_VECTOR",
                    f"Index chunk {chunk.id} embedding is not a valid numeric vector",
                    context=ctx,
                ) from exc
            if arr.ndim != 1 or arr.size == 0:
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_VECTOR",
                    f"Index chunk {chunk.id} embedding must be a non-empty 1-D vector",
                    context={**ctx, "shape": list(arr.shape)},
                )
            if not bool(np.all(np.isfinite(arr))):
                raise EmbeddingContractError(
                    "EMBEDDING_NON_FINITE",
                    f"Index chunk {chunk.id} embedding contains NaN or Inf values",
                    context=ctx,
                )
            if self.dimension == 0:
                self.dimension = int(arr.size)
            elif int(arr.size) != self.dimension:
                raise EmbeddingContractError(
                    "EMBEDDING_BATCH_DIMENSION_MISMATCH",
                    "Index chunks have inconsistent embedding dimensions",
                    context={
                        **ctx,
                        "expected_dim": self.dimension,
                        "actual_dim": int(arr.size),
                    },
                )
            arrays.append(arr)
        if arrays:
            self._matrix = np.vstack(arrays).astype(np.float32)
        else:
            self._matrix = np.zeros((0, self.dimension), dtype=np.float32)

    def _build_stats(self) -> _BM25Stats:
        doc_freq: dict[str, int] = {}
        total = 0
        for c in self.chunks:
            total += len(c.tokens)
            for tok in set(c.tokens):
                doc_freq[tok] = doc_freq.get(tok, 0) + 1
        avgdl = (total / len(self.chunks)) if self.chunks else 0.0
        return _BM25Stats(avgdl=avgdl, doc_freq=doc_freq, n=len(self.chunks))

    # ---- lexical ----
    def _bm25_scores(self, query_tokens: list[str], indices: list[int]) -> list[tuple[int, float]]:
        k1, b = 1.5, 0.75
        n = self._stats.n or 1
        avgdl = self._stats.avgdl or 1.0
        qset = set(query_tokens)
        out: list[tuple[int, float]] = []
        for idx in indices:
            c = self.chunks[idx]
            if not c.tokens:
                continue
            tf: dict[str, int] = {}
            for t in c.tokens:
                tf[t] = tf.get(t, 0) + 1
            score = 0.0
            for qt in qset:
                f = tf.get(qt, 0)
                if not f:
                    continue
                df = self._stats.doc_freq.get(qt, 0)
                idf = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
                score += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * len(c.tokens) / avgdl))
            if score > 0:
                out.append((idx, score))
        out.sort(key=lambda x: x[1], reverse=True)
        return out

    # ---- dense ----
    def _vector_scores(self, query_vector: np.ndarray | None, indices: list[int]) -> list[tuple[int, float]]:
        if query_vector is None:
            return []
        if self._matrix.size == 0:
            return []
        try:
            qvec = np.asarray(query_vector, dtype=np.float32)
        except (TypeError, ValueError) as exc:
            raise EmbeddingContractError(
                "EMBEDDING_QUERY_INVALID",
                "Query embedding is not a valid numeric vector",
                context={"version_id": self.version_id, "operation": "query_search"},
            ) from exc
        if qvec.ndim != 1 or qvec.size == 0:
            raise EmbeddingContractError(
                "EMBEDDING_QUERY_INVALID",
                "Query embedding must be a non-empty 1-D vector",
                context={
                    "version_id": self.version_id,
                    "operation": "query_search",
                    "shape": list(qvec.shape),
                },
            )
        if not bool(np.all(np.isfinite(qvec))):
            raise EmbeddingContractError(
                "EMBEDDING_QUERY_INVALID",
                "Query embedding contains NaN or Inf values",
                context={"version_id": self.version_id, "operation": "query_search"},
            )
        if int(qvec.size) != int(self._matrix.shape[1]):
            raise EmbeddingContractError(
                "EMBEDDING_QUERY_DIMENSION_MISMATCH",
                f"Query embedding dimension {qvec.size} does not match index dimension {self._matrix.shape[1]}",
                context={
                    "version_id": self.version_id,
                    "operation": "query_search",
                    "expected_dim": int(self._matrix.shape[1]),
                    "actual_dim": int(qvec.size),
                },
            )
        sims = self._matrix @ qvec
        out = [(idx, float(sims[idx])) for idx in indices if sims[idx] > 0.0]
        out.sort(key=lambda x: x[1], reverse=True)
        return out

    # ---- fused search ----
    def search(
        self,
        query: str,
        job_id: str,
        top_k: int,
        question_id: str | None = None,
        query_vector: np.ndarray | None = None,
    ) -> list[dict]:
        if not self.chunks:
            return []
        indices = [i for i, c in enumerate(self.chunks) if c.job_id in (job_id, "common")]
        if not indices:
            return []
        q_tokens = tokenize(query)
        bm25 = self._bm25_scores(q_tokens, indices)
        dense = self._vector_scores(query_vector, indices)

        rrf_k = 60.0
        fused: dict[int, float] = {}
        for rank, (idx, _score) in enumerate(bm25):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (rrf_k + rank + 1)
        for rank, (idx, _score) in enumerate(dense):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (rrf_k + rank + 1)

        bm25_map = dict(bm25)
        vec_map = dict(dense)
        ranked: list[tuple[float, int]] = []
        qset = set(q_tokens)
        for idx, base in fused.items():
            c = self.chunks[idx]
            boost = _AUTHORITY_BOOST.get(c.authority, 1.0)
            if question_id and question_id.lower() in (c.text + " " + c.title).lower():
                boost *= 1.25
            c_tokens = set(c.tokens)
            if qset and len(qset & c_tokens) / len(qset) >= 0.5:
                boost *= 1.08
            ranked.append((base * boost, idx))
        ranked.sort(key=lambda x: x[0], reverse=True)

        hits: list[dict] = []
        for score, idx in ranked[:top_k]:
            c = self.chunks[idx]
            excerpt = c.text if len(c.text) <= 420 else c.text[:420].rstrip() + "…"
            hits.append(
                {
                    "evidenceId": c.id,
                    "chunkId": c.id,
                    "documentId": c.document_id,
                    "title": c.title,
                    "locator": c.locator or f"chunk #{c.chunk_index}",
                    "excerpt": excerpt,
                    "quote": excerpt,
                    "source": {
                        "documentId": c.document_id,
                        "title": c.title,
                        "locator": c.locator or f"chunk #{c.chunk_index}",
                        "revision": c.revision,
                        "sourceUri": c.source_uri,
                    },
                    "score": round(score, 6),
                    "vectorScore": round(vec_map.get(idx, 0.0), 6),
                    "bm25Score": round(bm25_map.get(idx, 0.0), 6),
                    "supportType": "supports",
                    "authority": c.authority,
                    "knowledgeVersion": self.version_id,
                    "indexVersion": self.version_id,
                    "contentHash": c.content_hash,
                    "jobId": c.job_id,
                }
            )
        return hits