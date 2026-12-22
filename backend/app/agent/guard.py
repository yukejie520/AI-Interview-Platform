"""Independent Hallucination Guard for report claims.

Layer 1 is deterministic: ownership, snapshot membership, exact quote offset,
rubric membership and immutable evidence re-fetch/hash checks.
Layer 2 is independent semantic verification: a separate LLM call that never
sees the evaluator rationale/scores, or a fresh re-run of deterministic rules.
"""
from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import SessionProvider
from ..ids import new_id, now_ms
from ..llm import LLMClient, LLMError
from ..models import Claim, ClaimEvidence, SessionSnapshot, VerificationRecord
from ..rag.service import RagService
from .evaluator import report_session_job
from .rules import rule_assess

ALLOWED_STATUSES = {"MET", "PARTIAL", "INCORRECT", "NOT_OBSERVED", "INSUFFICIENT"}
ALLOWED_VERDICTS = {"supported", "contradicted", "insufficient"}


def _question_for_answer(payload: dict[str, Any], msg: dict[str, Any]) -> dict[str, Any] | None:
    step = next((s for s in payload.get("steps", []) if s.get("index") == msg.get("mainIndex")), None)
    if step is None:
        return None
    return next((q for q in payload.get("questions", []) if q.get("id") == step.get("questionId")), None)


def _deterministic_checks(
    db: Session,
    rag: RagService,
    snapshot: SessionSnapshot,
    claim: Claim,
    msg: dict[str, Any] | None,
    criterion: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    payload = snapshot.payload
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    add("claim_in_snapshot_session", claim.session_id == snapshot.session_id)

    add("proposed_status_allowed", claim.proposed_status in ALLOWED_STATUSES, str(claim.proposed_status))
    add("criterion_exists", criterion is not None, str(claim.criterion_id))
    if criterion is not None:
        add("criterion_dimension_matches", criterion.get("dimensionKey") == claim.dimension_key)
        add("criterion_type_matches", criterion.get("id") == claim.criterion_id)
    add("candidate_message_exists", msg is not None and msg.get("role") == "candidate")
    if msg is not None:
        text = msg.get("finalText") or msg.get("text") or ""
        add("message_within_through_seq", int(msg.get("seq") or 0) <= int(snapshot.through_seq))
        offsets_ok = isinstance(claim.quote_start, int) and isinstance(claim.quote_end, int) and 0 <= claim.quote_start < claim.quote_end <= len(text)
        add("quote_offsets_valid", offsets_ok)
        add(
            "quote_exact_match",
            offsets_ok and bool(claim.quote) and text[claim.quote_start : claim.quote_end] == claim.quote,
            f"start={claim.quote_start}, end={claim.quote_end}",
        )

    evidence_rows = list(db.execute(select(ClaimEvidence).where(ClaimEvidence.claim_id == claim.id)).scalars().all())
    evidence_ok = True
    evidence_details: list[str] = []
    for ce in evidence_rows:
        refetched = rag.refetch_evidence(db, ce.chunk_id, snapshot.knowledge_version)
        same = (
            refetched is not None
            and refetched["chunkId"] == ce.chunk_id
            and refetched["documentId"] == ce.document_id
            and refetched["knowledgeVersion"] == ce.knowledge_version == snapshot.knowledge_version
            and refetched["contentHash"] == ce.chunk_hash
            and refetched["jobId"] in (report_session_job(payload), "common")
        )
        if not same:
            evidence_ok = False
            evidence_details.append(f"chunk verification failed: {ce.chunk_id}")
    add("knowledge_evidence_refetch_valid", evidence_ok, "; ".join(evidence_details))
    return checks


def _rule_layer(claim: Claim, criterion: dict[str, Any], msg: dict[str, Any], qdata: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    text = msg.get("finalText") or msg.get("text") or ""
    assessment = rule_assess(criterion, text, qdata)
    independent = assessment["status"]
    proposed = claim.proposed_status
    if proposed == "INCORRECT":
        verdict = "contradicted"  # no accepted contrary-evidence path in v1
    elif proposed in ("INSUFFICIENT", "NOT_OBSERVED"):
        verdict = "insufficient" if independent in ("INSUFFICIENT", "NOT_OBSERVED") else "contradicted"
    elif proposed in ("MET", "PARTIAL"):
        if independent == proposed:
            verdict = "supported"
        elif independent == "INSUFFICIENT":
            verdict = "insufficient"
        else:
            verdict = "contradicted"
    else:
        verdict = "contradicted"
    details = {
        "independentStatus": independent,
        "coverage": assessment.get("coverage"),
        "matched": assessment.get("matched"),
        "reason": assessment.get("reason"),
    }
    return verdict, details


async def _llm_layer(
    settings: Settings,
    llm: LLMClient,
    items: list[dict[str, Any]],
) -> tuple[dict[str, str] | None, dict[str, Any]]:
    started = time.perf_counter()
    call_id = new_id("vcall")
    if not items:
        return {}, {"callId": call_id, "latencyMs": 0}
    user = json.dumps(
        {
            "task": "independently_verify_report_claim_statuses",
            "rules": "根据 rawAnswer 与冻结的题库参考判断 proposedStatus 是否有充分支持。忽略任何分数。只返回每个 claimId 的 verdict。",
            "allowedVerdicts": ["supported", "contradicted", "insufficient"],
            "meaning": {
                "supported": "回答原文足以支持该 proposedStatus",
                "contradicted": "该 proposedStatus 与回答原文或参考答案冲突",
                "insufficient": "回答内容不足，不能确认该 proposedStatus",
            },
            "items": items,
        },
        ensure_ascii=False,
    )
    try:
        payload = await llm.chat_json(
            system="你是独立核验员，不参与出题或评估。不得相信 proposedStatus，必须回到 rawAnswer 原文和官方参考独立判断。"
            "只返回 JSON: {\"results\":[{\"claimId\":\"...\",\"verdict\":\"supported|contradicted|insufficient\"}]}。",
            user=user,
            temperature=0.0,
        )
    except LLMError as exc:
        return None, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000), "error": f"{exc.code}: {exc.message}"}
    except Exception as exc:
        return None, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000), "error": f"unexpected: {exc}"}
    rows = payload.get("results")
    expected_ids = {item["claimId"] for item in items}
    if not isinstance(rows, list) or len(rows) != len(items):
        return None, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000), "error": "invalid results shape"}
    out: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict) or set(row.keys()) != {"claimId", "verdict"}:
            return None, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000), "error": "invalid result keys"}
        cid = row.get("claimId")
        verdict = row.get("verdict")
        if cid not in expected_ids or cid in out or verdict not in ALLOWED_VERDICTS:
            return None, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000), "error": "invalid claimId or verdict"}
        out[cid] = verdict
    if set(out) != expected_ids:
        return None, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000), "error": "missing claim ids"}
    return out, {"callId": call_id, "latencyMs": int((time.perf_counter() - started) * 1000)}


