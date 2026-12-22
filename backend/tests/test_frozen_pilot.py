"""Offline tests; no provider activation. Synthetic math never publishes a report."""
import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from agent.assessment.frozen_rubric import VERSION, load_frozen_rubric
from app.ids import sha256_text
from app.models import BackgroundTask, Generation, ReportVersion, SessionEvent
from app.services.frozen_scoring import Finding, PLANS, SLOTS, evaluate, required


def _archive():
    archive = os.environ.get("ZHIMIAN_TEST_FROZEN_RUBRIC_ZIP")
    if not archive or not Path(archive).is_file():
        pytest.fail("explicit frozen original missing from offline test environment")
    return archive


def test_math_against_frozen_design_examples():
    archive = _archive()
    book = load_frozen_rubric(archive, version=VERSION)
    with ZipFile(archive) as z:
        cases = json.loads(z.read(next(n for n in z.namelist() if n.endswith("/cases.json"))))
    assert len(cases) == 17
    for c in cases:
        job = "java-backend" if c["role"] == "Java" else "web-frontend"
        route = c.get("route_bindings", {}).get("JAVA_025", {})
        path = route.get("route") if isinstance(route, dict) and route.get("route") in ("LOCK","NONLOCK") else None
        assert tuple(c["plan"]) == PLANS[job]
        allowed = {q: {aid for d in axes for aid in required(book, q, d, path)} for q, axes in zip(PLANS[job], SLOTS)}
        data = {}
        for aid, row in c["ledger"].items():
            q = row["q"]
            quote = row.get("quote")
            ev = (f'{row["message"]}:{quote}',) if quote and row.get("message") else ()
            if aid in allowed[q] and aid in book.atoms:
                data[q,aid] = Finding(row["state"], ev)
        actual = evaluate(book, job, data, path)
        assert actual["overallScore"] == c["total_display"], (c["id"],path,actual,c["total_display"])
        for k, dim in c["dimensions"].items():
            assert actual["dimensions"][k]["exact"] == dim["score"], (c["id"], k)


def test_no_score_for_unobserved_and_wrong_role():
    book = load_frozen_rubric(_archive(), version=VERSION)
    actual = evaluate(book,"web-frontend",{("WEB_001","WEB_001-01"):Finding("OMITTED")})
    assert actual["slots"]["WEB_001:T"] == {"A":1,"N":2,"E":0,"exact":None}
    assert actual["overallScore"] is None
    with pytest.raises(ValueError):
        evaluate(book,"web-frontend",{("JAVA_001","JAVA_001-01"):Finding("MET", ("irrelevant",))})


