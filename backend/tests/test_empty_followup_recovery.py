"""Isolated local SQL/HTTP/Worker tests; no supplier calls."""
import pytest
from sqlalchemy import select
from app.llm import LLMError
from app.models import Answer, BackgroundTask, Generation, SessionEvent
from app.services import decision_service as service


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["second_empty", "retry_ok", "nonempty_invalid", "direct_continue", "truncated", "shape", "empty_typed", "bad_syntax", "unsafe"])
async def test_answer_generation_empty_response(env, monkeypatch, case):
    final = service.finalize_decision
    calls = []
    async def fixture(settings, client, options, **kw):
        if kw["trigger_type"] == "continue_plan":
            return await final(settings, client, options, **kw)
        calls.append(kw["generation_id"])
        if case == "retry_ok" and len(calls) == 2:
            # Controlled success of explicit retry, without any external request.
            return await final(settings, client, options, **kw)
        diagnostic = "模型输出的 JSON 格式非法" if case == "nonempty_invalid" else "模型未返回 JSON 内容"
        code = {"truncated": "MODEL_OUTPUT_TRUNCATED", "shape": "MODEL_OUTPUT_SHAPE",
                "empty_typed": "MODEL_OUTPUT_EMPTY", "bad_syntax": "MODEL_OUTPUT_MALFORMED",
                "unsafe": "MODEL_OUTPUT_REFUSED"}.get(case, "MODEL_INVALID_JSON")
        raise LLMError(code, diagnostic, retryable=False)
    monkeypatch.setattr(service, "finalize_decision", fixture)
    async with env.client() as c:
        await env.create_guest(c)
        sid=(await env.create_interview(c,job_id="web-frontend"))["id"]
        base=f"/api/v1/interviews/{sid}/generations/"
        receipt=await env.submit_answer(c,sid,text="已读取问题；这是这场测试实际提交并保留的回答。")
        src=receipt["generationId"]
        assert await env.drain_worker()==1
        assert len(calls)==1
        st=await env.snapshot(c,sid); assert st["generationId"]==(None if case=="unsafe" else src) and st["status"]=="generation_failed"
        rec=(await c.get(base+src)).json()
        async def act(gid,action,version,key):
            return await env.post(c,base+gid+"/"+action,json={"expectedVersion":version},key=key)
        if case=="unsafe":
            assert "emptyReplyRecovery" not in rec
            for action in ("continue-plan","retry"):
                assert (await act(src,action,st["version"],"deny-"+action)).status_code==409
            return
        assert rec["emptyReplyRecovery"]=={"canRetry":True,"canContinue":True}
        # No false delivery/receipt from a GET, duplicate initial button click, or reload.
        assert (await c.get(base+src)).status_code==200 and len(calls)==1
        current=src
        if case!="direct_continue":
            ret=await act(src,"retry",st["version"],"retry-original")
            assert ret.status_code==202,ret.text
            assert (await act(src,"retry",st["version"],"retry-original")).json()==ret.json()
            assert (await act(src,"retry",st["version"],"another-key")).status_code==409
            current=ret.json()["generationId"]; assert await env.drain_worker()==1
            assert len(calls)==2
            st=await env.snapshot(c,sid)
            if case=="retry_ok":
                assert st["status"]=="awaiting_answer"
                assert st["answered"]==1 and st["skipped"]==0
                return
            assert (await c.get(base+current)).json()["emptyReplyRecovery"]=={"canRetry":False,"canContinue":True}
            assert (await act(current,"retry",st["version"],"would-pay-again")).status_code==409
        ret=await act(current,"continue-plan",st["version"],"advance")
        assert ret.status_code==202,ret.text
        assert (await act(current,"continue-plan",st["version"],"advance")).json()==ret.json()
        assert (await act(current,"continue-plan",st["version"],"other")).status_code==409
        assert await env.drain_worker()==1
        now=await env.snapshot(c,sid)
        assert now["current"]==st["current"]+1 and now["status"]=="awaiting_answer"
        assert now["answered"]==1 and now["skipped"]==0 and now["turn"]==st["turn"]
        assert len(calls)==(1 if case=="direct_continue" else 2)
        async with env.db() as db:
            g=db.get(Generation,ret.json()["generationId"])
            assert g.trigger_type=="continue_plan" and g.retry_of==current and g.decision=="next_question"
            assert len(list(db.scalars(select(Answer).where(Answer.session_id==sid))))==1
            assert len(list(db.scalars(select(SessionEvent).where(SessionEvent.session_id==sid,SessionEvent.event_type=="reply.follow_up_waived"))))==1
            assert len(list(db.scalars(select(BackgroundTask).where(BackgroundTask.ref_id==g.id))))==1
