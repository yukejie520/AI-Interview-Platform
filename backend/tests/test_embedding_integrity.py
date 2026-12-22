"""P2-2 Embedding vector integrity regressions.

All tests use temporary SQLite databases, deterministic fake embedders or a
fake httpx AsyncClient; no real LLM/Embedding/ASR service is called.
"""
from __future__ import annotations

import contextlib
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import numpy as np
import pytest
from sqlalchemy import func, select

from app.config import Settings
from app.db import create_engine_for, init_db, make_session_factory
from app.errors import AppError
from app.models import KnowledgeChunk, KnowledgeDocument, KnowledgeVersion
from app.rag import embeddings as embeddings_module
from app.rag.embeddings import (
    EmbeddingContractError,
    LocalHashEmbedder,
    OpenAICompatEmbedder,
    validate_embedding_vectors,
)
from app.rag.index import IndexChunk, RagIndex
from app.rag.service import RagService

DIM = 4


def _docs(title: str = "测试文档", content: str | None = None, *, revision: str = "r1") -> list[dict[str, Any]]:
    return [
        {
            "job_id": "java-backend",
            "title": title,
            "source_type": "manual",
            "authority": "secondary",
            "revision": revision,
            "content": content
            or "HashMap 的底层结构、扩容条件、并发取舍与验证方式。这是一段足够长的知识文档内容。",
        }
    ]


@contextlib.contextmanager
def _rag_env(tmp_path: Path, *, dim: int = DIM, name: str = "embedding.sqlite3") -> Iterator[tuple[Any, ...]]:
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{(tmp_path / name).as_posix()}",
        data_dir=tmp_path,
        question_bank_path=tmp_path / "unused.xlsx",
        worker_enabled=False,
        embedding_provider="local",
        embedding_dim=dim,
    )
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        read_factory = make_session_factory(engine)
        write_factory = make_session_factory(engine, write=True)
        rag = RagService(settings)
        yield settings, engine, read_factory, write_factory, rag
    finally:
        engine.dispose()


async def _build_valid(rag: RagService, read_factory, write_factory, docs: list[dict[str, Any]]) -> dict[str, Any]:
    return await rag.build_version_detached(read_factory, write_factory, docs, description="test")


async def _plan(rag: RagService, read_factory, *, query: str = "HashMap 扩容") -> dict[str, Any]:
    with read_factory() as db:
        return rag.prepare_search(db, job_id="java-backend", query=query, top_k=2)


def _chunk(chunk_id: str, embedding: Any, job_id: str = "java-backend") -> IndexChunk:
    return IndexChunk(
        id=chunk_id,
        document_id="doc1",
        job_id=job_id,
        title="测试文档",
        text="HashMap 测试片段",
        heading=None,
        locator="测试文档 · 片段 1",
        source_uri=None,
        authority="secondary",
        revision="r1",
        chunk_index=0,
        content_hash="hash",
        char_start=0,
        char_end=4,
        tokens=["hashmap"],
        embedding=embedding,
    )


# ---------------------------------------------------------------------------
# Required tests 1-10: vector count / value / dimension contract
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_normal_embedding_count_and_dimension():
    embedder = LocalHashEmbedder(dim=DIM)
    vectors = await embedder.embed_texts(["HashMap", "ConcurrentHashMap"])
    assert len(vectors) == 2
    assert all(isinstance(v, list) and len(v) == DIM for v in vectors)
    assert all(math.isfinite(x) for v in vectors for x in v)
    # A valid all-zero vector from an input with no hashable tokens is legal.
    zero = await embedder.embed_texts(["!!!"])
    assert len(zero) == 1 and len(zero[0]) == DIM
    assert all(x == 0.0 for x in zero[0])


def test_embedding_too_few_vectors_rejected():
    with pytest.raises(EmbeddingContractError) as exc_info:
        validate_embedding_vectors(
            [[1.0, 0.0, 0.0, 0.0]],
            expected_count=2,
            expected_dim=DIM,
            provider="test",
            model="fake",
            operation="embed_texts",
        )
    err = exc_info.value
    assert err.code == "EMBEDDING_COUNT_MISMATCH"
    assert err.context["expected_count"] == 2
    assert err.context["actual_count"] == 1