@pytest.mark.asyncio
@pytest.mark.parametrize("role", list(PLANS))
async def test_actual_receipts_ownership_and_no_provider_release(env, monkeypatch, role):
    monkeypatch.setenv("ZHIMIAN_FROZEN_RUBRIC_ZIP", _archive())
    monkeypatch.delenv("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED", raising=False)
    async with env.client() as client:
        await env.create_guest(client)
        created = await env.post(client, "/api/v1/assessment/pilot", json={"jobId": role, "allowProvider": False})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        base = f"/api/v1/interviews/{sid}"
        p = base + "/assessment/receipts"
        first = (await client.get(p)).json()
        notice = first["notice"]
        assert notice["rootQuestionId"] == PLANS[role][0] and not notice["acknowledged"]
        async with env.client() as another:
            await env.create_guest(another)
            assert (await another.get(p)).status_code == 404
        bogus = await env.post(client,p,json={"expectedVersion":first["sessionVersion"],"action":"acknowledge","reference":"0"*64,"digest":"0"*64})
        assert bogus.status_code == 409
        body = {"expectedVersion":first["sessionVersion"],"action":"acknowledge","reference":notice["noticeDigest"],"digest":notice["noticeDigest"]}
        r = await env.post(client,p,json=body,key="same-receipt")
        assert r.status_code == 200, r.text
        assert (await env.post(client,p,json=body,key="same-receipt")).json() == r.json()
        text = "题目的回答保留原话"
        submitted = await env.submit_answer(client,sid,text=text)
        await env.drain_worker()
        state = (await client.get(p)).json()
        final = await env.post(client,p,json={"expectedVersion":state["sessionVersion"],"action":"confirm","reference":submitted["messageId"],"digest":sha256_text(text)})
        assert final.status_code == 200, final.text
        closed = await env.post(client,p,json={"expectedVersion":state["sessionVersion"],"action":"close","reference":first["roots"][0]["rootId"]})
        assert closed.status_code == 200, closed.text
        ended = await env.post(client,base+"/end",json={"expectedVersion":state["sessionVersion"],"reason":"user"})
        assert ended.status_code == 200, ended.text
        await env.drain_worker()
        st = (await client.get(base+"/report/status")).json()
        assert st["status"]=="failed" and st["error"]["code"]=="ASSESSMENT_VERIFIER_BLOCKED", st
        async with env.db() as db:
            assert not db.execute(select(ReportVersion)).scalars().all()
            assert sum(e.event_type == "assessment.notice_ack.v1" for e in db.execute(select(SessionEvent).filter_by(session_id=sid)).scalars()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", (False,True))
async def test_empty_end_distinct_from_missing_generation_task(env, monkeypatch, answered):
    monkeypatch.setenv("ZHIMIAN_FROZEN_RUBRIC_ZIP", _archive())
    async with env.client() as client:
        await env.create_guest(client)
        res = await env.post(client,"/api/v1/assessment/pilot",json={"jobId":"web-frontend"})
        assert res.status_code == 201, res.text
        sid = res.json()["id"]
        base = f"/api/v1/interviews/{sid}"
        if answered:
            posted = await env.submit_answer(client,sid,text="已真实受理")
            async with env.db() as db:
                obj = db.execute(select(BackgroundTask).filter_by(ref_id=posted["generationId"])).scalar_one()
                db.delete(obj)
                db.commit()
        state = await env.snapshot(client,sid)
        res = await env.post(client,base+"/end",json={"expectedVersion":state["version"],"reason":"user"})
        assert res.status_code == 200, res.text
        await env.drain_worker()
        result=(await client.get(base+"/report/status")).json()
        assert result["status"] == ("failed" if answered else "insufficient_data"), result
        if answered:
            assert result["error"]["code"] == "ASSESSMENT_AUTHORITY_FAILED", result
        async with env.db() as db:
            assert not db.execute(select(ReportVersion)).scalars().all()



@pytest.mark.asyncio
async def test_synthetic_followup_requires_exact_accepted_sentence():
    # Only test the parser/grounding logic; no real or published model result.
    from app.agent.interviewer import _pilot_llm
    answer = "我没有在项目中用 Redis。原理上可以用互斥控制并发写。"
    base={"currentQuestion":{"text":"说说项目"},"canFollow":True,"canNext":True}
    class TestLLM:
        def __init__(self, phrase):
            self.phrase = phrase
        async def chat_json(self, **kwargs):
            assert kwargs["max_tokens"] == 240
            return {"decision":"follow_up","anchor":self.phrase,"probe":"verify"}
    got, details = await _pilot_llm(TestLLM("我没有在项目中用 Redis。"),base,answer,"answer")
    assert got=="follow_up" and details[0]=="我没有在项目中用 Redis。"
    got, details = await _pilot_llm(TestLLM("在项目中用 Redis。"),base,answer,"answer")
    assert (got,details)==("next_question",None)


def test_synthetic_client_cannot_unlock_production_gate():
    from app.services.assessment_receipts import provider_allowed
    class Fake:
        configured = True
        provider = "deepseek"
        api_base = "https://api.deepseek.com"
    assert not provider_allowed(Fake())
