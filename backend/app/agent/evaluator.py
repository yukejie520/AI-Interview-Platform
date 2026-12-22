"""Evaluation proposer: turns frozen answers into atomic, quote-backed claims.

This module never emits scores, verification verdicts or free-form final
conclusions. It only proposes statuses against rubric criteria and records
exact answer quotes plus retrievable knowledge references.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..config import Settings
from ..db import SessionProvider
from ..ids import new_id, now_ms
from ..models import Claim, ClaimEvidence, Report, SessionSnapshot
from ..rag.service import RagService
from .rules import rule_assess

_STATUS_RANK = {"MET": 3, "PARTIAL": 2, "INSUFFICIENT": 1, "NOT_OBSERVED": 0}
_STATUS_TEXT = {
    "MET": "已达到该评分要点",
    "PARTIAL": "部分达到该评分要点",
    "INSUFFICIENT": "当前回答不足以核验该评分要点",
    "NOT_OBSERVED": "未观察到该评分要点的回答证据",
    "INCORRECT": "回答与该评分要点存在冲突",
}


def _quote_span(text: str, matched: list[str]) -> tuple[str, int, int]:
    if not text:
        return "", 0, 0
    if len(text) <= 360:
        return text, 0, len(text)
    pos = -1
    for token in matched:
        found = text.find(token)
        if found >= 0:
            pos = found
            break
    if pos < 0:
        pos = 0
    start = max(0, min(pos - 80, len(text) - 300))
    end = min(len(text), start + 300)
    return text[start:end], start, end


def _eligible_answers(snapshot_payload: dict[str, Any], criterion: dict[str, Any]) -> list[dict[str, Any]]:
    allowed = set(criterion.get("questionTypes") or [])
    step_type_by_index = {s["index"]: s["questionType"] for s in snapshot_payload.get("steps", [])}
    answers = []
    for msg in snapshot_payload.get("messages", []):
        if msg.get("role") != "candidate":
            continue
        main_index = msg.get("mainIndex")
        if main_index is None or step_type_by_index.get(main_index) not in allowed:
            continue
        answers.append(msg)
    answers.sort(key=lambda m: m.get("seq", 0))
    return answers


def _question_map(snapshot_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {q["id"]: q for q in snapshot_payload.get("questions", [])}


def _question_for_answer(msg: dict[str, Any], step_by_index: dict[int, dict[str, Any]], qmap: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    step = step_by_index.get(msg.get("mainIndex"))
    if step is None:
        return None
    return qmap.get(step["questionId"])


async def _generate_claims_legacy(
    db: Session,
    settings: Settings,
    rag: RagService,
    snapshot: SessionSnapshot,
    report: Report,
) -> list[Claim]:
    payload = snapshot.payload
    rubric = payload.get("rubric") or {}
    criteria = rubric.get("criteria") or []
    qmap = _question_map(payload)
    step_by_index = {s["index"]: s for s in payload.get("steps", [])}
    knowledge_version = snapshot.knowledge_version or report.knowledge_version
    created: list[Claim] = []

    for criterion in criteria:
        candidates = _eligible_answers(payload, criterion)
        if not candidates:
            continue
        best: tuple[tuple[int, float, int], dict[str, Any], dict[str, Any], dict[str, Any]] | None = None
        for msg in candidates:
            qdata = _question_for_answer(msg, step_by_index, qmap)
            if qdata is None:
                continue
            assessment = rule_assess(criterion, msg.get("finalText") or msg.get("text") or "", qdata)
            rank = (_STATUS_RANK.get(assessment["status"], 0), float(assessment.get("coverage") or 0), int(msg.get("seq") or 0))
            if best is None or rank > best[0]:
                best = (rank, msg, qdata, assessment)
        if best is None:
            continue
        _rank, msg, qdata, assessment = best
        text = msg.get("finalText") or msg.get("text") or ""
        quote, qstart, qend = _quote_span(text, assessment.get("matched") or [])
        status = assessment["status"]
        claim = Claim(
            id=new_id("claim"),
            report_id=report.id,
            session_id=report.session_id,
            claim_type="evaluation",
            criterion_id=criterion["id"],
            dimension_key=criterion["dimensionKey"],
            text=f"{criterion['label']}：{_STATUS_TEXT.get(status, '证据不足')}",
            proposed_status=status,
            rationale=str(assessment.get("reason") or "")[:500],
            answer_message_id=msg["messageId"],
            quote=quote,
            quote_start=qstart,
            quote_end=qend,
            derived_from=[{"criterionId": criterion["id"], "answerMessageId": msg["messageId"], "ruleCoverage": assessment.get("coverage")}],
            created_at=now_ms(),
        )
        db.add(claim)
        db.flush()
        created.append(claim)

        # Attach retrievable knowledge context. Guard will re-fetch by chunk id
        # and verify the immutable hash/version rather than trusting this row.
        if knowledge_version:
            query = f"{qdata.get('question', '')}\n{text[:300]}"
            try:
                result = await rag.search(
                    db,
                    job_id=report_session_job(payload),
                    query=query[:2000],
                    top_k=2,
                    knowledge_version=knowledge_version,
                    session_id=report.session_id,
                    question_id=qdata.get("id"),
                )
                for item in result.get("items", []):
                    if item.get("knowledgeVersion") != knowledge_version:
                        continue
                    if item.get("jobId") not in (payload.get("session", {}).get("jobId"), "common"):
                        continue
                    db.add(
                        ClaimEvidence(
                            id=new_id("ce"),
                            claim_id=claim.id,
                            chunk_id=item["chunkId"],
                            document_id=item["documentId"],
                            knowledge_version=item["knowledgeVersion"],
                            chunk_hash=item["contentHash"],
                            quote=(item.get("quote") or item.get("excerpt") or "")[:500],
                            locator=item.get("locator"),
                            support_type="supports" if status in ("MET", "PARTIAL") else "context",
                            score=item.get("score"),
                            created_at=now_ms(),
                        )
                    )
            except Exception:
                # Retrieval outage does not fabricate evidence; the claim stays
                # with only its answer quote and Guard will decide sufficiency.
                pass
    db.flush()
    return created


def _build_claim_specs(
    payload: dict[str, Any],
    *,
    report_id: str,
    session_id: str,
    knowledge_version: str,
) -> list[dict[str, Any]]:
    rubric = payload.get("rubric") or {}
    criteria = rubric.get("criteria") or []
    qmap = _question_map(payload)
    step_by_index = {s["index"]: s for s in payload.get("steps", [])}
    specs: list[dict[str, Any]] = []
    for criterion in criteria:
        candidates = _eligible_answers(payload, criterion)
        if not candidates:
            continue
        best: tuple[tuple[int, float, int], dict[str, Any], dict[str, Any], dict[str, Any]] | None = None
        for msg in candidates:
            qdata = _question_for_answer(msg, step_by_index, qmap)
            if qdata is None:
                continue
            assessment = rule_assess(criterion, msg.get("finalText") or msg.get("text") or "", qdata)
            rank = (_STATUS_RANK.get(assessment["status"], 0), float(assessment.get("coverage") or 0), int(msg.get("seq") or 0))
            if best is None or rank > best[0]:
                best = (rank, msg, qdata, assessment)
        if best is None:
            continue
        _rank, msg, qdata, assessment = best
        text = msg.get("finalText") or msg.get("text") or ""
        quote, qstart, qend = _quote_span(text, assessment.get("matched") or [])
        status = assessment["status"]
        specs.append(
            {
                "id": new_id("claim"),
                "report_id": report_id,
                "session_id": session_id,
                "claim_type": "evaluation",
                "criterion_id": criterion["id"],
                "dimension_key": criterion["dimensionKey"],
                "text": f"{criterion['label']}：{_STATUS_TEXT.get(status, '证据不足')}",
                "proposed_status": status,
                "rationale": str(assessment.get("reason") or "")[:500],
                "answer_message_id": msg["messageId"],
                "quote": quote,
                "quote_start": qstart,
                "quote_end": qend,
                "derived_from": [
                    {
                        "criterionId": criterion["id"],
                        "answerMessageId": msg["messageId"],
                        "ruleCoverage": assessment.get("coverage"),
                    }
                ],
                "created_at": now_ms(),
                "query": f"{qdata.get('question', '')}\n{text[:300]}",
                "job_id": report_session_job(payload),
                "question_id": qdata.get("id"),
                "knowledge_version": knowledge_version,
                "status": status,
            }
        )
    return specs


async def _generate_claims_short(
    provider: SessionProvider,
    settings: Settings,
    rag: RagService,
    snapshot: Any,
    report: Any,
) -> list[Claim]:
    """Short-transaction claim generation: no DB session is held across awaits."""
    del settings
    payload = snapshot.payload
    knowledge_version = snapshot.knowledge_version or report.knowledge_version
    specs = _build_claim_specs(
        payload,
        report_id=report.id,
        session_id=report.session_id,
        knowledge_version=knowledge_version,
    )
    searches: dict[str, list[dict[str, Any]]] = {}
    for spec in specs:
        if not spec["knowledge_version"]:
            continue
        try:
            plan = await provider.run_read(
                lambda read_db, spec=spec: rag.prepare_search(
                    read_db,
                    job_id=spec["job_id"],
                    query=spec["query"][:2000],
                    top_k=2,
                    knowledge_version=spec["knowledge_version"],
                    session_id=report.session_id,
                    question_id=spec["question_id"],
                )
            )
            completed = await rag.complete_search(plan)
            searches.setdefault(spec["id"], []).append(completed)
        except Exception:
            # Retrieval outage does not fabricate evidence; the claim stays
            # with only its answer quote and Guard will decide sufficiency.
            continue

    def persist(db: Session) -> list[Claim]:
        created: list[Claim] = []
        for spec in specs:
            claim = Claim(
                id=spec["id"],
                report_id=spec["report_id"],
                session_id=spec["session_id"],
                claim_type=spec["claim_type"],
                criterion_id=spec["criterion_id"],
                dimension_key=spec["dimension_key"],
                text=spec["text"],
                proposed_status=spec["proposed_status"],
                rationale=spec["rationale"],
                answer_message_id=spec["answer_message_id"],
                quote=spec["quote"],
                quote_start=spec["quote_start"],
                quote_end=spec["quote_end"],
                derived_from=spec["derived_from"],
                created_at=spec["created_at"],
            )
            db.add(claim)
            for completed in searches.get(spec["id"], []):
                for item in completed.get("hits", []):
                    if item.get("knowledgeVersion") != spec["knowledge_version"]:
                        continue
                    if item.get("jobId") not in (spec["job_id"], "common"):
                        continue
                    db.add(
                        ClaimEvidence(
                            id=new_id("ce"),
                            claim_id=spec["id"],
                            chunk_id=item["chunkId"],
                            document_id=item["documentId"],
                            knowledge_version=item["knowledgeVersion"],
                            chunk_hash=item["contentHash"],
                            quote=(item.get("quote") or item.get("excerpt") or "")[:500],
                            locator=item.get("locator"),
                            support_type="supports" if spec["status"] in ("MET", "PARTIAL") else "context",
                            score=item.get("score"),
                            created_at=now_ms(),
                        )
                    )
                rag.record_search(db, completed)
            db.flush()
            created.append(claim)
        return created

    if not specs:
        return []
    return await provider.run_write(persist)


async def generate_claims(
    db: Session | SessionProvider,
    settings: Settings,
    rag: RagService,
    snapshot: Any,
    report: Any,
) -> list[Claim]:
    if isinstance(db, SessionProvider):
        return await _generate_claims_short(db, settings, rag, snapshot, report)
    return await _generate_claims_legacy(db, settings, rag, snapshot, report)


def report_session_job(payload: dict[str, Any]) -> str:
    return str(payload.get("session", {}).get("jobId") or "")
