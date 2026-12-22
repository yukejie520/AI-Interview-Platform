"""R8 coaching regressions; all provider responses are offline test doubles."""
import json
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings
from app.ids import sha256_text
from app.llm import LLMClient, LLMError
from app.models import ReportVersion
from app.services import assessment_receipts as authority, teaching_feedback as coaching

ANSWER = "A precise and confirmed answer with an exact anchor."
QUOTE = "precise and confirmed answer"


def _reply(mid, quote=QUOTE, score=71):
    return {
        "questions": [{"messageId": mid, "quote": quote, "explanation": "Practice feedback.",
                       "referenceApproach": "Consider the design constraints.", "nextStep": "Test the boundary."}],
        "dimensions": [{"key": k, "score": score, "messageId": mid, "quote": quote} for k in coaching.KEYS],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("http_status", (200, 500))
async def test_real_adapter_budget_and_no_retry(monkeypatch, http_status):
    """Run LLMClient's actual budget validation and response decode, block all network."""
    monkeypatch.setenv("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED", "1")
    llm = LLMClient(Settings(llm_provider="deepseek", llm_api_base="https://api.deepseek.com/v1",
                             llm_api_key="test-only-not-a-real-token", llm_max_retries=0))
    packet = {"jobId": "web-frontend", "questions": [{"questionId": "WEB_001", "messageId": "synthetic",
              "question": "Explain the design.", "answer": ANSWER, "referenceContext": ""}]}
    assert authority.provider_allowed(llm)
    calls = []
    constructor = httpx.AsyncClient

    def respond(request):
        assert request.url == "https://api.deepseek.com/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["max_tokens"] == 3000
        assert payload["response_format"] == {"type": "json_object"}
        assert "JSON" in payload["messages"][0]["content"]
        calls.append(payload)
        content = json.dumps(_reply("synthetic"))
        return httpx.Response(http_status, json={"choices": [{"message": {"content": content}}]})

    def mock_client(*args, **kwargs):
        assert kwargs["timeout"] == 120
        return constructor(*args, **kwargs, transport=httpx.MockTransport(respond))

    with patch("app.llm.httpx.AsyncClient", new=mock_client):
        data = await coaching.generate(llm, packet)
    assert len(calls) == 1
    assert data["status"] == ("ready" if http_status == 200 else "unavailable")
    if http_status != 200:
        assert data == coaching.empty("MODEL_FAILED")


def test_validation_rejects_invented_quotes_and_ambiguity_without_defaulting_zero():
    packet = {"questions": [{"messageId": "synthetic", "answer": ANSWER}]}
    masked = _reply("synthetic")
    masked["dimensions"][0]["quote"] = "does not occur"
    masked["dimensions"][1]["score"] = False
    masked["dimensions"].append(masked["dimensions"].pop(4).copy())
    masked["questions"].append(masked["questions"][0].copy())
    assert coaching.validate(masked, packet) == {"questions": [], "dimensions": []}
    masked["questions"].pop()
    assert len(coaching.validate(masked, packet)["dimensions"]) == 3
    assert not coaching.validate(_reply("synthetic", quote="invented source"), packet)["questions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role,ack,confirm,teach,reason,needs_retry", (
    ("java-backend", True, True, True, None, False),
    ("web-frontend", True, True, True, None, False),
    ("web-frontend", True, False, True, "NO_CONFIRMED_ANSWERS", False),
    ("web-frontend", True, True, False, "NOT_AUTHORIZED", False),
    ("web-frontend", False, False, True, "NO_CONFIRMED_ANSWERS", False),
    ("java-backend", True, True, True, None, True),
))
async def test_owner_confirmation_worker_and_revocation(env, monkeypatch, role, ack, confirm, teach, reason, needs_retry):
    from test_frozen_pilot import _archive
    monkeypatch.setenv("ZHIMIAN_FROZEN_RUBRIC_ZIP", _archive())
    calls = []

    async def fake_provider(self, **kw):
        assert kw["system"] == coaching.SYSTEM
        call = json.loads(kw["user"])
        calls.append(call)
        if needs_retry and len(calls) == 1:
            raise LLMError("MODEL_TIMEOUT", "test-only timeout")
        questions = call["questions"]
        assert len(questions) == 1 and questions[0]["answer"] == ANSWER
        assert questions[0]["question"]
        return _reply(questions[0]["messageId"])

    # Do not enable the adapter network path: this integrated path replaces the method.
    monkeypatch.setattr(authority, "provider_allowed", lambda llm: True)
    monkeypatch.setattr(LLMClient, "chat_json", fake_provider)
    async with env.client() as owner:
        await env.create_guest(owner)
        res = await env.post(owner, "/api/v1/assessment/pilot",
                             json={"jobId": role, "allowProvider": True, "allowTeaching": teach})
        assert res.status_code == 201, res.text
        sid = res.json()["id"]
        base = f"/api/v1/interviews/{sid}"
        receipts = base + "/assessment/receipts"
        feedback = base + "/assessment/feedback"
        if ack:
            status = (await owner.get(receipts)).json()
            digest = status["notice"]["noticeDigest"]
            res = await env.post(owner, receipts, json={"expectedVersion": status["sessionVersion"],
                                    "action": "acknowledge", "reference": digest, "digest": digest})
            assert res.status_code == 200, res.text
            submitted = await env.submit_answer(owner, sid, text=ANSWER)
            await env.drain_worker()
            if confirm:
                state = await env.snapshot(owner, sid)
                res = await env.post(owner, receipts, json={"expectedVersion": state["version"], "action": "confirm",
                                      "reference": submitted["messageId"], "digest": sha256_text(ANSWER)})
                assert res.status_code == 200, res.text
        state = await env.snapshot(owner, sid)
        res = await env.post(owner, base + "/end", json={"reason": "user", "expectedVersion": state["version"]})
        assert res.status_code == 200, res.text
        if reason is None:
            assert (await owner.get(feedback)).json()["teaching"]["status"] == "pending"
        await env.drain_worker()
        data = (await owner.get(feedback)).json()["teaching"]
        if needs_retry:
            formal_before = (await owner.get(base + "/report/status")).json()
            assert data == {**coaching.empty("MODEL_FAILED"), "canRetry": True}, data
            assert (await owner.get(feedback)).json()["teaching"] == data and len(calls) == 1
            url = base + "/assessment/teaching/retry"
            assert (await env.post(owner, url, json={"acknowledgeModelCall": False})).status_code == 422
            retry = await env.post(owner, url, json={"acknowledgeModelCall": True}, key="teaching_retry_once")
            assert retry.status_code == 202, retry.text
            replay = await env.post(owner, url, json={"acknowledgeModelCall": True}, key="teaching_retry_once")
            assert replay.status_code == 202 and replay.json() == retry.json()
            assert (await env.post(owner, url, json={"acknowledgeModelCall": True})).status_code == 409
            assert (await owner.get(feedback)).json()["teaching"]["status"] == "pending" and len(calls) == 1
            await env.drain_worker()
            data = (await owner.get(feedback)).json()["teaching"]
            assert (await owner.get(base + "/report/status")).json() == formal_before
        assert data["reason"] == reason, data
        assert len(calls) == int(reason is None) + int(needs_retry)
        if reason is None:
            assert data["status"] == "ready" and len(data["questions"]) == 1
            assert data["questions"][0]["answer"] == ANSWER and data["questions"][0]["messageId"] == submitted["messageId"]
            assert len(data["dimensions"]) == 5 and all(d["score"] == 71 for d in data["dimensions"])
            assert (await owner.get(feedback)).json()["teaching"] == data
            assert len(calls) == 1 + int(needs_retry)
            state = await env.snapshot(owner, sid)
            res = await env.post(owner, receipts, json={"expectedVersion": state["version"], "action": "revoke",
                                  "reference": submitted["messageId"], "digest": sha256_text(ANSWER)})
            assert res.status_code == 200, res.text
            assert (await owner.get(feedback)).json()["teaching"] == coaching.empty("AUTHORITY_CHANGED")
        else:
            assert data == coaching.empty(reason)
        async with env.client() as visitor:
            assert (await visitor.get(feedback)).status_code == 401
            await env.create_guest(visitor)
            assert (await visitor.get(feedback)).status_code == 404
        async with env.db() as db:
            assert not db.execute(select(ReportVersion)).scalars().all()
