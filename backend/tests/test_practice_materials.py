"""R15 ordinary practice: official local workbook/SQLite/RAG, real worker/HTTP serialization, no external provider."""
import json
import pytest
from app.models import KnowledgeChunk,KnowledgeDocument,Question,SessionSnapshot,ReportVersion
from sqlalchemy import select
from app.services import practice_materials as m, practice_teaching_parts as parts
from test_practice_score_map import REQ,BASE,KEY,FULL,adapter
from test_practice_teaching import submit,end
from test_practice_teaching_parts import question


async def start(env,c,job):
    await env.create_guest(c)
    res=await env.post(c,BASE,json={**REQ,"jobId":job,"practiceMaterialsVersion":m.VERSION})
    assert res.status_code==201,res.text
    return res.json()["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("job",["java-backend","web-frontend"])
async def test_official_role_points_and_real_chunks_in_both_wire_paths(env,monkeypatch,job):
    async with env.client() as c:
        sid=await start(env,c,job);base=f"/api/v1/interviews/{sid}"
        state=await env.snapshot(c,sid);root=state["currentQuestionId"]
        await submit(env,c,sid,"这是主问题的已确认完整回答，专供合成测试。")
        assert await env.drain_worker()==1
        state=await env.snapshot(c,sid)
        assert state["currentQuestionId"]!=root
        await submit(env,c,sid,"这是追问的独立已确认答复，不代表任何真实用户。")
        fin=await end(env,c,sid)
        async with env.db() as db:
            snap=db.get(SessionSnapshot,fin["snapshotId"]);official=db.get(Question,root)
            frozen=next(i for i in snap.payload["questions"] if i["id"]==root)
            assert frozen["scoringPoints"]==official.scoring_points and official.job_id==job
            points,version=official.scoring_points,snap.knowledge_version
        calls=[]; seen=[]
        async def model(data,wire):
            calls.append(data["kind"])
            assert data["roleGuidance"]==m.ROLE_GUIDANCE[job]
            assert ("Java 后端" if job=="java-backend" else "Web 前端") in data["roleGuidance"]
            assert m.GUIDE in wire["messages"][0]["content"]
            isdim=data["kind"]=="dimension_scores"
            if not isdim: assert m.QUESTION_GUIDE in wire["messages"][0]["content"]
            qs=data["questions"] if isdim else [data["question"]]
            for item in qs:
                assert item["rootQuestionId"]==root and item["questionType"]=="technical"
                assert item["scoringPoints"]==points[:m.POINT_CHARS] and item["scoringPoints"]
                assert "rootQuestionText" not in item and "bankVersion" not in item
                assert item["retrievalStatus"]=="hit" and 1<=len(item["practiceSources"])<=m.SOURCE_LIMIT
                for src in item["practiceSources"]:
                    assert set(src)=={"chunkId","documentId","excerpt"}
                    assert 0<len(src["excerpt"])<=m.EXCERPT_CHARS
                    async with env.db() as db:
                        block=db.get(KnowledgeChunk,src["chunkId"]);doc=db.get(KnowledgeDocument,src["documentId"])
                        assert block and doc and block.document_id==doc.id and doc.job_id==block.job_id==job
                        assert block.version_id==version==doc.version_id and src["excerpt"] in block.text
                seen.append((data["kind"],item["questionScope"]))
            if isdim:
                if calls.count("dimension_scores")==1:
                    assert data["keys"]==KEY
                    return json.dumps({k:FULL[k] for k in KEY[:-1]}),"stop"
                assert data["keys"]==KEY[-1:]
                return json.dumps({KEY[-1]:FULL[KEY[-1]]}),"stop"
            return json.dumps(question(data["question"])),"stop"
        adapter(env,monkeypatch,model)
        assert await env.drain_worker()==1
        teaching=(await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert calls==["dimension_scores","question_feedback","question_feedback"],teaching
        assert seen==[("dimension_scores","main"),("dimension_scores","follow_up"),
                      ("question_feedback","main"),("question_feedback","follow_up")]
        assert teaching["parts"]["retryScope"]=="dimensions" and len(teaching["questions"])==2
        assert (await env.post(c,base+"/assessment/teaching/retry",json={"acknowledgeModelCall":True})).status_code==202
        assert await env.drain_worker()==1
        final=(await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert calls.count("dimension_scores")==2 and calls.count("question_feedback")==2
        assert [d["score"] for d in final["dimensions"]]==[FULL[k] for k in KEY]
        async with env.db() as db: assert not db.scalars(select(ReportVersion)).all()


@pytest.mark.asyncio
async def test_post_freeze_bank_points_drift_never_goes_to_model(env,monkeypatch):
    async with env.client() as c:
        sid=await start(env,c,"java-backend");base=f"/api/v1/interviews/{sid}"
        qid=(await env.snapshot(c,sid))["currentQuestionId"]
        await submit(env,c,sid,"核对冻结时间点的题库评分点。")
        await end(env,c,sid)
        async with env.db() as db:
            db.get(Question,qid).scoring_points+=" changed";db.commit()
        calls=[]
        async def no_call(data,wire):calls.append(data["kind"]);return "{}","stop"
        adapter(env,monkeypatch,no_call)
        await env.drain_worker()
        dto=(await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert dto["reason"]=="AUTHORITY_CHANGED" and not calls


@pytest.mark.parametrize("status",["empty","unavailable","not_configured","unexpected"])
def test_non_hits_cannot_masquerade_as_kb_evidence(status):
    q={"questionId":"q","messageId":"m","question":"Q","answer":"A","referenceContext":"R",
       "questionType":"technical","questionScope":"main","rootQuestionId":"root","scoringPoints":"P",
       "retrievalStatus":status,"practiceSources":[{"documentId":"fake","chunkId":"fake","excerpt":"must not appear"}]}
    for ids in (False,True):
        result=m.row_payload(q,"java-backend",with_ids=ids)
        assert result["practiceSources"]==[] and result["retrievalStatus"]==(status if status!="unexpected" else "unavailable")


def test_only_bounded_verbatim_materials_and_answer_quote_accepted():
    q={"questionId":"q","messageId":"m","question":"Q","answer":"源"*100,"referenceContext":"R"*1000,
       "questionType":"technical","questionScope":"main","rootQuestionId":"root","scoringPoints":"P"*1000,
       "retrievalStatus":"hit","practiceSources":[{"documentId":"d","chunkId":"c","excerpt":"片"*900}
       for _ in range(3)]}
    r=m.row_payload(q,"web-frontend",with_ids=True)
    assert len(r["practiceSources"])==2 and len(r["practiceSources"][0]["excerpt"])==m.EXCERPT_CHARS
    assert r["referenceContext"]==q["referenceContext"][:m.REFERENCE_CHARS]
    assert r["scoringPoints"]==q["scoringPoints"][:m.POINT_CHARS]
    q["practiceSources"][0]["jobId"]="java-backend";q["practiceSources"]=q["practiceSources"][:1]
    assert m.row_payload(q,"web-frontend",with_ids=True)["retrievalStatus"]=="unavailable"
    q["answer"]="唯一原话。"
    sample=question(q);p={"practiceMaterialsVersion":m.VERSION,"questions":[q]}
    assert parts._extract(sample,p,"q:m")==sample
    assert parts._extract({**sample,"quote":"这段只在知识库里"},p,"q:m") is None
    # Shortness is a writing target, not a new publication gate relative to R14.
    longer={**sample,"nextStep":"一"*46}
    assert parts._extract(longer,p,"q:m")==longer


@pytest.mark.asyncio
async def test_revoke_while_local_retrieval_awaits_no_provider_disclosure(env,monkeypatch):
    from app.services import practice_retrieval
    from app.ids import sha256_text
    async with env.client() as c:
        sid=await start(env,c,"web-frontend");base=f"/api/v1/interviews/{sid}"
        txt="撤回与检索并发的测试文字。";sub=await submit(env,c,sid,txt);done=await end(env,c,sid)
        events=[]
        async def revoked(worker,packet,key,cache,lease):
            events.append("lookup")
            res=await env.post(c,base+"/assessment/receipts",json={"action":"revoke","reference":sub["messageId"],
                "digest":sha256_text(txt),"expectedVersion":done["version"]})
            assert res.status_code==200
            return packet
        async def deny(data,wire):events.append("model");return "{}","stop"
        monkeypatch.setattr(practice_retrieval,"enrich",revoked)
        adapter(env,monkeypatch,deny);await env.drain_worker()
        assert events==["lookup"]
        dto=(await c.get(base+"/assessment/feedback")).json()["teaching"]
        assert dto["reason"]=="AUTHORITY_CHANGED"