def test_embedding_too_many_vectors_rejected():
    with pytest.raises(EmbeddingContractError) as exc_info:
        validate_embedding_vectors(
            [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]],
            expected_count=2,
            expected_dim=DIM,
            provider="test",
            model="fake",
            operation="embed_texts",
        )
    assert exc_info.value.code == "EMBEDDING_COUNT_MISMATCH"
    assert exc_info.value.context["actual_count"] == 3


def test_embedding_empty_vector_rejected():
    with pytest.raises(EmbeddingContractError) as exc_info:
        validate_embedding_vectors(
            [[]],
            expected_count=1,
            expected_dim=DIM,
            provider="test",
            model="fake",
            operation="embed_texts",
        )
    assert exc_info.value.code == "EMBEDDING_EMPTY_VECTOR"


@pytest.mark.parametrize(
    ("bad_value", "expected_code"),
    [
        (float("nan"), "EMBEDDING_NAN"),
        (float("inf"), "EMBEDDING_POSITIVE_INF"),
        (float("-inf"), "EMBEDDING_NEGATIVE_INF"),
        ("not-a-number", "EMBEDDING_NON_NUMERIC"),
        (None, "EMBEDDING_NON_NUMERIC"),
        (True, "EMBEDDING_NON_NUMERIC"),
        ({"x": 1}, "EMBEDDING_NON_NUMERIC"),
    ],
)
def test_embedding_invalid_values_rejected(bad_value: Any, expected_code: str):
    with pytest.raises(EmbeddingContractError) as exc_info:
        validate_embedding_vectors(
            [[1.0, bad_value, 0.0, 0.0]],
            expected_count=1,
            expected_dim=DIM,
            provider="test",
            model="fake",
            operation="embed_texts",
        )
    err = exc_info.value
    assert err.code == expected_code
    assert err.context["vector_index"] == 0
    assert err.context["element_index"] == 1
    assert "api_key" not in err.context and "Authorization" not in str(err)


def test_embedding_batch_dimension_mismatch_rejected():
    with pytest.raises(EmbeddingContractError) as exc_info:
        validate_embedding_vectors(
            [[1.0, 2.0, 3.0, 4.0], [1.0, 2.0, 3.0]],
            expected_count=2,
            expected_dim=DIM,
            provider="test",
            model="fake",
            operation="embed_texts",
        )
    err = exc_info.value
    assert err.code == "EMBEDDING_BATCH_DIMENSION_MISMATCH"
    assert err.context["dimensions"] == [4, 3]


def test_embedding_configured_dimension_mismatch_rejected():
    with pytest.raises(EmbeddingContractError) as exc_info:
        validate_embedding_vectors(
            [[1.0, 2.0, 3.0]],
            expected_count=1,
            expected_dim=DIM,
            provider="test",
            model="fake",
            operation="embed_texts",
        )
    err = exc_info.value
    assert err.code == "EMBEDDING_DIMENSION_MISMATCH"
    assert err.context["expected_dim"] == DIM
    assert err.context["actual_dim"] == 3


# ---------------------------------------------------------------------------
# Service construction / query validation (tests 11-15)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_query_embedding_zero_vectors_rejected(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        built = await _build_valid(rag, read_f, write_f, _docs())
        plan = await _plan(rag, read_f)

        async def zero_vectors(texts):
            assert texts == ["HashMap 扩容"]
            return []

        monkeypatch.setattr(rag.embedder, "embed_texts", zero_vectors)
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag.complete_search(plan)
        err = exc_info.value
        assert err.code == "EMBEDDING_COUNT_MISMATCH"
        assert err.context["operation"] == "query_embedding"
        assert err.context["expected_count"] == 1
        assert err.context["actual_count"] == 0
        assert built["versionId"] == plan["knowledgeVersion"]


