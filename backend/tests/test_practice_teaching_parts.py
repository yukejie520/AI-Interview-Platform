"""R12 ASGI/SQLite/fenced-worker tests. The model methods are in-process fixtures only."""
import asyncio
import json
from sqlalchemy import select
import pytest
from app.llm import LLMClient
from app.ids import sha256_text
from app.models import BackgroundTask, InterviewSession, Message, Report, ReportVersion
from app.services import assessment_receipts as auth, practice_teaching_parts as parts, teaching_feedback as teach
from test_practice_teaching import submit,end

OK={"status":"ok","category":"OK","requestId":"req_"+"a"*32,"providerRequestId":"b"*20,
    "finishReason":"stop","httpStatus":200,"outputChars":90,"promptTokens":51,"completionTokens":24,"totalTokens":75}
FAIL={"status":"failed","category":"OUTPUT_TRUNCATED","finishReason":"length","httpStatus":200}


async def started(env,c,role="web-frontend"):
    await env.create_guest(c)
    response=await env.post(c,"/api/v1/assessment/practice",json={
        "allowProvider":True,"allowTeaching":True,"teachingPartsConsent":True,"jobId":role,"questionTypes":["technical"]})
    assert response.status_code==201,response.text
    return response.json()["id"]


def dimension(body):
    q=body["questions"][0]
    return {"dimensions":[{"key":k,"score":57+i,"messageId":q["messageId"],"quote":q["answer"]} for i,k in enumerate(teach.KEYS)]}


def question(q):
    return {"messageId":q["messageId"],"quote":q["answer"],"explanation":"合成点评。","referenceApproach":"合成参考思路。","nextStep":"给一个可验证的小例子。"}


