from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.errors import AppError
from app.ids import new_id, sha256_text
from app.models import (
    Answer,
    BackgroundTask,
    Generation,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeVersion,
    Message,
    RetrievalRecord,
    SessionSnapshot,
    TranscriptionTask,
)


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code, body
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["requestId"], str) and body["requestId"]
    assert body["requestId"] == response.headers["x-request-id"]
    assert isinstance(body["retryable"], bool)
    return body


def internal_headers(env, *, token: str | None = None) -> dict[str, str]:
    return {"X-Internal-Token": token if token is not None else env.settings.internal_token}


@pytest.mark.asyncio
async def test_internal_knowledge_search_contract_validation_and_projection(env):
    async with env.client() as client:
        await env.create_guest(client)
        java_sid = (await env.create_interview(client, job_id="java-backend"))["id"]
        await env.create_interview(client, job_id="web-frontend")
        headers = internal_headers(env)
        url = "/internal/v1/knowledge/search"

        unknown_job = await env.post(
            client,
            url,
            json={"jobId": "unknown-job", "query": "HashMap", "topK": 0},
            headers=headers,
        )
        assert_error(unknown_job, 422, "UNKNOWN_JOB")

        invalid_k = await env.post(
            client,
            url,
            json={"jobId": "java-backend", "query": "HashMap", "topK": 6},
            headers=headers,
        )
        assert_error(invalid_k, 422, "INVALID_TOP_K")

        missing_session = await env.post(
            client,
            url,
            json={"sessionId": "sess_missing", "jobId": "java-backend", "query": "HashMap"},
            headers=headers,
        )
        assert_error(missing_session, 404, "SESSION_NOT_FOUND")

        mismatch = await env.post(
            client,
            url,
            json={"sessionId": java_sid, "jobId": "web-frontend", "query": "HashMap"},
            headers=headers,
        )
        assert_error(mismatch, 409, "JOB_MISMATCH")

        ok = await env.post(
            client,
            url,
            json={
                "sessionId": java_sid,
                "jobId": "java-backend",
                "query": "HashMap 的底层结构与扩容",
                "topK": 3,
                "questionId": "q_java_hashmap",
            },
            headers=headers,
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert set(body) == {"knowledgeVersion", "retrieval", "items"}
        assert body["retrieval"] == "ok"
        assert body["knowledgeVersion"].startswith("kb-")
        assert 1 <= len(body["items"]) <= 3
        for item in body["items"]:
            assert set(item) == {"evidenceId", "excerpt", "source", "score"}
            assert set(item["source"]) == {"documentId", "title", "locator", "revision"}
            assert "chunkId" not in item
            assert "retrievalId" not in item
            assert isinstance(item["score"], (int, float))
            assert item["excerpt"]

        empty = await env.post(
            client,
            url,
            json={"jobId": "java-backend", "query": "!!!", "topK": 3},
            headers=headers,
        )
        assert empty.status_code == 200, empty.text
        assert empty.json()["retrieval"] == "empty"
        assert empty.json()["items"] == []

        async with env.db() as db:
            records = list(db.execute(select(RetrievalRecord)).scalars())
            by_status = {r.status: r for r in records}
            assert "ok" in by_status and "empty" in by_status
            ok_rec = by_status["ok"]
            assert ok_rec.session_id == java_sid
            assert ok_rec.job_id == "java-backend"
            assert ok_rec.question_id == "q_java_hashmap"
            assert ok_rec.top_k == 3
            assert ok_rec.results[0]["chunkId"]
            assert by_status["empty"].results == []


@pytest.mark.asyncio
async def test_rag_version_build_reuse_retire_reactivation_and_evidence_refetch(env):
    rag = env.app.state.rag
    docs_v1 = [
        {
            "job_id": "java-backend",
            "title": "HashMap 核心原理",
            "source_type": "manual",
            "source_uri": "https://example.invalid/hashmap",
            "authority": "primary",
            "revision": "v1",
            "content": "HashMap 核心原理\n数组加链表解决冲突。\n长度达到阈值后扩容并重新分布。",
            "meta": {"topic": "collections"},
        },
        {
            "job_id": "java-backend",
            "title": "空文档",
            "content": "   ",
        },
        {
            "job_id": "java-backend",
            "title": "并发容器",
            "source_type": "manual",
            "authority": "secondary",
            "revision": "v1",
            "content": "ConcurrentHashMap\n通过 CAS 和桶级锁降低竞争。",
        },
    ]
    docs_v2 = [dict(docs_v1[0]), dict(docs_v1[2])]
    docs_v2[0] = {**docs_v2[0], "content": docs_v2[0]["content"] + "\n红黑树优化长链表。", "revision": "v2"}

    async with env.db() as db:
        version1 = await rag.build_version(db, docs_v1, description="v1")
        db.flush()
        v1 = db.get(KnowledgeVersion, version1)
        assert v1 is not None
        assert v1.status == "active"
        assert v1.document_count == 2
        assert v1.chunk_count >= 2
        docs = list(db.execute(select(KnowledgeDocument).where(KnowledgeDocument.version_id == version1)).scalars())
        docs_by_title = {d.title: d for d in docs}
        assert "空文档" not in docs_by_title
        hash_doc = docs_by_title["HashMap 核心原理"]
        assert hash_doc.content == docs_v1[0]["content"].strip()
        assert hash_doc.content_hash == sha256_text(hash_doc.content)

        chunks = list(
            db.execute(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.version_id == version1, KnowledgeChunk.document_id == hash_doc.id)
                .order_by(KnowledgeChunk.chunk_index)
            ).scalars()
        )
        assert chunks
        for chunk in chunks:
            assert chunk.content_hash == sha256_text(chunk.text)
            assert chunk.token_count == len(chunk.text)
            assert chunk.embedding is not None
            assert len(chunk.embedding) == env.settings.embedding_dim * 4
            raw_span = hash_doc.content[chunk.char_start:chunk.char_end]
            assert raw_span.strip() == chunk.text
            refetched = rag.refetch_evidence(db, chunk.id, version1)
            assert refetched is not None
            assert refetched["chunkId"] == chunk.id
            assert refetched["documentId"] == hash_doc.id
            assert refetched["contentHash"] == chunk.content_hash
            assert refetched["knowledgeVersion"] == version1
            assert refetched["jobId"] == "java-backend"
        assert rag.refetch_evidence(db, "kc_missing", version1) is None

        same = await rag.build_version(db, list(reversed(docs_v1)), description="same")
        db.flush()
        assert same == version1
        assert db.get(KnowledgeVersion, version1).status == "active"

        docs_v2_same_content_different_revision = [
            {**docs_v2[0], "content": docs_v1[0]["content"].strip()},
            docs_v2[1],
        ]
        version2 = await rag.build_version(db, docs_v2_same_content_different_revision, description="v2")
        db.flush()
        assert version2 != version1
        assert db.get(KnowledgeVersion, version1).status == "retired"
        assert db.get(KnowledgeVersion, version2).status == "active"
        assert db.get(KnowledgeVersion, version2).document_count == 2

        reactivated = await rag.build_version(db, docs_v1, description="back to v1")
        db.flush()
        assert reactivated == version1
        assert db.get(KnowledgeVersion, version1).status == "active"
        assert db.get(KnowledgeVersion, version2).status == "retired"
        assert rag.active_version(db).id == version1
        db.commit()


