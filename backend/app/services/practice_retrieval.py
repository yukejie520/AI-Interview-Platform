"""Lookup fixed bank questions against the actual local index, outside model/DB transactions."""
import logging
from ..models import KnowledgeChunk, KnowledgeDocument
from ..rag.embeddings import LocalHashEmbedder

logger = logging.getLogger(__name__)
VERSION = "role-rag-v1"


def _excerpt(text):
    for marker in ("【参考答案／思路】", "【评分要点】"):
        _, found, body = text.partition(marker)
        if found and body.strip():
            return body.strip()[:120]
    return text.strip()[:120]


def _record(db, rag, completed, packet, root):
    # Hybrid retrieval initially includes role and common documents. Admit only
    # the requested bank version, exact role and the original parent question.
    allowed, sources = [], []
    for h in completed["hits"]:
        if h.get("jobId") != packet["jobId"] or h.get("knowledgeVersion") != packet["knowledgeVersion"]:
            continue
        c = db.get(KnowledgeChunk, h["chunkId"])
        d = db.get(KnowledgeDocument, h["documentId"])
        if not (c and d and c.document_id == d.id and c.content_hash == h.get("contentHash")
                and c.job_id == d.job_id == packet["jobId"]
                and c.version_id == d.version_id == packet["knowledgeVersion"]
                and d.source_type == "question_bank" and isinstance(d.meta, dict)
                and d.meta.get("questionId") == root and d.meta.get("bankVersion") == packet["bankVersion"]):
            continue
        excerpt = _excerpt(c.text)
        if not excerpt:
            continue
        allowed.append({**h, "excerpt": excerpt, "quote": excerpt})
        sources.append({"documentId": d.id, "chunkId": c.id, "excerpt": excerpt})
        if len(sources) == 2:
            break
    rag.record_search(db, {**completed, "hits": allowed})
    return ("hit" if sources else "empty"), sources


async def _lookup(worker, packet, question, lease):
    rag = getattr(worker, "rag", None)
    # Explicitly refuse external embedding providers even when configured.
    if type(getattr(rag, "embedder", None)) is not LocalHashEmbedder:
        return "not_configured", []
    root = question.get("rootQuestionId")
    question_text = question.get("rootQuestionText")
    if not (root and isinstance(question_text, str) and question_text.strip()
            and packet.get("knowledgeVersion") and packet.get("bankVersion")):
        return "unavailable", []
    def prepare():
        with worker.read_session_factory() as db:
            return rag.prepare_search(db, job_id=packet["jobId"], session_id=packet["sessionId"],
                                      knowledge_version=packet["knowledgeVersion"], question_id=root,
                                      query=f"{root} {question_text[:320]}", top_k=6)
    try:
        prepared = await worker._db_call(prepare)
        completed = await rag.complete_search(prepared)
        result = await worker._db_call(lambda: worker._fenced_write_tx(lease,
                   lambda db: _record(db, rag, completed, packet, root)))
        return result if result is not None else ("unavailable", [])
    except Exception as exc:
        # No question, answer, credentials, model output or DB connection detail in logs.
        logger.warning("Practice knowledge lookup unavailable (%s)", type(exc).__name__)
        return "unavailable", []


async def enrich(worker, packet, part_key, cache, lease):
    if packet.get("practiceMaterialsVersion") != VERSION:
        return packet
    rows = []
    for q in packet["questions"]:
        if part_key != "dimensions" and part_key != "q:" + q["messageId"]:
            rows.append(q)
            continue
        key = (packet["sessionId"], packet.get("knowledgeVersion"), packet.get("bankVersion"),
               packet["jobId"], q.get("rootQuestionId"))
        if key not in cache:
            cache[key] = await _lookup(worker, packet, q, lease)
        status, sources = cache[key]
        rows.append({**q, "retrievalStatus": status, "practiceSources": sources})
    return {**packet, "questions": rows}
