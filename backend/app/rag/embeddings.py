"""Embedding providers with a strict shared output contract.

``local`` is a deterministic hashing embedder (TF-weighted feature hashing) that
works fully offline. ``openai_compat`` calls any OpenAI-compatible /embeddings
endpoint (OpenAI, DeepSeek-compatible gateways, Qwen, etc.).

Both providers return ``list[list[float]]`` validated by
:func:`validate_embedding_vectors`: exact input/output count, non-empty 1-D
numeric vectors, finite values (no NaN/Inf), one consistent batch dimension, and
an exact match against the configured expected dimension.  ``embedding_dim`` is
authoritative for both providers; OpenAI responses never mutate it.
"""
from __future__ import annotations

import hashlib
import math
import numbers
from typing import Any, Protocol

import httpx
import numpy as np

from ..config import Settings
from .tokenize import tokenize


class EmbeddingContractError(RuntimeError):
    """Raised when an Embedder violates the vector integrity contract.

    ``code`` is a stable machine-readable identifier and ``context`` contains
    non-secret diagnostics (provider/model/operation/counts/dimensions).  API
    keys and request headers must never be placed in the error or context.
    """

    def __init__(self, code: str, message: str, *, context: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.context = context or {}


def _base_context(provider: str, model: str, operation: str) -> dict[str, Any]:
    return {"provider": provider, "model": model, "operation": operation}


def validate_embedding_vectors(
    vectors: Any,
    *,
    expected_count: int,
    expected_dim: int,
    provider: str,
    model: str,
    operation: str,
) -> list[list[float]]:
    """Validate an Embedding provider output and return normalized float lists.

    Rules:
    - output is a list/tuple with exactly ``expected_count`` vectors;
    - every vector is a non-empty one-dimensional list/tuple of finite numbers
      (bool, strings, objects, nested containers are rejected);
    - all vectors in the batch have one consistent dimension;
    - that dimension equals ``expected_dim``.

    Legitimate all-zero vectors are allowed: the local hash embedder produces
    them for inputs with no hashable tokens and existing retrieval behavior
    depends on them.  Empty vectors (dimension 0) are rejected.
    """
    base = _base_context(provider, model, operation)
    if expected_count < 0:
        raise ValueError("expected_count must be >= 0")
    if expected_dim <= 0:
        raise EmbeddingContractError(
            "EMBEDDING_INVALID_DIMENSION",
            "Expected embedding dimension must be a positive integer",
            context={**base, "expected_dim": expected_dim},
        )
    if not isinstance(vectors, (list, tuple)):
        raise EmbeddingContractError(
            "EMBEDDING_INVALID_RESPONSE",
            "Embedding output must be a list or tuple of vectors",
            context={**base, "actual_type": type(vectors).__name__},
        )
    if len(vectors) != expected_count:
        raise EmbeddingContractError(
            "EMBEDDING_COUNT_MISMATCH",
            f"Embedding count mismatch: expected {expected_count}, got {len(vectors)}",
            context={
                **base,
                "expected_count": expected_count,
                "actual_count": len(vectors),
            },
        )

    normalized: list[list[float]] = []
    dimensions: list[int] = []
    for vector_index, vector in enumerate(vectors):
        ctx = {
            **base,
            "vector_index": vector_index,
            "expected_count": expected_count,
            "expected_dim": expected_dim,
        }
        if isinstance(vector, (str, bytes, bytearray, dict)) or not isinstance(vector, (list, tuple)):
            raise EmbeddingContractError(
                "EMBEDDING_INVALID_VECTOR",
                f"Embedding vector at index {vector_index} must be a 1-D list or tuple",
                context={**ctx, "actual_type": type(vector).__name__},
            )
        if len(vector) == 0:
            raise EmbeddingContractError(
                "EMBEDDING_EMPTY_VECTOR",
                f"Embedding vector at index {vector_index} is empty",
                context=ctx,
            )
        dimensions.append(len(vector))
        row: list[float] = []
        for element_index, value in enumerate(vector):
            element_ctx = {**ctx, "element_index": element_index}
            if isinstance(value, bool) or not isinstance(
                value, (numbers.Real, np.floating, np.integer)
            ):
                raise EmbeddingContractError(
                    "EMBEDDING_NON_NUMERIC",
                    f"Embedding vector {vector_index} element {element_index} is not numeric",
                    context={**element_ctx, "actual_type": type(value).__name__},
                )
            number = float(value)
            if math.isnan(number):
                raise EmbeddingContractError(
                    "EMBEDDING_NAN",
                    f"Embedding vector {vector_index} element {element_index} is NaN",
                    context=element_ctx,
                )
            if math.isinf(number):
                code = "EMBEDDING_POSITIVE_INF" if number > 0 else "EMBEDDING_NEGATIVE_INF"
                raise EmbeddingContractError(
                    code,
                    f"Embedding vector {vector_index} element {element_index} is infinite",
                    context=element_ctx,
                )
            row.append(number)
        normalized.append(row)

    if not dimensions:
        return normalized

    if len(set(dimensions)) != 1:
        raise EmbeddingContractError(
            "EMBEDDING_BATCH_DIMENSION_MISMATCH",
            "Embedding vectors in the same batch have inconsistent dimensions",
            context={
                **base,
                "expected_dim": expected_dim,
                "dimensions": dimensions,
            },
        )
    actual_dim = dimensions[0]
    if actual_dim != expected_dim:
        raise EmbeddingContractError(
            "EMBEDDING_DIMENSION_MISMATCH",
            f"Embedding dimension mismatch: expected {expected_dim}, got {actual_dim}",
            context={
                **base,
                "expected_dim": expected_dim,
                "actual_dim": actual_dim,
            },
        )
    return normalized


class Embedder(Protocol):
    provider: str
    model: str
    dim: int

    async def embed_texts(self, texts: list[str]) -> list[list[float]]: ...


class LocalHashEmbedder:
    """Feature hashing over tokens with sublinear TF and L2 normalisation."""

    provider = "local"

    def __init__(self, dim: int = 384, model: str = "zhimian-hash-v1") -> None:
        if int(dim) <= 0:
            raise ValueError("embedding dimension must be positive")
        self.dim = int(dim)
        self.model = model

    def _embed_one(self, text: str) -> list[float]:
        vec = np.zeros(self.dim, dtype=np.float32)
        counts: dict[str, int] = {}
        for tok in tokenize(text):
            counts[tok] = counts.get(tok, 0) + 1
        for tok, tf in counts.items():
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vec[idx] += sign * (1.0 + math.log(tf))
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec.tolist()

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        raw = [self._embed_one(t) for t in texts]
        return validate_embedding_vectors(
            raw,
            expected_count=len(texts),
            expected_dim=self.dim,
            provider=self.provider,
            model=self.model,
            operation="embed_texts",
        )


class OpenAICompatEmbedder:
    provider = "openai_compat"

    def __init__(self, settings: Settings) -> None:
        if int(settings.embedding_dim) <= 0:
            raise ValueError("embedding dimension must be positive")
        self.api_base = (settings.embedding_api_base or settings.llm_api_base).rstrip("/")
        self.api_key = settings.embedding_api_key or settings.llm_api_key
        self.model = settings.embedding_model
        # embedding_dim is the authoritative configured contract for both
        # providers; an API response must never silently rewrite it.
        self.dim = int(settings.embedding_dim)
        self.timeout = 30.0

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not self.api_key:
            raise RuntimeError("embedding api key is not configured")
        base = _base_context(self.provider, self.model, "embed_texts")
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.api_base}/embeddings",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model, "input": texts},
            )
            resp.raise_for_status()
        try:
            payload = resp.json()
        except Exception as exc:
            raise EmbeddingContractError(
                "EMBEDDING_INVALID_RESPONSE",
                "Embedding response is not valid JSON",
                context=base,
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise EmbeddingContractError(
                "EMBEDDING_INVALID_RESPONSE",
                "Embedding response must contain a data list",
                context={**base, "payload_type": type(payload).__name__},
            )
        data = payload["data"]
        if len(data) != len(texts):
            raise EmbeddingContractError(
                "EMBEDDING_COUNT_MISMATCH",
                f"Embedding count mismatch: expected {len(texts)}, got {len(data)}",
                context={
                    **base,
                    "expected_count": len(texts),
                    "actual_count": len(data),
                },
            )

        ordered: list[Any] = [None] * len(texts)
        seen_indices: set[int] = set()
        for item in data:
            if not isinstance(item, dict):
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_RESPONSE",
                    "Embedding response item must be an object",
                    context={**base, "item_type": type(item).__name__},
                )
            index = item.get("index")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= len(texts)
                or index in seen_indices
            ):
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_INDEX",
                    "Embedding response has a missing, duplicate, or out-of-range index",
                    context={
                        **base,
                        "expected_count": len(texts),
                        "actual_index": index if isinstance(index, int) and not isinstance(index, bool) else None,
                    },
                )
            if "embedding" not in item:
                raise EmbeddingContractError(
                    "EMBEDDING_INVALID_RESPONSE",
                    "Embedding response item is missing the embedding field",
                    context={**base, "vector_index": index},
                )
            seen_indices.add(index)
            ordered[index] = item["embedding"]
        if len(seen_indices) != len(texts):
            raise EmbeddingContractError(
                "EMBEDDING_COUNT_MISMATCH",
                "Embedding response indexes do not cover every input text",
                context={
                    **base,
                    "expected_count": len(texts),
                    "actual_count": len(seen_indices),
                },
            )
        return validate_embedding_vectors(
            ordered,
            expected_count=len(texts),
            expected_dim=self.dim,
            provider=self.provider,
            model=self.model,
            operation="embed_texts",
        )


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "openai_compat":
        return OpenAICompatEmbedder(settings)
    return LocalHashEmbedder(dim=settings.embedding_dim)
