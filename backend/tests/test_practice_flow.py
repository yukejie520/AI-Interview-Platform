"""General practice: independently sampled exercise, immutable plan, one explicit submit."""
import uuid
import pytest
from sqlalchemy import select
from app.models import SessionStep,SessionEvent,Answer,Message,Question,InterviewSession
from app.services import practice,assessment_receipts as frozen


@pytest.mark.asyncio
@pytest.mark.parametrize("job,types",[("java-backend",list(practice.TYPES)),("web-frontend",["scenario"]),("web-frontend",["project","behavior"])])
async def test_independent_plans_and_atomic_submit(env,job,types):
    async with env.client() as c:
        await env.create_guest(c)
        create={"jobId":job,"allowProvider":True,"allowTeaching":True,"questionTypes":types}
        async def plan_of(sid):
            async with env.db() as db:
                sess=db.get(InterviewSession,sid); p=practice.plan(db,sess)
                assert p.payload["selectedTypes"]==types and p.payload["allowTeaching"]
                ids=[r["questionId"] for r in p.payload["steps"]]
                actual=list(db.scalars(select(SessionStep).where(SessionStep.session_id==sid).order_by(SessionStep.index)))
                assert [s.question_id for s in actual]==ids and len(set(ids))==5
                for step in actual:
                    q=db.get(Question,step.question_id)
                    assert q.job_id==job and q.question_type in types and q.bank_version==sess.question_bank_version
                return ids
        first=await env.post(c,"/api/v1/assessment/practice",json=create,key="one")
        assert first.status_code==201,first.text
        assert (await env.post(c,"/api/v1/assessment/practice",json=create,key="one")).json()==first.json()
        sid=first.json()["id"];ids=await plan_of(sid);snap=await env.snapshot(c,sid)
        assert snap["rubricVersion"]==practice.VERSION and snap["dimensions"]==[]
        nxt=await env.post(c,"/api/v1/assessment/practice",json=create,key="two")
        assert nxt.status_code==201 and nxt.json()["id"]!=sid
        assert not set(ids)&set(await plan_of(nxt.json()["id"]))
        assert await plan_of(sid)==ids
        assert (await env.snapshot(c,sid))==snap or (await env.snapshot(c,sid))["currentQuestionId"]==ids[0]
        url=f"/api/v1/interviews/{sid}/answers"
        a={"questionId":ids[0],"turn":snap["turn"],"expectedVersion":snap["version"],"modality":"text","finalText":"我会先确认边界，再说明验证手段。"}
        miss=await env.post(c,url,json=a); assert miss.status_code==422 and miss.json()["code"]=="PRACTICE_CONFIRM_REQUIRED"
        a["confirmForTeaching"]=True
        one=await env.post(c,url,json=a,key="one-answer");assert one.status_code==202,one.text
        assert (await env.post(c,url,json=a,key="one-answer")).json()==one.json()
        assert (await env.post(c,url,json={**a,"finalText":"其他原文"},key="one-answer")).status_code==409
        async with env.db() as db:
            sess=db.get(InterviewSession,sid);rows=list(db.scalars(select(SessionEvent).where(SessionEvent.session_id==sid)))
            assert not any(e.event_type in {frozen.CONFIRM,frozen.CLOSE,frozen.DELIVERY,frozen.PATH} for e in rows)
            marks=[e for e in rows if e.event_type==practice.CONFIRM];assert len(marks)==1 and practice.valid(marks[0],sess)
            m=marks[0].payload; reply=db.get(Message,m["messageId"]);prompt=db.get(Message,m["promptMessageId"])
            ans=db.get(Answer,m["answerId"]);ack=next(e for e in rows if e.id==m["acceptedEventId"])
            assert ack.event_type=="answer.accepted" and prompt.seq+1==reply.seq and m["answerSha256"]==ans.final_text_sha256
            assert ans.final_text==a["finalText"] and m["generationId"]==one.json()["generationId"]
        # Refuse false fairness receipt, allow an explicit, versioned revocation.
        endpt=f"/api/v1/interviews/{sid}/assessment/receipts"; v=one.json()["version"]
        assert (await env.post(c,endpt,json={"action":"close","expectedVersion":v,"reference":m["rootId"]})).status_code==409
        rr=await env.post(c,endpt,json={"action":"revoke","expectedVersion":v,"reference":m["messageId"],"digest":m["answerSha256"]})
        assert rr.status_code==200,rr.text


@pytest.mark.asyncio
async def test_question_type_validation_and_consent(env):
    async with env.client() as c:
        await env.create_guest(c);url="/api/v1/assessment/practice"
        body={"jobId":"web-frontend","allowProvider":True,"allowTeaching":True,"questionTypes":["technical"]}
        for changes in ({"questionTypes":[]},{"questionTypes":["bogus"]},{"questionTypes":["scenario","scenario"]},{"allowTeaching":False},{"allowProvider":False}):
            bad=await env.post(c,url,json={**body,**changes},key=uuid.uuid4().hex)
            assert bad.status_code==422,bad.text
        async with env.db() as db:
            assert not list(db.scalars(select(InterviewSession)))
