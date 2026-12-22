from __future__ import annotations

import re
import uuid

import httpx
import pytest

EXPECTED_PATHS = {
    "/healthz",
    "/api/v1/guests",
    "/api/v1/interviews",
    "/api/v1/interviews/{session_id}",
    "/api/v1/interviews/{session_id}/pause",
    "/api/v1/interviews/{session_id}/resume",
    "/api/v1/interviews/{session_id}/end",
    "/api/v1/interviews/{session_id}/report/status",
    "/api/v1/interviews/{session_id}/reports/{report_id}",
    "/api/v1/interviews/{session_id}/answers",
    "/api/v1/interviews/{session_id}/skip",
    "/api/v1/interviews/{session_id}/messages",
    "/api/v1/interviews/{session_id}/generations/{generation_id}",
    "/api/v1/interviews/{session_id}/generations/{generation_id}/retry",
    "/api/v1/interviews/{session_id}/audio",
    "/api/v1/interviews/{session_id}/transcriptions",
    "/api/v1/interviews/{session_id}/transcriptions/{task_id}",
    "/api/v1/interviews/{session_id}/transcriptions/{task_id}/confirmations",
    "/api/v1/interviews/{session_id}/events",
    "/internal/v1/interviews/{session_id}/context",
    "/internal/v1/interviews/{session_id}/decisions",
    "/internal/v1/knowledge/search",
}


def assert_error(response: httpx.Response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["requestId"], str) and body["requestId"]
    assert body["requestId"] == response.headers["x-request-id"]
    assert isinstance(body["retryable"], bool)
    return body


async def test_openapi_and_health_contract(env):
    async with env.client() as client:
        health = await client.get("/healthz", headers={"X-Request-Id": "health-check-1"})
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.headers["x-request-id"] == "health-check-1"

        schema = (await client.get("/openapi.json")).json()
        assert set(schema["paths"]) == EXPECTED_PATHS
        assert len(schema["paths"]) == 22
        # 21 business operations + health; OPTIONS is handled by middleware.
        operation_count = sum(
            1
            for methods in schema["paths"].values()
            for method in methods
            if method.lower() in {"get", "post", "put", "patch", "delete"}
        )
        assert operation_count == 22


async def test_guest_idempotency_cookie_and_validation_envelope(env):
    async with env.client() as client:
        missing = await client.post("/api/v1/guests", json={"reuse": True})
        assert_error(missing, 400, "IDEMPOTENCY_KEY_REQUIRED")

        key = "guest-idem-fixed"
        first = await env.post(client, "/api/v1/guests", json={"reuse": True}, key=key)
        assert first.status_code == 200
        body1 = first.json()
        assert set(body1) == {"guestId", "expiresAt"}
        cookie = first.headers.get("set-cookie", "")
        assert "zhimian_guest=" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie
        assert "Path=/" in cookie
        assert "Secure" not in cookie  # test environment is HTTP

        replay = await env.post(client, "/api/v1/guests", json={"reuse": True}, key=key)
        assert replay.status_code == 200
        assert replay.json() == body1

        conflict = await env.post(client, "/api/v1/guests", json={"reuse": False}, key=key)
        assert_error(conflict, 409, "IDEMPOTENCY_CONFLICT")

        invalid = await env.post(client, "/api/v1/guests", json={"reuse": {"bad": 1}}, key="bad-body")
        body = assert_error(invalid, 422, "VALIDATION_ERROR")
        assert body["details"]
        assert all(set(item) == {"loc", "msg", "type"} for item in body["details"])


