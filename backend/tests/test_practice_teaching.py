"""Hermetic bank-practice integration: actual HTTP routes, worker leases and SQLite, no network."""
import json

import pytest
from sqlalchemy import select

from app.ids import sha256_text
from app.llm import LLMClient, LLMError
from app.models import (Claim, Generation, Message, Report, ReportVersion, SessionEvent, VerificationRecord)
from app.services import assessment_receipts as frozen, practice, teaching_feedback as teaching


async def start(env, owner, role):
    await env.create_guest(owner)
    req = {"jobId": role, "allowProvider": True, "allowTeaching": True, "questionTypes": ["scenario"]}
    created = await env.post(owner, "/api/v1/assessment/practice", json=req)
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def submit(env, owner, sid, text):
    state = await env.snapshot(owner, sid)
    response = await env.post(owner, f"/api/v1/interviews/{sid}/answers", json={
        "questionId": state["currentQuestionId"], "turn": state["turn"], "expectedVersion": state["version"],
        "modality": "text", "finalText": text, "confirmForTeaching": True})
    assert response.status_code == 202, response.text
    return response.json()


async def end(env, owner, sid):
    state = await env.snapshot(owner, sid)
    response = await env.post(owner, f"/api/v1/interviews/{sid}/end",
                              json={"expectedVersion": state["version"], "reason": "user"})
    assert response.status_code == 200, response.text
    return response.json()