def _prepare_claims_for_verification(
    db: Session,
    rag: RagService,
    snapshot: SessionSnapshot,
    report_id: str,
    claims: list[Claim],
) -> list[dict[str, Any]]:
    payload = snapshot.payload
    messages = {m["messageId"]: m for m in payload.get("messages", [])}
    criteria = {c["id"]: c for c in (payload.get("rubric") or {}).get("criteria", [])}
    prepared: list[dict[str, Any]] = []
    for claim in claims:
        msg = messages.get(claim.answer_message_id or "")
        criterion = criteria.get(claim.criterion_id or "")
        checks = _deterministic_checks(db, rag, snapshot, claim, msg, criterion)
        checks.insert(1, {"name": "claim_belongs_to_report", "passed": claim.report_id == report_id, "detail": report_id})
        deterministic_ok = all(c["passed"] for c in checks)
        qdata = _question_for_answer(payload, msg) if msg is not None else None
        rule_verdict: str | None = None
        rule_details: dict[str, Any] = {}
        if msg is not None and criterion is not None and qdata is not None:
            rule_verdict, rule_details = _rule_layer(claim, criterion, msg, qdata)
        prepared.append(
            {
                "claim": claim,
                "msg": msg,
                "criterion": criterion,
                "qdata": qdata,
                "checks": checks,
                "deterministicOk": deterministic_ok,
                "ruleVerdict": rule_verdict,
                "ruleDetails": rule_details,
            }
        )
    return prepared


