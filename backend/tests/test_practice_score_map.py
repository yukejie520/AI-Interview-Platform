"""R14: real ASGI mutation/owner routes, actual SQLite worker and real LLM adapter with network replaced by MockTransport."""
import json
from collections import Counter
import httpx
import pytest
from sqlalchemy import select
from app.llm import LLMClient
from app.models import Report, ReportVersion, Message
from app.services import practice_teaching_parts as parts, practice_score_map as axis
from test_practice_teaching import submit,end
from test_practice_teaching_parts import question
from app.ids import sha256_text

KEY=axis.keys()
BASE="/api/v1/assessment/practice"
FULL=dict(zip(KEY,[0,37,100,57,82]))
PART={KEY[0]:0,KEY[1]:37,KEY[2]:100,KEY[3]:"57","irrelevant":3}
REQ={"jobId":"web-frontend","questionTypes":["technical"],"allowProvider":True,"allowTeaching":True,
     "teachingPartsConsent":True,"practiceScoreProtocol":axis.PROTOCOL}


def adapter(env,mp,answer):
    native=httpx.AsyncClient
    async def route(req):
        assert req.method=="POST" and str(req.url)=="https://api.deepseek.com/v1/chat/completions"
        raw=json.loads(req.content)
        assert raw["thinking"]=={"type":"disabled"} and not raw["stream"] and raw["response_format"]=={"type":"json_object"}
        body=json.loads(raw["messages"][1]["content"])
        content,finish=await answer(body,raw)
        return httpx.Response(200,json={"choices":[{"finish_reason":finish,"message":{"content":content}}],
                   "usage":{"prompt_tokens":64,"completion_tokens":25,"total_tokens":89}})
    def client(*a,**kw):
        if isinstance(kw.get("transport"),httpx.ASGITransport): return native(*a,**kw)
        assert not a and set(kw)=={"timeout"}
        return native(transport=httpx.MockTransport(route),**kw)
    mp.setattr(httpx,"AsyncClient",client)
    mp.setenv("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED","1")
    cfg=env.settings
    for field,value in {"llm_provider":"deepseek","llm_model":"deepseek-flash","llm_api_key":"synthetic-fixture-not-a-key",
            "llm_api_base":"https://api.deepseek.com/v1","llm_max_retries":0}.items():mp.setattr(cfg,field,value)
    mp.setattr(env.app.state.worker,"llm",LLMClient(cfg))


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario",["full","partial","mixed","partial_again","question_only","all_null","bad_json","duplicate","truncate"])
async def test_real_wire_projection_and_exact_retry(env,monkeypatch,scenario):
    async with env.client() as c:
        await env.create_guest(c)
        res=await env.post(c,BASE,json=REQ);assert res.status_code==201,res.text
        sid=res.json()["id"];base=f"/api/v1/interviews/{sid}"
        sub=await submit(env,c,sid,"这一条经过确认的完整原话用于隔离测试。")
        ended=await end(env,c,sid)
        calls=Counter();requests=[]
        async def get():return (await c.get(base+"/assessment/feedback")).json()["teaching"]
        async def reply(data,raw):
            kind=data["kind"]; calls[kind]+=1; count=calls[kind]
            if kind=="dimension_scores":
                assert raw["max_tokens"]==320 and set(data)=={"kind","jobId","keys","questions"}
                assert len(data["questions"])==1 and set(data["questions"][0])=={"question","answer","referenceContext"}
                assert data["questions"][0]["answer"]=="这一条经过确认的完整原话用于隔离测试。"
                requests.append(data["keys"])
                if count==1:
                    if scenario in ("full","question_only"):return json.dumps(FULL),"stop"
                    if scenario in ("bad_json","truncate"):return '{"unfinished":',"length" if scenario=="truncate" else "stop"
                    if scenario=="duplicate":return '{"roleFit":9,"roleFit":8}',"stop"
                    if scenario=="all_null":return json.dumps(dict.fromkeys(KEY)),"stop"
                    return json.dumps(PART),"stop"
                if scenario=="partial_again":return json.dumps({KEY[0]:99,KEY[3]:False,KEY[4]:54.6}),"stop"
                # Includes an unsolicited conflicting value; previously accepted axis must never change.
                return json.dumps({k:(99 if k==KEY[0] and k not in data["keys"] else FULL[k]) for k in KEY}),"stop"
            assert kind=="question_feedback" and raw["max_tokens"]==800
            q=data["question"];assert q["messageId"]==sub["messageId"]
            if count==1 and scenario in ("mixed","question_only"):return "not json","stop"
            return json.dumps(question(q)),"stop"
        adapter(env,monkeypatch,reply)
        assert (await get())["status"]=="pending"
        assert await env.drain_worker()==1
        one=await get();assert await get()==one
        assert calls=={"dimension_scores":1,"question_feedback":1} and requests==[KEY]
        assert one["parts"]["scoreProtocol"]==axis.PROTOCOL
        async with env.client() as other:
            await env.create_guest(other);assert (await other.get(base+"/assessment/feedback")).status_code==404
            assert (await env.post(other,base+"/assessment/teaching/retry",json={"acknowledgeModelCall":True})).status_code==404
        retry=base+"/assessment/teaching/retry"
        missing=one["parts"]["missingDimensionKeys"]
        if scenario=="full":
            assert not missing and not one["canRetry"] and one["reason"] is None and one["parts"]["retryScope"] is None
            assert (await env.post(c,retry,json={"acknowledgeModelCall":True})).status_code==409
        else:
            want=[] if scenario=="question_only" else KEY[3:] if scenario in ("mixed","partial","partial_again") else KEY
            assert missing==want and one["canRetry"]
            assert [v["score"] for v in one["dimensions"]]==[None if k in missing else FULL[k] for k in KEY]
            scope="mixed" if scenario=="mixed" else "failedQuestions" if scenario=="question_only" else "dimensions"
            assert one["parts"]["retryScope"]==scope
            assert (await env.post(c,retry,json={"acknowledgeModelCall":False})).status_code==422
            for _ in range(2):
                assert (await env.post(c,retry,json={"acknowledgeModelCall":True},key="same-retry")).status_code==202
            assert (await env.post(c,retry,json={"acknowledgeModelCall":True})).status_code==409
            waiting=await get();assert waiting["dimensions"]==one["dimensions"] and waiting["questions"]==one["questions"]
            await env.drain_worker()
            two=await get()
            assert not two["canRetry"] and two["parts"]["retryScope"] is None and two["parts"]["retryUsed"]
            assert calls["dimension_scores"]==1+bool(missing) and calls["question_feedback"]==1+(scenario in ("question_only","mixed"))
            if missing:assert requests==[KEY,missing]
            expected_missing=KEY[3:] if scenario=="partial_again" else []
            assert two["parts"]["missingDimensionKeys"]==expected_missing
            assert [d["score"] for d in two["dimensions"]]==[None if k in expected_missing else FULL[k] for k in KEY]
            assert (await env.post(c,retry,json={"acknowledgeModelCall":True})).status_code==409
        async with env.db() as db:
            r=db.get(Report,ended["reportId"])
            assert not db.scalars(select(ReportVersion)).all() and r.published_at is None
            st=r.verification_summary[parts.FIELD];assert st["version"]==axis.STORAGE_VERSION
            assert axis.read_history(st["slots"][parts.D],st["packet"]) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("changed",["answer","revoke","receipt"])