@pytest.mark.asyncio
@pytest.mark.parametrize("role,broken",[("web-frontend","question"),("java-backend","dimensions")])
async def test_early_dimensions_persist_and_only_failed_parts_retry(env,monkeypatch,role,broken):
    monkeypatch.setattr(auth,"provider_allowed",lambda _:True)
    async def dialog(self,**kw):
        p=json.loads(kw["user"])
        return {"decision":p["allowed"][-1],"anchor":None,"probe":None}
    monkeypatch.setattr(LLMClient,"chat_json",dialog)
    async with env.client() as c:
        sid=await started(env,c,role);base=f"/api/v1/interviews/{sid}"
        mids=[]
        for i in range(2):
            mids.append((await submit(env,c,sid,f"第{i+1}题：这里写了独立测试样本。"))["messageId"])
            if i==0:await env.drain_worker()
        done=await end(env,c,sid)
        async def get():
            return (await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert (await get())["status"]=="pending"
        calls=[];snapshots=[]
        async def fake(self,**kw):
            d=json.loads(kw["user"]);k=kw["purpose"];mid=None if k=="dimensions" else d["question"]["messageId"]
            calls.append((k,mid))
            assert kw["max_tokens"]==(1200 if k=="dimensions" else 800)
            snapshots.append(await get())
            if k==broken and ((broken=="dimensions" and len(calls)==1) or (mid==mids[1] and len(calls)==3)):
                return None,FAIL
            return (dimension(d) if k=="dimensions" else question(d["question"])),OK
        monkeypatch.setattr(LLMClient,"chat_teaching_part",fake)
        assert await env.drain_worker()==1
        assert calls==[("dimensions",None),("question",mids[0]),("question",mids[1])]
        assert snapshots[1]["parts"]["dimensions"]==("failed" if broken=="dimensions" else "ready")
        assert snapshots[1]["parts"]["phase"]=="running"
        assert [row["messageId"] for row in snapshots[2]["questions"]]==mids[:1]
        dto=await get()
        assert dto["canRetry"] and dto["parts"]["phase"]=="finished" and dto["parts"]["failedCount"]==1
        assert len(dto["questions"])==(2 if broken=="dimensions" else 1)
        assert dto==await get() and len(calls)==3
        async with env.client() as other:
            await env.create_guest(other); assert (await other.get(base+"/assessment/feedback")).status_code==404
        u=base+"/assessment/teaching/retry"
        assert (await env.post(c,u,json={"acknowledgeModelCall":False})).status_code==422
        res=await env.post(c,u,json={"acknowledgeModelCall":True},key="retry-one");assert res.status_code==202,res.text
        assert (await env.post(c,u,json={"acknowledgeModelCall":True},key="retry-one")).status_code==202
        assert (await env.post(c,u,json={"acknowledgeModelCall":True})).status_code==409
        pending=await get(); assert len(pending["questions"])==len(dto["questions"])
        await env.drain_worker()
        assert len(calls)==4 and calls[-1]==((broken,None) if broken=="dimensions" else (broken,mids[1]))
        final=await get()
        assert not final["canRetry"] and final["parts"]["retryUsed"] and final["reason"] is None
        assert len(final["questions"])==2 and [d["score"] for d in final["dimensions"]]==[57,58,59,60,61]
        assert not any(k in str(final) for k in ("requestId","providerRequestId","diagnostic"))
        async with env.db() as db:
            r=db.get(Report,done["reportId"])
            store=r.verification_summary[parts.FIELD]
            assert not db.scalars(select(ReportVersion)).all() and r.published_at is None
            assert len(store["slots"]["dimensions"]["history"])==(2 if broken=="dimensions" else 1)
            assert [h["diagnostic"] for v in store["slots"].values() for h in v["history"] if h["diagnostic"].get("category")=="OK"][0]==OK
        assert (await env.post(c,u,json={"acknowledgeModelCall":True})).status_code==409


@pytest.mark.asyncio
@pytest.mark.parametrize("change",["revoke","snapshot","zero"])
async def test_stop_on_missing_or_changed_authority(env,monkeypatch,change):
    monkeypatch.setattr(auth,"provider_allowed",lambda _:True)
    calls=[]
    async with env.client() as c:
        sid=await started(env,c);base=f"/api/v1/interviews/{sid}"
        text="此条已受理的答复将用于测试。"
        if change!="zero": row=await submit(env,c,sid,text)
        done=await end(env,c,sid)
        async def fake(self,**kw):
            calls.append(kw["purpose"])
            if change=="revoke":
                rev=await env.post(c,base+"/assessment/receipts",json={"action":"revoke","expectedVersion":done["version"],
                                   "reference":row["messageId"],"digest":sha256_text(text)})
                assert rev.status_code==200
            else:
                async with env.db() as db:
                    db.get(Message,row["messageId"]).final_text="changed";db.commit()
            return dimension(json.loads(kw["user"])),OK
        monkeypatch.setattr(LLMClient,"chat_teaching_part",fake)
        await env.drain_worker()
        dto=(await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert dto==teach.empty("NO_CONFIRMED_ANSWERS" if change=="zero" else "AUTHORITY_CHANGED")
        assert calls==([] if change=="zero" else ["dimensions"])


@pytest.mark.asyncio
async def test_duplicate_live_worker_and_reclaimed_paid_intent_are_not_replayed(env,monkeypatch):
    from app.services.task_lease import TaskLease
    monkeypatch.setattr(auth,"provider_allowed",lambda _:True)
    calls=[]
    async with env.client() as c:
        sid=await started(env,c);await submit(env,c,sid,"本次回答使用独立的测试依据。")
        done=await end(env,c,sid)
        async with env.db() as db:
            t=db.get(BackgroundTask,done["reportTaskId"])
            # Simulate an interrupted parallel worker after its reservation committed, before receipt.
            t.attempts=1;t.status="running";t.lease_until=0;db.flush()
            lease=TaskLease(t.id,1)
            w=parts._prep(db,t,lease);assert w[0]=="dimensions"
            assert parts._prep(db,t,lease) is None
            db.commit()
        async def fake(self,**kw):
            calls.append(kw["purpose"])
            return question(json.loads(kw["user"])["question"]),OK
        monkeypatch.setattr(LLMClient,"chat_teaching_part",fake)
        await env.drain_worker()
        dto=(await c.get(f"/api/v1/interviews/{sid}/assessment/feedback")).json()["teaching"]
        assert calls==["question"] and dto["canRetry"] and len(dto["questions"])==1
        async with env.db() as db:
            hist=db.get(Report,done["reportId"]).verification_summary[parts.FIELD]["slots"]["dimensions"]["history"]
            assert len(hist)==1 and hist[0]["diagnostic"]["category"]=="OUTCOME_UNKNOWN"
        assert await env.drain_worker()==0


def test_evidence_parts_validate_independently_and_hide_diagnostic_text():
    p={"questions":[{"messageId":"m","answer":"这是可核对原文"}]}
    d={"dimensions":[{"key":k,"score":51,"messageId":"m","quote":("这是可核对原文" if i==0 else "原文中不存在")}
                     for i,k in enumerate(teach.KEYS)]}
    assert len(parts._extract(d,p,"dimensions")["dimensions"])==1
    assert parts._extract({"dimensions":[]},p,"dimensions")=={"dimensions":[]}
    assert parts._extract({"dimensions":[d["dimensions"][1]]},p,"dimensions") is None
    s=parts._diag({"status":"failed","category":"TOP_SECRET","providerRequestId":"A user answer", "raw":"LEAK",
                   "promptTokens":False,"outputChars":29})
    assert s=={"status":"failed","category":"MODEL_FAILED","outputChars":29,"finishReason":"unknown"}
    for prefix in ("req-","req_"):
        rid=prefix+"0a"*12
        assert parts._diag({"providerRequestId":rid})["providerRequestId"]==rid


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal",["failed","cancelled"])
async def test_terminal_task_cannot_stick_on_running_and_get_never_dispatches(env,monkeypatch,terminal):
    from app.services.task_lease import TaskLease
    monkeypatch.setattr(auth,"provider_allowed",lambda _:True)
    calls=[]
    async with env.client() as c:
        sid=await started(env,c);base=f"/api/v1/interviews/{sid}"
        await submit(env,c,sid,"这条回答有确实存在的文字。")
        done=await end(env,c,sid)
        async with env.db() as db:
            t=db.get(BackgroundTask,done["reportTaskId"]);t.attempts=1;t.status="running"
            lease=TaskLease(t.id,1)
            work=parts._prep(db,t,lease);assert work[0]=="dimensions"
            p=work[2]
            assert parts._apply(db,t,work,dimension({"questions":p["questions"]}),OK)
            if terminal=="failed": assert parts._prep(db,t,lease)[0].startswith("q:")  # unknown billed
            t.status=terminal;t.lease_until=None
            db.commit()
        async def feedback():return (await c.get(base+"/assessment/feedback")).json()["teaching"]
        view=await feedback()
        assert view["parts"]["phase"]=="finished" and view["parts"]["dimensions"]=="ready" and view["canRetry"]
        assert view["parts"]["failedCount"]==1 and view==await feedback()
        async with env.db() as db:
            st=db.get(Report,done["reportId"]).verification_summary[parts.FIELD]
            assert not st["done"]  # GET is a projection, never a persistence mutation
            qkey=next(k for k in st["slots"] if k!="dimensions")
            assert st["slots"][qkey]["state"]==("issued" if terminal=="failed" else "pending")
        async def fake(self,**kw):
            calls.append(kw["purpose"])
            return question(json.loads(kw["user"])["question"]),OK
        monkeypatch.setattr(LLMClient,"chat_teaching_part",fake)
        assert (await env.post(c,base+"/assessment/teaching/retry",json={"acknowledgeModelCall":True})).status_code==202
        await env.drain_worker();assert calls==["question"]
        view=await feedback();assert view["status"]=="ready" and view["parts"]["phase"]=="finished" and not view["canRetry"]