def _llm_items(prepared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = []
    for p in prepared:
        claim, msg, crit, q = p["claim"], p["msg"], p["criterion"], p["qdata"]
        if msg is None or crit is None or q is None or not p["deterministicOk"] or p["ruleVerdict"] == "contradicted":
            continue
        items.append(
            {
                "claimId": claim.id,
                "criterionId": crit["id"],
                "criterionLabel": crit["label"],
                "criterionDescription": crit.get("description"),
                "question": q.get("question"),
                "referenceAnswer": (q.get("referenceAnswer") or "")[:1800],
                "scoringPoints": (q.get("scoringPoints") or "")[:1200],
                "questionType": q.get("questionType"),
                "rawAnswer": (msg.get("finalText") or msg.get("text") or "")[:3000],
                "quote": claim.quote,
                "proposedStatus": claim.proposed_status,
            }
        )
    return items


def _build_verification_records(
    settings: Settings,
    prepared: list[dict[str, Any]],
    report_id: str,
    *,
    use_llm: bool,
    llm_verdicts: dict[str, str] | None,
    llm_meta: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    records_data: list[dict[str, Any]] = []
    for p in prepared:
        claim = p["claim"]
        method = "deterministic" if not p["deterministicOk"] else ("rule" if (p["ruleVerdict"] == "contradicted" or not use_llm) else "llm_independent")
        status = "completed"
        verdict: str | None
        rationale = ""
        if not p["deterministicOk"]:
            verdict = "contradicted"
            rationale = "确定性引用/归属/证据校验失败：" + "; ".join(c["name"] for c in p["checks"] if not c["passed"])
        elif p["ruleVerdict"] == "contradicted":
            verdict = "contradicted"
            rationale = "独立规则复算否定了评估草稿状态"
        elif use_llm:
            if llm_verdicts is None:
                status = "failed"
                verdict = None
                rationale = "独立核验模型调用或结果校验失败：" + str(llm_meta.get("error") or "unknown")
            elif claim.id not in llm_verdicts:
                verdict = p["ruleVerdict"]
                rationale = str(p["ruleDetails"].get("reason") or "")
            else:
                verdict = llm_verdicts[claim.id]
                if p["ruleVerdict"] == "insufficient":
                    verdict = "insufficient"
                rationale = str(p["ruleDetails"].get("reason") or "independent verification completed")
        else:
            verdict = p["ruleVerdict"] or "insufficient"
            rationale = str(p["ruleDetails"].get("reason") or "")
        records_data.append(
            {
                "id": new_id("ver"),
                "claim_id": claim.id,
                "report_id": report_id,
                "method": method,
                "status": status,
                "verdict": verdict,
                "independent_status": p["ruleDetails"].get("independentStatus"),
                "rationale": rationale,
                "checks": {"deterministic": p["checks"], "rule": p["ruleDetails"], "llm": llm_meta if use_llm else None},
                "verifier_provider": settings.llm_provider if use_llm else "local-rule",
                "verifier_model": settings.llm_model if use_llm else "rubric-rule-v1",
                "call_id": llm_meta.get("callId") if use_llm else None,
                "latency_ms": llm_meta.get("latencyMs") if use_llm else None,
                "created_at": now_ms(),
            }
        )
    summary = {
        "total": len(records_data),
        "supported": sum(1 for r in records_data if r["status"] == "completed" and r["verdict"] == "supported"),
        "contradicted": sum(1 for r in records_data if r["status"] == "completed" and r["verdict"] == "contradicted"),
        "insufficient": sum(1 for r in records_data if r["status"] == "completed" and r["verdict"] == "insufficient"),
        "failed": sum(1 for r in records_data if r["status"] == "failed"),
        "verificationIds": [r["id"] for r in records_data],
        "method": "llm_independent" if use_llm else "rule",
    }
    return records_data, summary, summary["failed"] == 0 and summary["contradicted"] == 0


async def _verify_claims_legacy(
    db: Session,
    settings: Settings,
    llm: LLMClient,
    rag: RagService,
    snapshot: SessionSnapshot,
    report_id: str,
    claims: list[Claim],
) -> dict[str, Any]:
    prepared = _prepare_claims_for_verification(db, rag, snapshot, report_id, claims)
    llm_verdicts: dict[str, str] | None = None
    llm_meta: dict[str, Any] = {}
    use_llm = bool(settings.has_llm and prepared)
    if use_llm:
        llm_verdicts, llm_meta = await _llm_layer(settings, llm, _llm_items(prepared))
    records_data, summary, ok = _build_verification_records(
        settings,
        prepared,
        report_id,
        use_llm=use_llm,
        llm_verdicts=llm_verdicts,
        llm_meta=llm_meta,
    )
    records: list[VerificationRecord] = []
    for item in records_data:
        rec = VerificationRecord(**item)
        db.add(rec)
        records.append(rec)
    db.flush()
    return {
        "summary": summary,
        "records": records,
        "recordsByClaim": {r.claim_id: r for r in records},
        "ok": ok,
    }


async def _verify_claims_short(
    provider: SessionProvider,
    settings: Settings,
    llm: LLMClient,
    rag: RagService,
    snapshot: SessionSnapshot,
    report_id: str,
    claims: list[Claim],
) -> dict[str, Any]:
    """Short-transaction verification: no DB session is held during LLM await."""
    prepared = await provider.run_read(
        lambda read_db: _prepare_claims_for_verification(read_db, rag, snapshot, report_id, claims)
    )

    llm_verdicts: dict[str, str] | None = None
    llm_meta: dict[str, Any] = {}
    use_llm = bool(settings.has_llm and prepared)
    if use_llm:
        llm_verdicts, llm_meta = await _llm_layer(settings, llm, _llm_items(prepared))

    records_data, summary, ok = _build_verification_records(
        settings,
        prepared,
        report_id,
        use_llm=use_llm,
        llm_verdicts=llm_verdicts,
        llm_meta=llm_meta,
    )

    def persist(db: Session) -> list[VerificationRecord]:
        created: list[VerificationRecord] = []
        for item in records_data:
            rec = VerificationRecord(**item)
            db.add(rec)
            created.append(rec)
        db.flush()
        return created

    records = await provider.run_write(persist) if records_data else []
    return {
        "summary": summary,
        "records": records,
        "recordsByClaim": {r.claim_id: r for r in records},
        "ok": ok,
    }


async def verify_claims(
    db: Session | SessionProvider,
    settings: Settings,
    llm: LLMClient,
    rag: RagService,
    snapshot: SessionSnapshot,
    report_id: str,
    claims: list[Claim],
) -> dict[str, Any]:
    if isinstance(db, SessionProvider):
        return await _verify_claims_short(db, settings, llm, rag, snapshot, report_id, claims)
    return await _verify_claims_legacy(db, settings, llm, rag, snapshot, report_id, claims)