@pytest.mark.asyncio
async def test_worker_lease_claim_exclusion_and_expired_reclaim(env):
    worker = env.app.state.worker
    now = time.time()
    future_id = new_id("task")
    due_id = new_id("task")
    async with env.db() as db:
        db.add_all(
            [
                BackgroundTask(
                    id=future_id,
                    kind="dummy",
                    ref_id="future",
                    session_id=None,
                    status="pending",
                    attempts=0,
                    max_attempts=1,
                    next_run_at=now + 3600,
                    lease_until=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                ),
                BackgroundTask(
                    id=due_id,
                    kind="dummy",
                    ref_id="due",
                    session_id=None,
                    status="pending",
                    attempts=0,
                    max_attempts=1,
                    next_run_at=now - 1,
                    lease_until=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        db.commit()

    claimed = worker._claim_task()
    assert claimed == due_id
    assert worker._claim_task() is None

    async with env.db() as db:
        row = db.get(BackgroundTask, due_id)
        assert row is not None
        assert row.status == "running"
        assert row.attempts == 1
        assert row.lease_until is not None and row.lease_until > time.time()
        row.lease_until = time.time() - 5
        db.commit()

    reclaimed = worker._claim_task()
    assert reclaimed == due_id
    async with env.db() as db:
        row = db.get(BackgroundTask, due_id)
        assert row is not None
        assert row.status == "running"
        assert row.attempts == 2
        future = db.get(BackgroundTask, future_id)
        assert future is not None and future.status == "pending" and future.attempts == 0


@pytest.mark.asyncio
async def test_end_interview_cancels_inflight_generation_and_rejects_late_commit(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def gated_finalize(settings, llm, options, **kwargs):
        entered.set()
        await release.wait()
        return {
            "decision": "follow_up",
            "questionId": "q_late_followup",
            "parentQuestionId": options.get("currentQuestionId"),
            "mainIndex": options.get("mainIndex", 0),
            "text": "这是一条不应落库的迟到追问",
            "triggerKeywords": [],
        }

    monkeypatch.setattr("app.services.decision_service.finalize_decision", gated_finalize)

    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        answer_text = "先提交一个回答，让面试官生成任务进入运行态。"
        accepted = await env.submit_answer(client, sid, text=answer_text, snapshot=snap)

        worker_task = asyncio.create_task(env.app.state.worker.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3.0)

        generating_snap = await env.snapshot(client, sid)
        assert generating_snap["status"] == "generating"
        ended = await env.post(
            client,
            f"/api/v1/interviews/{sid}/end",
            json={"expectedVersion": generating_snap["version"], "reason": "user"},
        )
        assert ended.status_code == 200, ended.text
        assert ended.json()["status"] == "ended"

        release.set()
        assert await asyncio.wait_for(worker_task, timeout=3.0) is True

        async with env.db() as db:
            session = db.get(SessionSnapshot, ended.json()["snapshotId"])
            assert session is not None
            messages = session.payload.get("messages", [])
            assert all((m.get("text") or "") != "这是一条不应落库的迟到追问" for m in messages)
            candidate_msgs = list(
                db.execute(
                    select(Message).where(Message.session_id == sid, Message.role == "candidate")
                ).scalars()
            )
            assert len(candidate_msgs) == 1
            interviewer_msgs = list(
                db.execute(
                    select(Message).where(Message.session_id == sid, Message.role == "interviewer")
                ).scalars()
            )
            assert len(interviewer_msgs) == 1  # initial question only
            gen = db.get(Generation, accepted["generationId"])
            assert gen is not None
            assert gen.status == "cancelled"
            assert gen.decision is None
            assert gen.result_message_id is None


@pytest.mark.asyncio
async def test_explicit_retry_does_not_duplicate_answer_and_replays_worker_decision(env, monkeypatch):
    async def fail_timeout(settings, llm, options, **kwargs):
        raise AppError(504, "MODEL_TIMEOUT", "模型调用超时", retryable=True)

    monkeypatch.setattr("app.services.decision_service.finalize_decision", fail_timeout)

    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        snap = await env.snapshot(client, sid)
        accepted = await env.submit_answer(
            client,
            sid,
            text="这是一段用于验证模型超时后显式重试的回答。",
            snapshot=snap,
        )
        await env.drain_worker()

        failed_gen = (await client.get(f"/api/v1/interviews/{sid}/generations/{accepted['generationId']}")).json()
        assert failed_gen["status"] == "failed"
        assert failed_gen["error"]["code"] == "MODEL_TIMEOUT"
        assert failed_gen["error"]["retryable"] is True

        failed_snap = await env.snapshot(client, sid)
        assert failed_snap["status"] == "generation_failed"

        retried = await env.post(
            client,
            f"/api/v1/interviews/{sid}/generations/{accepted['generationId']}/retry",
            json={"expectedVersion": failed_snap["version"]},
        )
        assert retried.status_code == 202, retried.text
        retry_body = retried.json()
        assert retry_body["retryOf"] == accepted["generationId"]
        assert retry_body["status"] == "pending"

        async def succeed(settings, llm, options, **kwargs):
            return {
                "decision": "follow_up",
                "questionId": "q_retry_followup",
                "parentQuestionId": options.get("currentQuestionId"),
                "mainIndex": options.get("mainIndex", 0),
                "text": "重试后生成的追问",
                "triggerKeywords": ["重试"],
            }

        monkeypatch.setattr("app.services.decision_service.finalize_decision", succeed)
        await env.drain_worker()

        new_gen = (await client.get(f"/api/v1/interviews/{sid}/generations/{retry_body['generationId']}")).json()
        assert new_gen["status"] == "completed"
        assert new_gen["decision"] == "follow_up"
        assert new_gen["message"]["text"] == "重试后生成的追问"

        async with env.db() as db:
            assert len(list(db.execute(select(Answer).where(Answer.session_id == sid)).scalars())) == 1
            candidate = list(
                db.execute(select(Message).where(Message.session_id == sid, Message.role == "candidate")).scalars()
            )
            assert len(candidate) == 1
            gen = db.get(Generation, retry_body["generationId"])
            assert gen is not None
            assert gen.retry_of == accepted["generationId"]


def _decision_payload(
    *,
    gen_id: str,
    accepted: dict[str, Any],
    snap: dict[str, Any],
    question_id: str,
    text: str,
) -> dict[str, Any]:
    return {
        "generationId": gen_id,
        "jobId": "java-backend",
        "turn": snap["turn"],
        "action": "answer",
        "contextRef": {"version": snap["version"], "throughSeq": snap["lastSeq"]},
        "answer": {
            "messageId": accepted["messageId"],
            "questionId": question_id,
            "modality": "text",
            "finalText": text,
        },
        "maxFollowUps": 0,
    }


@pytest.mark.asyncio
async def test_internal_decision_validation_success_replay_and_conflict(env, monkeypatch):
    async def decide(settings, llm, options, **kwargs):
        return {
            "decision": "ready_to_end",
            "questionId": kwargs.get("question_id") or options.get("currentQuestionId"),
            "mainIndex": options.get("mainIndex", 0),
            "text": "当前考察已完成。",
            "triggerKeywords": [],
        }

    monkeypatch.setattr("app.services.decision_service.finalize_decision", decide)

    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        initial_snap = await env.snapshot(client, sid)
        qid = initial_snap["currentQuestionId"]
        answer_text = "HashMap 使用数组加链表，并在冲突严重时树化。"
        accepted = await env.submit_answer(client, sid, text=answer_text, snapshot=initial_snap)
        gen_id = accepted["generationId"]
        after_answer = await env.snapshot(client, sid)
        url = f"/internal/v1/interviews/{sid}/decisions"
        headers = internal_headers(env)
        valid = _decision_payload(
            gen_id=gen_id,
            accepted=accepted,
            snap=after_answer,
            question_id=qid,
            text=answer_text,
        )

        def variant(**changes: Any) -> dict[str, Any]:
            payload = {k: (dict(v) if isinstance(v, dict) else v) for k, v in valid.items()}
            for key, value in changes.items():
                if isinstance(value, dict) and isinstance(payload.get(key), dict):
                    payload[key].update(value)
                else:
                    payload[key] = value
            return payload

        no_context = await env.post(client, url, json=variant(contextRef=None), headers=headers)
        assert_error(no_context, 422, "CONTEXT_REQUIRED")

        bad_job = await env.post(client, url, json=variant(jobId="web-frontend"), headers=headers)
        assert_error(bad_job, 409, "JOB_MISMATCH")

        bad_turn = await env.post(client, url, json=variant(turn=99), headers=headers)
        assert_error(bad_turn, 409, "CONTEXT_STALE")

        bad_context = await env.post(
            client,
            url,
            json=variant(contextRef={"version": after_answer["version"] + 1}),
            headers=headers,
        )
        assert_error(bad_context, 409, "CONTEXT_STALE")

        skip_with_answer = await env.post(client, url, json=variant(action="skip"), headers=headers)
        assert_error(skip_with_answer, 422, "INVALID_DECISION_REQUEST")

        skip_no_answer = await env.post(
            client,
            url,
            json=variant(action="skip", answer=None),
            headers=headers,
        )
        assert_error(skip_no_answer, 422, "INVALID_DECISION_REQUEST")

        bad_answer = await env.post(
            client,
            url,
            json=variant(answer={"finalText": "与落库回答不一致"}),
            headers=headers,
        )
        assert_error(bad_answer, 409, "ANSWER_REF_MISMATCH")

        first = await env.post(client, url, json=valid, headers=headers)
        assert first.status_code == 200, first.text
        response = first.json()
        assert response["generationId"] == gen_id
        assert response["expectedVersion"] == after_answer["version"]
        assert response["decision"] == "ready_to_end"
        assert response["nextQuestion"] is None
        assert response["evidenceIds"] == []
        assert response["retrieval"] == "not_requested"

        replay = await env.post(client, url, json=valid, headers=headers)
        assert replay.status_code == 200 and replay.json() == response

        conflict = await env.post(
            client,
            url,
            json=variant(maxFollowUps=1),
            headers=headers,
        )
        assert_error(conflict, 409, "IDEMPOTENCY_CONFLICT")

        async with env.db() as db:
            gen = db.get(Generation, gen_id)
            assert gen is not None and gen.status == "completed"
            assert len(list(db.execute(select(Generation).where(Generation.session_id == sid)).scalars())) == 1


@pytest.mark.asyncio
async def test_concurrent_internal_decisions_allow_only_one_commit(env, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def gated_decide(settings, llm, options, **kwargs):
        entered.set()
        await release.wait()
        return {
            "decision": "ready_to_end",
            "questionId": options.get("currentQuestionId"),
            "mainIndex": options.get("mainIndex", 0),
            "text": "并发保护后的唯一回复",
            "triggerKeywords": [],
        }

    monkeypatch.setattr("app.services.decision_service.finalize_decision", gated_decide)

    async with env.client() as client:
        await env.create_guest(client)
        sid = (await env.create_interview(client))["id"]
        initial = await env.snapshot(client, sid)
        qid = initial["currentQuestionId"]
        text = "并发决策只能有一个成功提交。"
        accepted = await env.submit_answer(client, sid, text=text, snapshot=initial)
        after = await env.snapshot(client, sid)
        payload = _decision_payload(
            gen_id=accepted["generationId"],
            accepted=accepted,
            snap=after,
            question_id=qid,
            text=text,
        )
        headers = internal_headers(env)
        url = f"/internal/v1/interviews/{sid}/decisions"

        first_task = asyncio.create_task(env.post(client, url, json=payload, headers=headers))
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        second = await env.post(client, url, json=payload, headers=headers)
        assert_error(second, 409, "GENERATION_IN_PROGRESS")
        release.set()
        first = await asyncio.wait_for(first_task, timeout=3.0)
        assert first.status_code == 200, first.text

        replay = await env.post(client, url, json=payload, headers=headers)
        assert replay.status_code == 200
        assert replay.json() == first.json()

        async with env.db() as db:
            interviewer = list(
                db.execute(select(Message).where(Message.session_id == sid, Message.role == "interviewer")).scalars()
            )
            assert len(interviewer) == 2  # initial question + one committed reply
            assert sum(1 for m in interviewer if m.text == "并发保护后的唯一回复") == 1
