"""R15 model material gates: no network embedding, no out-of-scope chunks, no fake hits."""
import asyncio
from types import SimpleNamespace as NS
import pytest
from app.models import KnowledgeChunk, KnowledgeDocument
from app.rag.embeddings import LocalHashEmbedder
from app.services.practice_retrieval import _record, enrich

P = {"sessionId":"example", "jobId":"java-backend","bankVersion":"b", "knowledgeVersion":"v",
     "practiceMaterialsVersion":"role-rag-v1","questions":[{"rootQuestionId":"JAVA_001","messageId":"m",
     "rootQuestionText":"Synthetic public bank question","answer":"synthetic separate reply"}]}


def test_network_provider_never_invoked_and_old_packets_untouched():
    class Other:
        async def embed_texts(self, items):
            raise AssertionError("must not dispatch")
    w = NS(rag=NS(embedder=Other()))
    out = asyncio.run(enrich(w,P,"dimensions",{},None))
    assert out["questions"][0]["retrievalStatus"] == "not_configured"
    assert "retrievalStatus" not in P["questions"][0]
    old = {**P,"practiceMaterialsVersion":None}
    assert asyncio.run(enrich(w,old,"dimensions",{},None)) is old


def test_read_failure_marks_unavailable_never_hit():
    async def broken(fn):
        raise OSError("offline fixture")
    w = NS(rag=NS(embedder=LocalHashEmbedder()),_db_call=broken)
    out=asyncio.run(enrich(w,P,"dimensions",{},None))["questions"][0]
    assert (out["retrievalStatus"],out["practiceSources"]) == ("unavailable",[])


@pytest.mark.parametrize("field,bad", [("job_id","web-frontend"),("version_id","other"),
                         ("questionId","JAVA_002"),("bankVersion","other"),("contentHash","different")])
def test_filters_reject_wrong_scope_before_recording_or_exposing(field,bad):
    chunk=NS(id="chunk",document_id="doc",job_id=P["jobId"],version_id="v",content_hash="exact",text="test reference")
    doc=NS(id="doc",job_id=P["jobId"],version_id="v",source_type="question_bank",meta={"questionId":"JAVA_001","bankVersion":"b"})
    hit={"chunkId":"chunk","documentId":"doc","jobId":P["jobId"],"knowledgeVersion":"v","contentHash":"exact"}
    if field in doc.meta:doc.meta[field]=bad
    elif field=="contentHash":hit[field]=bad
    else:setattr(doc,field,bad)
    db=NS(get=lambda cls,ident:({KnowledgeChunk:chunk,KnowledgeDocument:doc})[cls])
    recorded=[]
    rag=NS(record_search=lambda db,c:recorded.append(c["hits"]))
    assert _record(db,rag,{"hits":[hit]},P,"JAVA_001") == ("empty",[])
    assert recorded == [[]]