def model_result(questions):
    # Synthetic provider output is derived from the actual requested subset, never used in production.
    first = questions[0]
    return {"questions": [{"messageId": q["messageId"], "quote": q["answer"], "explanation": "Offline explanation",
                           "referenceApproach": q["referenceContext"][:40], "nextStep": "Offline exercise"} for q in questions],
            "dimensions": [{"key": teaching.KEYS[0], "score": 74, "messageId": first["messageId"], "quote": first["answer"]},
                           {"key": teaching.KEYS[1], "score": 29, "messageId": first["messageId"], "quote": "not present"}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("role,retry", [("java-backend", False), ("web-frontend", True)])
async def test_bank_practice_real_followup_report_and_retry(env, monkeypatch, role, retry):
    texts = ["这道题我先明确实际约束，然后比较方案。", "不会", "第三条回答用于确认另一道主问题。"]
    coaching_calls = []
    monkeypatch.setattr(frozen, "provider_allowed", lambda llm: True)
    async def fixture(self, **request):
        payload = json.loads(request["user"])
        if request["system"] != teaching.SYSTEM:
            choices = payload["allowed"]
            if "follow_up" in choices:
                return {"decision": "follow_up", "anchor": payload["answer"], "probe": "reason"}
            return {"decision": choices[-1], "anchor": None, "probe": None}
        coaching_calls.append(payload)
        if retry and len(coaching_calls) == 1:
            raise LLMError("MODEL_TIMEOUT", "offline-test timeout")
        return model_result(payload["questions"])
    monkeypatch.setattr(LLMClient, "chat_json", fixture)
    async with env.client() as owner:
        sid = await start(env, owner, role)
        base = f"/api/v1/interviews/{sid}"
        feedback = base + "/assessment/feedback"
        async def teaching_view():
            return (await owner.get(feedback)).json()["teaching"]
        submitted = []
        for i, text in enumerate(texts):
            submitted.append(await submit(env, owner, sid, text))
            if i < 2:
                assert await env.drain_worker() == 1
        ended = await end(env, owner, sid)
        assert (await teaching_view())["status"] == "pending" and not coaching_calls
        await env.drain_worker()
        if retry:
            assert await teaching_view() == {**teaching.empty("MODEL_FAILED"), "canRetry": True}
            assert len(coaching_calls) == 1
            url = base + "/assessment/teaching/retry"
            assert (await env.post(owner, url, json={"acknowledgeModelCall": False})).status_code == 422
            assert (await env.post(owner, url, json={"acknowledgeModelCall": True})).status_code == 202
            assert (await env.post(owner, url, json={"acknowledgeModelCall": True})).status_code == 409
            await env.drain_worker()
        view = await teaching_view()
        assert view["status"] == "ready" and view["reason"] == "MODEL_INCOMPLETE", view
        assert [row["answer"] for row in view["questions"]] == texts
        assert [row["messageId"] for row in view["questions"]] == [row["messageId"] for row in submitted]
        assert [dim["score"] for dim in view["dimensions"]] == [74, None, None, None, None]
        assert "总分" not in str(view)
        assert len(coaching_calls) == 1 + int(retry)
        sent = coaching_calls[-1]["questions"]
        assert sent[0]["questionId"] + "f" == sent[1]["questionId"] and sent[0]["questionId"] != sent[2]["questionId"]
        assert texts[0] in sent[1]["question"] and sent[1]["referenceContext"] == sent[0]["referenceContext"]
        assert all(row["referenceContext"] for row in sent)
        assert (await owner.get(base + "/report/status")).json()["status"] == "insufficient_data"
        async with env.client() as other:
            assert (await other.get(feedback)).status_code == 401
            await env.create_guest(other)
            assert (await other.get(feedback)).status_code == 404
        async with env.db() as db:
            assert not db.scalars(select(Claim)).all() and not db.scalars(select(VerificationRecord)).all()
            assert not db.scalars(select(ReportVersion)).all() and db.get(Report, ended["reportId"]).published_at is None
            names = set(db.scalars(select(SessionEvent.event_type)))
            assert not names.intersection({frozen.CONFIRM, frozen.PLAN, frozen.CLOSE, frozen.DELIVERY, frozen.PATH})
        revoked = await env.post(owner, base + "/assessment/receipts", json={"action": "revoke", "expectedVersion": ended["version"],
                                 "reference": submitted[0]["messageId"], "digest": sha256_text(texts[0])})
        assert revoked.status_code == 200, revoked.text
        assert (await teaching_view()) == teaching.empty("AUTHORITY_CHANGED")


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["delete_confirmation", "change_prompt", "change_generation", "change_authority_digest"])
async def test_unconfirmed_or_changed_evidence_blocks_model(env, monkeypatch, mutation):
    called = []
    monkeypatch.setattr(frozen, "provider_allowed", lambda llm: True)
    async def fixture(self, **kw):
        called.append(kw)
        raise AssertionError("must not call provider for stale evidence")
    monkeypatch.setattr(LLMClient, "chat_json", fixture)
    async with env.client() as owner:
        sid = await start(env, owner, "web-frontend")
        sub = await submit(env, owner, sid, "这是测试中真实提交的文字。")
        await end(env, owner, sid)
        async with env.db() as db:
            ev = db.scalar(select(SessionEvent).filter_by(event_type=practice.CONFIRM))
            if mutation == "delete_confirmation":
                db.delete(ev)
            elif mutation == "change_prompt":
                db.get(Message, ev.payload["promptMessageId"]).text += " tampered"
            elif mutation == "change_generation":
                db.get(Generation, sub["generationId"]).trigger_message_id = "unrelated"
            else:
                ev.payload = {**ev.payload, "receiptDigest": "invalid"}
            db.commit()
        await env.drain_worker()
        dto = (await owner.get(f"/api/v1/interviews/{sid}/assessment/feedback")).json()["teaching"]
        assert dto == teaching.empty("NO_CONFIRMED_ANSWERS" if mutation == "delete_confirmation" else "AUTHORITY_CHANGED")
        assert not called


@pytest.mark.asyncio
async def test_complete_ordinary_plan_five_referenced_dimensions_no_formal_report(env, monkeypatch):
    calls = []
    monkeypatch.setattr(frozen, "provider_allowed", lambda llm: True)
    async def fixture(self, **kw):
        payload = json.loads(kw["user"])
        if kw["system"] == teaching.SYSTEM:
            calls.append(payload)
            rows = payload["questions"]
            result = model_result(rows)
            # Distinct values exercise the transport; none is computed by the production code.
            result["dimensions"] = [{"key": k, "score": 41 + i, "quote": q["answer"],
                                     "messageId": q["messageId"]} for i, (k, q) in enumerate(zip(teaching.KEYS, rows))]
            return result
        return {"decision": payload["allowed"][-1], "anchor": None, "probe": None}
    monkeypatch.setattr(LLMClient, "chat_json", fixture)
    async with env.client() as owner:
        sid = await start(env, owner, "java-backend")
        base = f"/api/v1/interviews/{sid}"
        for i in range(5):
            await submit(env, owner, sid, f"这是第{i+1}条本人提交的完整文字，用于离线流程验证。")
            assert await env.drain_worker() == 1
        assert (await env.snapshot(owner, sid))["status"] == "ready_to_end"
        ended = await end(env, owner, sid)
        assert await env.drain_worker() == 1
        view = (await owner.get(base + "/assessment/feedback")).json()["teaching"]
        assert view["status"] == "ready" and view["reason"] is None and len(view["questions"]) == 5
        assert len(calls) == 1 and [v["score"] for v in view["dimensions"]] == list(range(41, 46))
        assert (await owner.get(base + "/report/status")).json()["status"] == "insufficient_data"
        async with env.db() as db:
            assert db.get(Report, ended["reportId"]).published_at is None and not db.scalars(select(ReportVersion)).all()


@pytest.mark.asyncio
async def test_unconsented_answer_and_empty_end_do_not_contact_provider(env, monkeypatch):
    calls = []
    monkeypatch.setattr(frozen, "provider_allowed", lambda llm: True)
    async def fixture(self, **kw):
        calls.append(kw)
        raise AssertionError("no external work is authorized")
    monkeypatch.setattr(LLMClient, "chat_json", fixture)
    async with env.client() as owner:
        sid = await start(env, owner, "web-frontend")
        base = f"/api/v1/interviews/{sid}"
        state = await env.snapshot(owner, sid)
        for flag in ({}, {"confirmForTeaching": False}):
            response = await env.post(owner, base + "/answers", json={
                "questionId": state["currentQuestionId"], "turn": state["turn"], "expectedVersion": state["version"],
                "modality": "text", "finalText": "这版不外发。", **flag})
            assert response.status_code == 422
        assert (await end(env, owner, sid))["reportId"] is None and await env.drain_worker() == 0
        assert (await owner.get(base + "/assessment/feedback")).json()["teaching"] == teaching.empty("NO_CONFIRMED_ANSWERS")
        assert not calls


@pytest.mark.asyncio
async def test_revocation_during_provider_await_suppresses_result(env, monkeypatch):
    monkeypatch.setattr(frozen, "provider_allowed", lambda llm: True)
    async with env.client() as owner:
        sid = await start(env, owner, "web-frontend")
        base = f"/api/v1/interviews/{sid}"
        text = "这条文字在确认后会被撤回。"
        sub = await submit(env, owner, sid, text)
        ended = await end(env, owner, sid)
        called = []
        async def fixture(self, **kw):
            assert kw["system"] == teaching.SYSTEM
            called.append(True)
            revoke = await env.post(owner, base + "/assessment/receipts", json={"expectedVersion": ended["version"],
                              "action": "revoke", "reference": sub["messageId"], "digest": sha256_text(text)})
            assert revoke.status_code == 200
            return model_result(json.loads(kw["user"])["questions"])
        monkeypatch.setattr(LLMClient, "chat_json", fixture)
        await env.drain_worker()
        assert called == [True]
        assert (await owner.get(base + "/assessment/feedback")).json()["teaching"] == teaching.empty("AUTHORITY_CHANGED")
        async with env.db() as db:
            row = db.get(Report, ended["reportId"])
            assert row.verification_summary["teachingFeedback"] == teaching.empty("AUTHORITY_CHANGED")
            assert not db.scalars(select(ReportVersion)).all()