async def test_no_call_or_replay_after_authority_change(env,monkeypatch,changed):
    async with env.client() as c:
        await env.create_guest(c)
        sid=(await env.post(c,BASE,json=REQ)).json()["id"];base=f"/api/v1/interviews/{sid}"
        txt="这是本人最终确认的练习回答。";sub=await submit(env,c,sid,txt);done=await end(env,c,sid);n=[]
        async def respond(body,wire):
            n.append(body["kind"])
            if body["kind"]=="dimension_scores":return json.dumps(PART),"stop"
            return json.dumps(question(body["question"])),"stop"
        adapter(env,monkeypatch,respond)
        await env.drain_worker()
        if changed=="revoke":
            reply=await env.post(c,base+"/assessment/receipts",json={"expectedVersion":done["version"],"action":"revoke",
                         "reference":sub["messageId"],"digest":sha256_text(txt)})
            assert reply.status_code==200
        else:
            async with env.db() as db:
                if changed=="answer":db.get(Message,sub["messageId"]).final_text+="changed"
                else:
                    r=db.get(Report,done["reportId"]);meta=json.loads(json.dumps(r.verification_summary))
                    meta[parts.FIELD]["slots"][parts.D]["history"][0]["axisAccepted"][KEY[0]]=91;r.verification_summary=meta
                db.commit()
        dto=(await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert dto["status"]=="unavailable" and dto["reason"]=="AUTHORITY_CHANGED"
        assert (await env.post(c,base+"/assessment/teaching/retry",json={"acknowledgeModelCall":True})).status_code==409
        assert n==["dimension_scores","question_feedback"]


@pytest.mark.asyncio
async def test_protocol_is_optin_bound_and_idempotency_scope_is_preserved(env):
    async with env.client() as c:
        await env.create_guest(c)
        assert (await env.post(c,BASE,json={**REQ,"teachingPartsConsent":False})).status_code==422
        assert (await env.post(c,BASE,json={**REQ,"practiceScoreProtocol":"other"})).status_code==422
        historic={k:v for k,v in REQ.items() if k!="practiceScoreProtocol"}
        created=await env.post(c,BASE,json=historic,key="old-same");assert created.status_code==201
        assert (await env.post(c,BASE,json=historic,key="old-same")).json()==created.json()
        assert (await env.post(c,BASE,json=REQ,key="old-same")).status_code==409


def test_ints_null_and_unknown_are_distinct():
    for invalid in [False,True,-1,101,1.0,2.3,"0","100",[],{},None]:
        assert axis.scores({KEY[0]:invalid,KEY[1]:0,KEY[2]:100,"other":10},KEY)=={KEY[1]:0,KEY[2]:100}
    assert axis.scores({k:0 for k in KEY},KEY[2:])==dict.fromkeys(KEY[2:],0)