@pytest.mark.asyncio
async def test_query_embedding_multiple_vectors_rejected(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        await _build_valid(rag, read_f, write_f, _docs())
        plan = await _plan(rag, read_f)

        async def two_vectors(texts):
            del texts
            return [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]

        monkeypatch.setattr(rag.embedder, "embed_texts", two_vectors)
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag.complete_search(plan)
        assert exc_info.value.code == "EMBEDDING_COUNT_MISMATCH"
        assert exc_info.value.context["actual_count"] == 2


@pytest.mark.asyncio
async def test_query_embedding_dimension_mismatch_with_index_rejected(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        await _build_valid(rag, read_f, write_f, _docs())
        plan = await _plan(rag, read_f)

        async def wrong_dim_query(texts):
            del texts
            return [[1.0, 0.0, 0.0]]

        monkeypatch.setattr(rag.embedder, "embed_texts", wrong_dim_query)
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag.complete_search(plan)
        err = exc_info.value
        assert err.code == "EMBEDDING_DIMENSION_MISMATCH"
        assert err.context["operation"] == "query_embedding"
        assert err.context["expected_dim"] == DIM
        assert err.context["actual_dim"] == 3

        # Direct index matrix calculation also fails explicitly, never silently
        # treating a dimension mismatch as an empty/zero result.
        with pytest.raises(EmbeddingContractError) as direct_exc:
            plan["index"]._vector_scores(np.asarray([1.0, 0.0, 0.0], dtype=np.float32), [0])
        assert direct_exc.value.code == "EMBEDDING_QUERY_DIMENSION_MISMATCH"

        # search_detached converts validation failure to the existing 503
        # error contract after logging the explicit contract error.
        with pytest.raises(AppError) as app_exc:
            await rag.search_detached(
                read_f,
                write_f,
                job_id="java-backend",
                query="HashMap 扩容",
                top_k=2,
                knowledge_version=plan["knowledgeVersion"],
            )
        assert app_exc.value.code == "RETRIEVAL_UNAVAILABLE"
        assert app_exc.value.status_code == 503


@pytest.mark.asyncio
async def test_index_build_rejects_invalid_embedding_vector():
    embedder = LocalHashEmbedder(dim=DIM)
    with pytest.raises(EmbeddingContractError) as exc_info:
        RagIndex(
            "kb-invalid",
            [_chunk("kc_nan", np.asarray([1.0, float("nan"), 0.0, 0.0], dtype=np.float32))],
            embedder,
        )
    assert exc_info.value.code == "EMBEDDING_NON_FINITE"
    assert exc_info.value.context["chunk_id"] == "kc_nan"

    with pytest.raises(EmbeddingContractError) as mixed_dim_exc:
        RagIndex(
            "kb-mixed",
            [
                _chunk("kc_1", np.asarray([1.0, 0.0, 0.0, 0.0], dtype=np.float32)),
                _chunk("kc_2", np.asarray([1.0, 0.0, 0.0], dtype=np.float32)),
            ],
            embedder,
        )
    assert mixed_dim_exc.value.code == "EMBEDDING_BATCH_DIMENSION_MISMATCH"


@pytest.mark.asyncio
async def test_failed_build_preserves_previous_active_version(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        old = await _build_valid(rag, read_f, write_f, _docs(title="旧版本", revision="old"))
        old_id = old["versionId"]
        with read_f() as db:
            old_chunks = int(
                db.scalar(
                    select(func.count())
                    .select_from(KnowledgeChunk)
                    .where(KnowledgeChunk.version_id == old_id)
                )
                or 0
            )
            old_docs = int(
                db.scalar(
                    select(func.count())
                    .select_from(KnowledgeDocument)
                    .where(KnowledgeDocument.version_id == old_id)
                )
                or 0
            )

        new_docs = _docs(title="新版本", content="新文档内容：HashMap 红黑树优化与扩容边界。", revision="new")

        async def bad_embed(texts):
            del texts
            return []  # zero vectors: always a count mismatch for non-empty chunks

        monkeypatch.setattr(rag.embedder, "embed_texts", bad_embed)
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag.build_version_detached(read_f, write_f, new_docs, description="bad")
        assert exc_info.value.code in {"EMBEDDING_COUNT_MISMATCH", "EMBEDDING_BATCH_DIMENSION_MISMATCH"}
        new_id = rag._normalize_version_documents(new_docs)[2]
        with read_f() as db:
            active = rag.active_version(db)
            assert active is not None and active.id == old_id and active.status == "active"
            assert db.get(KnowledgeVersion, new_id) is None
            assert list(
                db.execute(select(KnowledgeDocument).where(KnowledgeDocument.version_id == new_id)).scalars()
            ) == []
            assert list(
                db.execute(select(KnowledgeChunk).where(KnowledgeChunk.version_id == new_id)).scalars()
            ) == []
            assert int(
                db.scalar(
                    select(func.count())
                    .select_from(KnowledgeChunk)
                    .where(KnowledgeChunk.version_id == old_id)
                )
                or 0
            ) == old_chunks
            assert int(
                db.scalar(
                    select(func.count())
                    .select_from(KnowledgeDocument)
                    .where(KnowledgeDocument.version_id == old_id)
                )
                or 0
            ) == old_docs


@pytest.mark.asyncio
async def test_failed_version_does_not_pollute_index_cache(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        old = await _build_valid(rag, read_f, write_f, _docs(title="缓存旧版本", revision="old"))
        old_id = old["versionId"]
        old_plan = await _plan(rag, read_f)
        old_index = old_plan["index"]
        assert rag._cache.get(old_id) is old_index

        new_docs = _docs(title="失败缓存版本", content="失败版本不得污染已有索引缓存。", revision="bad")
        new_id = rag._normalize_version_documents(new_docs)[2]

        async def invalid_values(texts):
            del texts
            return [[float("nan"), 0.0, 0.0, 0.0]]

        monkeypatch.setattr(rag.embedder, "embed_texts", invalid_values)
        with pytest.raises(EmbeddingContractError):
            await rag.build_version_detached(read_f, write_f, new_docs, description="bad cache")
        assert new_id not in rag._cache
        assert rag._cache[old_id] is old_index
        assert rag._cache[old_id].dimension == DIM

        # Even attempting to load a missing/failed version must not create a
        # cache entry or return a stale object.
        with read_f() as db:
            with pytest.raises(EmbeddingContractError) as exc_info:
                rag.get_index(db, new_id)
            assert exc_info.value.code == "EMBEDDING_VERSION_UNAVAILABLE"
        assert new_id not in rag._cache
        assert rag._cache[old_id] is old_index


@pytest.mark.asyncio
async def test_legacy_build_version_invalid_embedding_leaves_no_partial_rows(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        docs = _docs(title="旧路径失败", revision="legacy-bad")
        version_id = rag._normalize_version_documents(docs)[2]

        async def invalid_values(texts):
            del texts
            return [[1.0, float("inf"), 0.0, 0.0]]

        monkeypatch.setattr(rag.embedder, "embed_texts", invalid_values)
        session = write_f()
        try:
            with pytest.raises(EmbeddingContractError):
                await rag.build_version(session, docs, description="legacy")
            session.rollback()
        finally:
            session.close()
        with read_f() as db:
            assert rag.active_version(db) is None
            assert db.get(KnowledgeVersion, version_id) is None
            assert list(
                db.execute(select(KnowledgeDocument).where(KnowledgeDocument.version_id == version_id)).scalars()
            ) == []
            assert list(
                db.execute(select(KnowledgeChunk).where(KnowledgeChunk.version_id == version_id)).scalars()
            ) == []


# ---------------------------------------------------------------------------
# Required test 17: normal local hash embedder + search regression
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_local_hash_embedder_regression(tmp_path):
    with _rag_env(tmp_path) as (settings, _engine, read_f, write_f, rag):
        assert isinstance(rag.embedder, LocalHashEmbedder)
        assert rag.embedder.dim == settings.embedding_dim == DIM
        built = await _build_valid(rag, read_f, write_f, _docs())
        assert built["status"] == "active" and built["embedded"] is True
        plan = await _plan(rag, read_f, query="HashMap 扩容")
        completed = await rag.complete_search(plan)
        assert completed["hits"]
        assert all("vectorScore" in hit and "bm25Score" in hit for hit in completed["hits"])
        # Existing empty-query contract: local zero vector is legal and yields
        # no hits rather than a vector-integrity failure.
        empty_plan = await _plan(rag, read_f, query="!!!")
        empty_completed = await rag.complete_search(empty_plan)
        assert empty_completed["hits"] == []


# ---------------------------------------------------------------------------
# Required test 18 + extra OpenAI-compatible simulated responses
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self.payload


class _FakeAsyncClient:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.requests: list[dict[str, Any]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url: str, **kwargs: Any):
        self.requests.append({"url": url, **kwargs})
        return _FakeResponse(self.payload)


def _openai_settings(dim: int = DIM) -> Settings:
    return Settings(
        env="test",
        embedding_provider="openai_compat",
        embedding_api_key="test-key-not-real",
        embedding_api_base="https://example.invalid/v1",
        embedding_model="fake-embedding-model",
        embedding_dim=dim,
        llm_provider="local",
        llm_api_key="",
    )


@pytest.mark.asyncio
async def test_openai_compat_embedder_simulated_normal_response_regression(monkeypatch):
    embedder = OpenAICompatEmbedder(_openai_settings())
    fake = _FakeAsyncClient(
        {
            "data": [
                {"index": 1, "embedding": [0.0, 1.0, 0.0, 0.0]},
                {"index": 0, "embedding": [1.0, 0.0, 0.0, 0.0]},
            ]
        }
    )
    monkeypatch.setattr(embeddings_module, "httpx", SimpleNamespace(AsyncClient=lambda **_: fake))
    vectors = await embedder.embed_texts(["first text", "second text"])
    assert vectors == [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]
    assert embedder.dim == DIM
    assert fake.requests and fake.requests[0]["json"]["model"] == "fake-embedding-model"
    assert fake.requests[0]["json"]["input"] == ["first text", "second text"]


@pytest.mark.asyncio
async def test_openai_compat_response_dimension_and_structure_rejected(monkeypatch):
    settings3 = _openai_settings(dim=DIM)
    embedder = OpenAICompatEmbedder(settings3)
    fake = _FakeAsyncClient({"data": [{"index": 0, "embedding": [1.0, 2.0, 3.0]}]})
    monkeypatch.setattr(embeddings_module, "httpx", SimpleNamespace(AsyncClient=lambda **_: fake))
    with pytest.raises(EmbeddingContractError) as dim_exc:
        await embedder.embed_texts(["one"])
    assert dim_exc.value.code == "EMBEDDING_DIMENSION_MISMATCH"
    assert embedder.dim == DIM  # response never mutates configured dimension

    # Missing data list, duplicate/invalid index, and missing embedding field.
    bad_payloads = [
        ({"unexpected": []}, "EMBEDDING_INVALID_RESPONSE"),
        ({"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0, 0.0]}, {"index": 0, "embedding": [0.0, 1.0, 0.0, 0.0]}]}, "EMBEDDING_INVALID_INDEX"),
        ({"data": [{"index": 0}, {"index": 1, "embedding": [1.0, 0.0, 0.0, 0.0]}]}, "EMBEDDING_INVALID_RESPONSE"),
    ]
    for payload, expected_code in bad_payloads:
        fake.payload = payload
        with pytest.raises(EmbeddingContractError) as exc_info:
            await embedder.embed_texts(["one", "two"])
        assert exc_info.value.code == expected_code


# ---------------------------------------------------------------------------
# Extra: historical version dimension mismatch / cache consistency
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_historical_version_dimension_mismatch_refuses_reuse_and_preserves_old(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    old_settings = Settings(
        env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        data_dir=tmp_path,
        embedding_provider="local",
        embedding_dim=3,
    )
    old_engine = create_engine_for(old_settings)
    try:
        init_db(old_engine)
        read_f = make_session_factory(old_engine)
        write_f = make_session_factory(old_engine, write=True)
        old_rag = RagService(old_settings)
        old = await _build_valid(old_rag, read_f, write_f, _docs(title="历史维度", revision="dim3"))
        old_id = old["versionId"]
        assert old["embeddingDim"] == 3

        new_settings = Settings(
            env="test",
            database_url=f"sqlite:///{db_path.as_posix()}",
            data_dir=tmp_path,
            embedding_provider="local",
            embedding_dim=4,
        )
        new_rag = RagService(new_settings)
        with pytest.raises(EmbeddingContractError) as exc_info:
            await new_rag.build_version_detached(read_f, write_f, _docs(title="历史维度", revision="dim3"), description="new dim")
        assert exc_info.value.code == "EMBEDDING_VERSION_DIMENSION_MISMATCH"
        with read_f() as db:
            active = new_rag.active_version(db)
            assert active is not None and active.id == old_id and active.status == "active"
            assert active.embedding_dim == 3
            assert db.get(KnowledgeVersion, old_id).status == "active"
    finally:
        old_engine.dispose()


@pytest.mark.asyncio
async def test_configured_embedding_dimension_mismatch_with_embedder_rejected(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        calls = {"n": 0}

        async def should_not_be_called(texts):
            calls["n"] += 1
            return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

        monkeypatch.setattr(rag.embedder, "embed_texts", should_not_be_called)
        rag.settings.embedding_dim = DIM + 1
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag.build_version_detached(read_f, write_f, _docs(), description="config mismatch")
        err = exc_info.value
        assert err.code == "EMBEDDING_CONFIG_DIMENSION_MISMATCH"
        assert err.context["expected_dim"] == DIM + 1
        assert err.context["actual_dim"] == DIM
        assert calls["n"] == 0
        with read_f() as db:
            assert rag.active_version(db) is None


@pytest.mark.asyncio
async def test_historical_version_model_mismatch_refuses_reuse(tmp_path):
    db_path = tmp_path / "model-history.sqlite3"
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        data_dir=tmp_path,
        embedding_provider="local",
        embedding_dim=DIM,
    )
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        read_f = make_session_factory(engine)
        write_f = make_session_factory(engine, write=True)
        rag_old = RagService(settings)
        old = await _build_valid(rag_old, read_f, write_f, _docs(title="历史模型", revision="model-old"))
        old_id = old["versionId"]
        rag_new = RagService(settings)
        rag_new.embedder.model = "different-embedding-model"
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag_new.build_version_detached(read_f, write_f, _docs(title="历史模型", revision="model-old"), description="new model")
        assert exc_info.value.code == "EMBEDDING_VERSION_MODEL_MISMATCH"
        with read_f() as db:
            active = rag_new.active_version(db)
            assert active is not None and active.id == old_id and active.status == "active"
            assert active.embedding_model == rag_old.embedder.model
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_cached_index_metadata_mismatch_is_evicted_and_rejected(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        built = await _build_valid(rag, read_f, write_f, _docs(title="缓存校验", revision="cache"))
        version_id = built["versionId"]
        plan = await _plan(rag, read_f)
        cached = plan["index"]
        # Simulate stale cache entry with incompatible dimension metadata.
        cached.dimension = DIM + 1
        with pytest.raises(EmbeddingContractError) as exc_info:
            with read_f() as db:
                rag.get_index(db, version_id)
        assert exc_info.value.code == "EMBEDDING_CACHE_DIMENSION_MISMATCH"
        assert version_id not in rag._cache
        # A subsequent load rebuilds a valid index instead of returning stale
        # cache; no corruption remains.
        plan2 = await _plan(rag, read_f)
        assert plan2["index"].dimension == DIM
        assert rag._cache[version_id].dimension == DIM


@pytest.mark.asyncio
async def test_query_dimension_precheck_rejects_before_external_call(tmp_path, monkeypatch):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        await _build_valid(rag, read_f, write_f, _docs())
        plan = await _plan(rag, read_f)
        calls = {"n": 0}

        async def should_not_be_called(texts):
            calls["n"] += 1
            return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

        # Change the configured/embedder dimension after the index was built:
        # query must fail closed before matrix math / external embed call.
        rag.settings.embedding_dim = DIM + 2
        rag.embedder.dim = DIM + 2
        monkeypatch.setattr(rag.embedder, "embed_texts", should_not_be_called)
        with pytest.raises(EmbeddingContractError) as exc_info:
            await rag.complete_search(plan)
        assert exc_info.value.code == "EMBEDDING_QUERY_DIMENSION_MISMATCH"
        assert calls["n"] == 0


# ---------------------------------------------------------------------------
# P2-2-R1: get_index must validate historical provider/model identity
# ---------------------------------------------------------------------------

def _version_snapshot(db, version_id: str) -> tuple[Any, ...]:
    ver = db.get(KnowledgeVersion, version_id)
    docs = list(
        db.execute(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.version_id == version_id)
            .order_by(KnowledgeDocument.id)
        ).scalars()
    )
    chunks = list(
        db.execute(
            select(KnowledgeChunk)
            .where(KnowledgeChunk.version_id == version_id)
            .order_by(KnowledgeChunk.id)
        ).scalars()
    )
    return (
        ver.status if ver is not None else None,
        ver.embedding_provider if ver is not None else None,
        ver.embedding_model if ver is not None else None,
        ver.embedding_dim if ver is not None else None,
        len(docs),
        [(doc.id, doc.content_hash) for doc in docs],
        len(chunks),
        [(chunk.id, chunk.embedding_dim, chunk.content_hash, len(chunk.embedding)) for chunk in chunks],
    )


@pytest.mark.asyncio
async def test_get_index_rejects_historical_provider_mismatch_preserves_cache_and_records(tmp_path):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        built = await _build_valid(rag, read_f, write_f, _docs(title="Provider 历史", revision="provider"))
        version_id = built["versionId"]
        plan = await _plan(rag, read_f)
        assert plan["index"].dimension == DIM
        cached = rag._cache[version_id]
        with read_f() as db:
            before = _version_snapshot(db, version_id)

        original_provider = rag.embedder.provider
        rag.embedder.provider = "different-provider"
        try:
            with read_f() as db:
                with pytest.raises(EmbeddingContractError) as exc_info:
                    rag.get_index(db, version_id)
            assert exc_info.value.code == "EMBEDDING_VERSION_PROVIDER_MISMATCH"
            with read_f() as db:
                with pytest.raises(EmbeddingContractError) as prepare_exc:
                    rag.prepare_search(db, job_id="java-backend", query="HashMap 扩容", top_k=2)
            assert prepare_exc.value.code == "EMBEDDING_VERSION_PROVIDER_MISMATCH"
            # Failure must be read-only: cache object and DB rows preserved.
            assert rag._cache[version_id] is cached
            with read_f() as db:
                assert _version_snapshot(db, version_id) == before
        finally:
            rag.embedder.provider = original_provider

        restored_plan = await _plan(rag, read_f)
        assert restored_plan["index"] is cached
        completed = await rag.complete_search(restored_plan)
        assert completed["hits"]


@pytest.mark.asyncio
async def test_get_index_rejects_historical_model_mismatch_without_cache(tmp_path):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        built = await _build_valid(rag, read_f, write_f, _docs(title="Model 历史无缓存", revision="model-nocache"))
        version_id = built["versionId"]
        assert version_id not in rag._cache
        with read_f() as db:
            before = _version_snapshot(db, version_id)

        original_model = rag.embedder.model
        rag.embedder.model = "different-model-same-dim"
        try:
            with read_f() as db:
                with pytest.raises(EmbeddingContractError) as exc_info:
                    rag.get_index(db, version_id)
            assert exc_info.value.code == "EMBEDDING_VERSION_MODEL_MISMATCH"
            assert version_id not in rag._cache
            with read_f() as db:
                assert _version_snapshot(db, version_id) == before
        finally:
            rag.embedder.model = original_model

        completed = await rag.complete_search(await _plan(rag, read_f))
        assert completed["hits"]


@pytest.mark.asyncio
async def test_get_index_same_dimension_different_model_with_cache_rejects_query_and_restores(tmp_path):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        built = await _build_valid(rag, read_f, write_f, _docs(title="同维度不同模型", revision="same-dim-model"))
        version_id = built["versionId"]
        original_model = rag.embedder.model
        assert rag.embedder.dim == DIM

        plan = await _plan(rag, read_f)
        first_completed = await rag.complete_search(plan)
        assert first_completed["hits"]
        cached = rag._cache[version_id]
        with read_f() as db:
            before = _version_snapshot(db, version_id)

        # Explicitly reproduce the reported same-dimension/different-model case.
        rag.embedder.model = "different-model-same-dim"
        assert rag.embedder.dim == DIM
        try:
            # Cache-hit path must reject before returning the cached index.
            with read_f() as db:
                with pytest.raises(EmbeddingContractError) as get_exc:
                    rag.get_index(db, version_id)
            assert get_exc.value.code == "EMBEDDING_VERSION_MODEL_MISMATCH"
            assert get_exc.value.context["existing_model"] == original_model
            assert get_exc.value.context["current_model"] == "different-model-same-dim"
            assert get_exc.value.context["actual_dim"] == DIM

            # Fresh prepare/search must fail closed, never BM25-degrade or
            # return empty results as if the query were normal.
            with read_f() as db:
                with pytest.raises(EmbeddingContractError) as prepare_exc:
                    rag.prepare_search(db, job_id="java-backend", query="HashMap 扩容", top_k=2)
            assert prepare_exc.value.code == "EMBEDDING_VERSION_MODEL_MISMATCH"
            with pytest.raises(EmbeddingContractError) as complete_exc:
                await rag.complete_search(plan)
            assert complete_exc.value.code == "EMBEDDING_VERSION_MODEL_MISMATCH"
            with pytest.raises(AppError) as search_exc:
                await rag.search_detached(
                    read_f,
                    write_f,
                    job_id="java-backend",
                    query="HashMap 扩容",
                    top_k=2,
                    knowledge_version=version_id,
                )
            assert search_exc.value.code == "RETRIEVAL_UNAVAILABLE"
            assert search_exc.value.status_code == 503

            # Historical cache and DB rows remain intact.
            assert rag._cache[version_id] is cached
            with read_f() as db:
                assert _version_snapshot(db, version_id) == before
        finally:
            rag.embedder.model = original_model

        # Restoring the original model configuration resumes normal retrieval.
        restored_plan = await _plan(rag, read_f)
        assert restored_plan["index"] is cached
        restored = await rag.complete_search(restored_plan)
        assert restored["hits"] == first_completed["hits"]


@pytest.mark.asyncio
async def test_get_index_rejects_version_dimension_mismatch_preserves_cache_and_records(tmp_path):
    with _rag_env(tmp_path) as (_settings, _engine, read_f, write_f, rag):
        built = await _build_valid(rag, read_f, write_f, _docs(title="版本维度校验", revision="version-dim"))
        version_id = built["versionId"]
        plan = await _plan(rag, read_f)
        cached = rag._cache[version_id]
        with read_f() as db:
            before = _version_snapshot(db, version_id)

        original_setting_dim = rag.settings.embedding_dim
        original_embedder_dim = rag.embedder.dim
        rag.settings.embedding_dim = DIM + 1
        rag.embedder.dim = DIM + 1
        try:
            with read_f() as db:
                with pytest.raises(EmbeddingContractError) as exc_info:
                    rag.get_index(db, version_id)
            assert exc_info.value.code == "EMBEDDING_VERSION_DIMENSION_MISMATCH"
            assert exc_info.value.context["expected_dim"] == DIM + 1
            assert exc_info.value.context["actual_dim"] == DIM
            assert rag._cache[version_id] is cached
            with read_f() as db:
                assert _version_snapshot(db, version_id) == before
        finally:
            rag.settings.embedding_dim = original_setting_dim
            rag.embedder.dim = original_embedder_dim

        restored_plan = await _plan(rag, read_f)
        assert restored_plan["index"] is cached
        assert (await rag.complete_search(restored_plan))["hits"]