async def test_cors_request_id_and_unified_error_middleware(env):
    async with env.client() as client:
        preflight = await client.options(
            "/api/v1/guests",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Idempotency-Key, Content-Type",
            },
        )
        assert preflight.status_code == 204
        assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert preflight.headers["access-control-allow-credentials"] == "true"
        assert "Idempotency-Key" in preflight.headers["access-control-allow-headers"]

        forbidden = await client.post(
            "/api/v1/guests",
            json={"reuse": True},
            headers={
                "Origin": "https://evil.example",
                "Idempotency-Key": "evil-origin",
                "X-Request-Id": "origin-req-1",
            },
        )
        assert_error(forbidden, 403, "ORIGIN_FORBIDDEN")
        assert forbidden.headers["x-request-id"] == "origin-req-1"

        valid_id = await client.get("/healthz", headers={"X-Request-Id": "abc-123:_."})
        assert valid_id.headers["x-request-id"] == "abc-123:_."
        invalid_id = await client.get("/healthz", headers={"X-Request-Id": "bad id!"})
        assert invalid_id.headers["x-request-id"] != "bad id!"
        assert re.fullmatch(r"req_[0-9a-f]+", invalid_id.headers["x-request-id"])

        not_found = await client.get("/not-a-route")
        assert_error(not_found, 404, "NOT_FOUND")
        method = await client.post("/healthz")
        assert_error(method, 405, "METHOD_NOT_ALLOWED")

        no_guest = await client.get("/api/v1/interviews/sess_missing")
        assert_error(no_guest, 401, "GUEST_UNAUTHORIZED")


async def test_internal_token_guard_and_context_contract(env):
    async with env.client() as client:
        payload = {"jobId": "java-backend", "query": "HashMap", "topK": 1}
        unauth = await client.post("/internal/v1/knowledge/search", json=payload)
        assert_error(unauth, 401, "INTERNAL_UNAUTHORIZED")
        wrong = await client.post(
            "/internal/v1/knowledge/search",
            json=payload,
            headers={"X-Internal-Token": "wrong-token"},
        )
        assert_error(wrong, 401, "INTERNAL_UNAUTHORIZED")

        await env.create_guest(client)
        created = await env.create_interview(client)
        sid = created["id"]
        snap = await env.snapshot(client, sid)
        headers = {"X-Internal-Token": env.settings.internal_token}

        stale = await client.get(
            f"/internal/v1/interviews/{sid}/context",
            params={"version": snap["version"] + 1, "throughSeq": snap["lastSeq"]},
            headers=headers,
        )
        assert_error(stale, 409, "CONTEXT_STALE")

        ok = await client.get(
            f"/internal/v1/interviews/{sid}/context",
            params={"version": snap["version"], "throughSeq": snap["lastSeq"]},
            headers=headers,
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["sessionId"] == sid
        assert body["jobId"] == "java-backend"
        assert body["currentQuestionId"] == snap["currentQuestionId"]
        assert len(body["history"]) == 1
        assert body["questionBankVersion"] == snap["questionBankVersion"]


async def test_guest_isolation_lifecycle_and_no_answer_report(env):
    async with env.client() as c1, env.client() as c2:
        g1 = await env.create_guest(c1)
        g2 = await env.create_guest(c2)
        assert g1["guestId"] != g2["guestId"]

        created = await env.create_interview(c1)
        sid = created["id"]
        assert set(created) == {"id", "jobId", "status", "version", "currentQuestionId", "startedAt"}
        assert created["status"] == "awaiting_answer"
        assert created["version"] == 1

        snap = await env.snapshot(c1, sid)
        for key in (
            "steps", "dimensions", "capabilities", "lastEventId", "lastSeq",
            "questionBankVersion", "rubricVersion", "knowledgeVersion",
        ):
            assert key in snap
        assert snap["turn"] == 0 and snap["answered"] == 0
        assert len(snap["steps"]) == 5
        assert len(snap["dimensions"]) == 5
        assert snap["lastSeq"] == 1

        for suffix in ("", "/messages", "/generations/gen_missing", "/report/status"):
            resp = await c2.get(f"/api/v1/interviews/{sid}{suffix}")
            assert_error(resp, 404, "SESSION_NOT_FOUND")
        for suffix, body in [
            ("/pause", {"expectedVersion": 1}),
            ("/resume", {"expectedVersion": 1}),
            ("/end", {"expectedVersion": 1}),
        ]:
            resp = await env.post(c2, f"/api/v1/interviews/{sid}{suffix}", json=body)
            assert_error(resp, 404, "SESSION_NOT_FOUND")

        active_report = await c1.get(f"/api/v1/interviews/{sid}/report/status")
        assert_error(active_report, 409, "SESSION_ACTIVE")

        stale_pause = await env.post(c1, f"/api/v1/interviews/{sid}/pause", json={"expectedVersion": 99})
        assert_error(stale_pause, 409, "STALE_TURN")
        paused = await env.post(c1, f"/api/v1/interviews/{sid}/pause", json={"expectedVersion": 1})
        assert paused.status_code == 200 and paused.json()["status"] == "paused"
        assert paused.json()["version"] == 2

        paused_answer = await env.post(
            c1,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": 0,
                "expectedVersion": 2,
                "modality": "text",
                "finalText": "暂停期间不能提交答案",
            },
        )
        assert_error(paused_answer, 409, "SESSION_PAUSED")

        not_paused = await env.post(c1, f"/api/v1/interviews/{sid}/resume", json={"expectedVersion": 1})
        assert_error(not_paused, 409, "STALE_TURN")
        resumed = await env.post(c1, f"/api/v1/interviews/{sid}/resume", json={"expectedVersion": 2})
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "awaiting_answer"
        assert resumed.json()["version"] == 3

        ended = await env.post(
            c1,
            f"/api/v1/interviews/{sid}/end",
            json={"expectedVersion": 3, "reason": "user"},
        )
        assert ended.status_code == 200, ended.text
        end_body = ended.json()
        assert end_body["status"] == "ended"
        assert end_body["reportStatus"] == "insufficient_data"
        assert end_body["reportId"] is None
        assert end_body["snapshotId"]

        repeated = await env.post(
            c1,
            f"/api/v1/interviews/{sid}/end",
            json={"expectedVersion": 3, "reason": "completed"},
        )
        assert repeated.status_code == 200
        assert repeated.json()["reportId"] is None

        status = await c1.get(f"/api/v1/interviews/{sid}/report/status")
        assert status.status_code == 200
        assert status.json() == {"sessionId": sid, "status": "insufficient_data"}

        ended_answer = await env.post(
            c1,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": 0,
                "expectedVersion": end_body["version"],
                "modality": "text",
                "finalText": "已经结束后不能再提交",
            },
        )
        assert_error(ended_answer, 409, "SESSION_ENDED")


