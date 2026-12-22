"""History is an owner-scoped projection, not a source of scores or new jobs."""
import pytest
from sqlalchemy import func, select
from app.models import Answer, BackgroundTask, InterviewSession, Message, Report, SessionEvent, ReportVersion

PATH = "/api/v1/interviews"


async def make_practice(env, c, job, types):
    res = await env.post(c,"/api/v1/assessment/practice",json={"jobId":job,"allowTeaching":True,
                         "allowProvider":True,"teachingPartsConsent":True,"questionTypes":types})
    assert res.status_code == 201
    return res.json()["id"]


async def close(env,c,sid,reason):
    snap=await env.snapshot(c,sid)
    res=await env.post(c,f"{PATH}/{sid}/end",json={"expectedVersion":snap["version"],"reason":reason})
    assert res.status_code==200


async def sizes(env):
    async with env.db() as db:
        return tuple(db.scalar(select(func.count()).select_from(t)) for t in
                     (InterviewSession,Answer,BackgroundTask,Message,Report,SessionEvent,ReportVersion))


@pytest.mark.asyncio
async def test_owner_finished_pages_and_no_side_effects(env):
    async with env.client() as a, env.client() as b, env.client() as anon:
        assert (await anon.get(PATH)).status_code==401
        await env.create_guest(a); await env.create_guest(b)
        assert (await a.get(PATH)).json()=={"items":[],"hasMore":False,"nextOffset":None}
        first=await make_practice(env,a,"web-frontend",["behavior","project"]);await close(env,a,first,"user")
        last=await make_practice(env,a,"java-backend",["technical"]);await close(env,a,last,"completed")
        other=await make_practice(env,b,"java-backend",["scenario"]);await close(env,b,other,"user")
        active=await make_practice(env,a,"web-frontend",["technical"])
        before=await sizes(env)
        p1=await a.get(PATH,params={"limit":1});p2=await a.get(PATH,params={"limit":1,"offset":1})
        assert 'no-store' in p1.headers['cache-control']
        assert p1.json()["hasMore"] and p1.json()["nextOffset"]==1
        assert p1.json()["items"][0]["sessionId"]==last and p2.json()["items"][0]["sessionId"]==first
        assert p2.json()["nextOffset"] is None and (await a.get(PATH,params={"offset":10})).json()["items"]==[]
        items=(await a.get(PATH)).json()["items"]
        assert {r["sessionId"] for r in items}=={first,last} and active not in str(items)
        assert items[0]["endedEarly"] is False and items[1]["endedEarly"] is True
        assert items[1]["questionTypes"]==["project","behavior"] and items[1]["endedAt"]>0
        assert all(r["teachingStatus"]=="unavailable" and r["formalReportStatus"] is None for r in items)
        assert all(set(r)=={"sessionId","jobId","questionTypes","endedAt","endedEarly","teachingStatus","formalReportStatus"} for r in items)
        assert [r["sessionId"] for r in (await b.get(PATH,params={"owner":first})).json()["items"]]==[other]
        assert (await b.get(f"{PATH}/{last}/assessment/feedback")).status_code==404
        assert (await anon.get(f"{PATH}/{last}/assessment/feedback")).status_code==401
        assert (await a.get(f"{PATH}/{last}/assessment/feedback")).status_code==200
        for params in ({"limit":0},{"limit":31},{"offset":-1}):
            assert (await a.get(PATH,params=params)).status_code==422
        assert await sizes(env)==before


@pytest.mark.asyncio
async def test_live_statuses_do_not_filter_out_session(env):
    async with env.client() as c:
        await env.create_guest(c)
        sid=await make_practice(env,c,"java-backend",["scenario"]); snap=await env.snapshot(c,sid)
        response=await env.post(c,f"{PATH}/{sid}/answers",json={"questionId":snap["currentQuestionId"],
            "turn":snap["turn"],"expectedVersion":snap["version"],"modality":"text",
            "finalText":"Private test answer, must not appear in history.","confirmForTeaching":True})
        assert response.status_code==202
        await close(env,c,sid,"user")
        async def status():
            res=await c.get(PATH); assert res.status_code==200
            assert "Private test answer" not in res.text
            [item]=res.json()["items"];assert item["sessionId"]==sid
            return item["teachingStatus"]
        assert await status()=="pending"
        # Synthetic stored progress for status-only projection; not proof of provider output.
        async def stored(qstate,dim,axes,done):
            async with env.db() as db:
                s=db.get(InterviewSession,sid);r=db.get(Report,s.report_id)
                r.verification_summary={"practiceTeachingParts":{"version":"r12-parts-v1","done":done,"slots":{
                    "q:synthetic":{"state":qstate},"dimensions":{"state":dim,"value":{"dimensions":[{}]*axes}}}}}
                db.commit()
        await stored("ready","failed",0,True);assert await status()=="partial"
        await stored("ready","ready",5,True);assert await status()=="ready"
        async with env.db() as db:
            s=db.get(InterviewSession,sid)
            db.add(SessionEvent(session_id=sid,event_type="assessment.answer_revoked.v1",version=s.version,payload={},created_at=s.ended_at+1))
            db.commit()
        assert await status()=="unavailable"