async def test_jobs_and_answer_generation_skip_retry_flow(env):
    async with env.client() as client:
        await env.create_guest(client)
        unknown = await env.post(client, "/api/v1/interviews", json={"jobId": "unknown-job"})
        assert_error(unknown, 422, "UNKNOWN_JOB")

        web = await env.create_interview(client, job_id="web-frontend")
        assert web["jobId"] == "web-frontend"
        java = await env.create_interview(client, job_id="java-backend")
        sid = java["id"]

        snap = await env.snapshot(client, sid)
        wrong_turn = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": 99,
                "expectedVersion": snap["version"],
                "modality": "text",
                "finalText": "这是一段足够长的测试回答文本，用来触发追问决策。",
            },
        )
        assert_error(wrong_turn, 409, "STALE_TURN")

        no_key = await client.post(
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "text",
                "finalText": "这是一段足够长的测试回答文本，用来触发追问决策。",
            },
        )
        assert_error(no_key, 400, "IDEMPOTENCY_KEY_REQUIRED")

        answer_key = "answer-first-fixed"
        accepted = await env.submit_answer(
            client,
            sid,
            text="这是一段足够长的测试回答文本，用来触发追问决策。",
            key=answer_key,
            snapshot=snap,
        )
        assert set(accepted) == {"messageId", "seq", "version", "turn", "status", "generationId"}
        assert accepted["status"] == "generating"
        assert accepted["seq"] == 2 and accepted["turn"] == 1 and accepted["version"] == 2

        replay = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "text",
                "finalText": "这是一段足够长的测试回答文本，用来触发追问决策。",
            },
            key=answer_key,
        )
        assert replay.status_code == 202 and replay.json() == accepted

        conflict = await env.post(
            client,
            f"/api/v1/interviews/{sid}/answers",
            json={
                "questionId": snap["currentQuestionId"],
                "turn": snap["turn"],
                "expectedVersion": snap["version"],
                "modality": "text",
                "finalText": "同一个幂等键但请求体不同，应被拒绝。",
            },
            key=answer_key,
        )
        assert_error(conflict, 409, "IDEMPOTENCY_CONFLICT")

        gen_before = await client.get(
            f"/api/v1/interviews/{sid}/generations/{accepted['generationId']}"
        )
        assert gen_before.status_code == 200
        assert gen_before.json()["status"] == "pending"

        assert await env.drain_worker() >= 1
        gen_after = (await client.get(
            f"/api/v1/interviews/{sid}/generations/{accepted['generationId']}"
        )).json()
        assert gen_after["status"] == "completed"
        assert gen_after["decision"] == "follow_up"
        assert gen_after["message"]["role"] == "interviewer"
        assert gen_after["message"]["followUp"] is True

        after_snap = await env.snapshot(client, sid)
        assert after_snap["status"] == "awaiting_answer"
        assert after_snap["followUpsUsed"] == 1
        assert after_snap["currentIsFollowUp"] is True
        assert after_snap["generationId"] is None

        retry_not_allowed = await env.post(
            client,
            f"/api/v1/interviews/{sid}/generations/{accepted['generationId']}/retry",
            json={"expectedVersion": after_snap["version"]},
        )
        assert_error(retry_not_allowed, 409, "GENERATION_SUPERSEDED")

        second = await env.submit_answer(
            client,
            sid,
            text="追问回答会进入下一道主题目，并继续本地确定性决策。",
            snapshot=after_snap,
        )
        await env.drain_worker()
        second_gen = (await client.get(
            f"/api/v1/interviews/{sid}/generations/{second['generationId']}"
        )).json()
        assert second_gen["status"] == "completed"
        assert second_gen["decision"] == "next_question"

        skip_snap = await env.snapshot(client, sid)
        skipped = await env.post(
            client,
            f"/api/v1/interviews/{sid}/skip",
            json={
                "questionId": skip_snap["currentQuestionId"],
                "turn": skip_snap["turn"],
                "expectedVersion": skip_snap["version"],
            },
        )
        assert skipped.status_code == 202, skipped.text
        assert skipped.json()["status"] == "generating"
        await env.drain_worker()
        skip_gen = (await client.get(
            f"/api/v1/interviews/{sid}/generations/{skipped.json()['generationId']}"
        )).json()
        assert skip_gen["status"] == "completed"
        assert skip_gen["decision"] in {"next_question", "ready_to_end"}

        messages = await client.get(f"/api/v1/interviews/{sid}/messages", params={"limit": 100})
        assert messages.status_code == 200
        body = messages.json()
        assert body["hasMore"] is False
        assert [m["seq"] for m in body["items"]] == list(range(1, len(body["items"]) + 1))
        assert body["nextAfterSeq"] == len(body["items"])

        paged = await client.get(
            f"/api/v1/interviews/{sid}/messages",
            params={"afterSeq": 1, "throughSeq": 3, "limit": 2},
        )
        assert paged.status_code == 200
        assert [m["seq"] for m in paged.json()["items"]] == [2, 3]

        for params in ({"afterSeq": -1}, {"limit": 0}, {"limit": 101}, {"limit": "abc"}):
            bad = await client.get(f"/api/v1/interviews/{sid}/messages", params=params)
            assert_error(bad, 400, "INVALID_CURSOR")

        missing_gen = await client.get(f"/api/v1/interviews/{sid}/generations/gen_missing")
        assert_error(missing_gen, 404, "GENERATION_NOT_FOUND")
