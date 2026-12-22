"""Final report assembler and publication gate.

A ReportVersion is created only after claims passed independent verification.
Every strength/weakness/suggestion is tied to a supported claim id. The final
publish is a single transaction performed by the worker.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ids import new_id, now_ms, sha256_json
from ..models import Claim, ClaimEvidence, Report, ReportVersion, SessionSnapshot


class ReportAssemblyError(RuntimeError):
    pass


def _evidence_map(db: Session, claim_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not claim_ids:
        return {}
    rows = list(db.execute(select(ClaimEvidence).where(ClaimEvidence.claim_id.in_(claim_ids))).scalars().all())
    out: dict[str, list[dict[str, Any]]] = {}
    for ce in rows:
        out.setdefault(ce.claim_id, []).append(
            {
                "chunkId": ce.chunk_id,
                "documentId": ce.document_id,
                "knowledgeVersion": ce.knowledge_version,
                "chunkHash": ce.chunk_hash,
                "locator": ce.locator,
                "supportType": ce.support_type,
                "score": ce.score,
            }
        )
    return out


def assemble_and_publish(
    db: Session,
    report: Report,
    snapshot: SessionSnapshot,
    rubric: dict[str, Any],
    claims: list[Claim],
    verification: dict[str, Any],
    scoring: dict[str, Any],
) -> ReportVersion:
    records_by_claim = verification["recordsByClaim"]
    supported = [
        c for c in claims
        if (rec := records_by_claim.get(c.id)) is not None and rec.status == "completed" and rec.verdict == "supported"
    ]
    supported_ids = {c.id for c in supported}
    if not supported:
        raise ReportAssemblyError("没有通过独立核验的 claim，不能发布报告")
    claim_by_id = {c.id: c for c in supported}
    evidence_by_claim = _evidence_map(db, list(supported_ids))
    payload = snapshot.payload
    session_data = payload["session"]
    criteria_by_id = {c["id"]: c for c in rubric.get("criteria", [])}
    calc_dims = scoring["calculation"]["dimensions"]

    dims_out: list[dict[str, Any]] = []
    for dim in calc_dims:
        dim_claims = [claim_by_id[cid] for cid in dim["claimIds"] if cid in claim_by_id]
        evidence_ids: list[str] = []
        for cl in dim_claims:
            for ev in evidence_by_claim.get(cl.id, []):
                if ev["chunkId"] not in evidence_ids:
                    evidence_ids.append(ev["chunkId"])
        if dim["score"] is not None:
            rationale = "；".join(dict.fromkeys(cl.text for cl in dim_claims))
            if rationale and not rationale.endswith("。"):
                rationale += "。"
        else:
            rationale = "本场未获得达到覆盖阈值的可核验证据，该维度按空值处理，不按零分计算。"
        dims_out.append(
            {
                "key": dim["key"],
                "label": dim["label"],
                "score": dim["score"],
                "rationale": rationale,
                "messageIds": dim["messageIds"],
                "evidenceIds": evidence_ids,
                "claimIds": dim["claimIds"],
                "coverage": dim["coverage"],
                "coverageThreshold": dim["coverageThreshold"],
            }
        )

    expected_dim_keys = [d["key"] for d in rubric.get("dimensions", [])]
    if [d["key"] for d in dims_out] != expected_dim_keys or len(set(expected_dim_keys)) != len(expected_dim_keys):
        raise ReportAssemblyError("五维结果与量表维度不一致或存在重复维度")
    for d in dims_out:
        if d["score"] is not None and not (0 <= d["score"] <= 100):
            raise ReportAssemblyError("服务端分数超出 0–100 范围")
        if not set(d["claimIds"]).issubset(supported_ids):
            raise ReportAssemblyError("维度引用了未通过核验的 claim")

    strengths = [c.text for c in supported if c.proposed_status == "MET"]
    strength_ids = [c.id for c in supported if c.proposed_status == "MET"]
    weaknesses = [c.text for c in supported if c.proposed_status in ("PARTIAL", "INCORRECT")]
    weakness_ids = [c.id for c in supported if c.proposed_status in ("PARTIAL", "INCORRECT")]
    suggestions: list[dict[str, Any]] = []
    for c in supported:
        if c.proposed_status not in ("PARTIAL", "INCORRECT"):
            continue
        crit = criteria_by_id.get(c.criterion_id or "")
        if crit is None:
            raise ReportAssemblyError("建议引用的 criterion 不存在")
        suggestions.append(
            {
                "dimension": c.dimension_key,
                "action": f"针对「{crit['label']}」补充具体做法、条件与可复现例子。",
                "acceptance": f"后续回答能对照量表说明：{crit.get('description', crit['label'])}",
                "claimId": c.id,
            }
        )

    overall = scoring["overallScore"]
    if overall is None:
        summary = "本次面试已核验的证据覆盖不足，综合分不计算；未覆盖维度保持空值，不按零分处理。"
    else:
        summary = f"本次面试综合得分为 {overall} 分（百分制），下列结论仅引用通过独立核验的回答证据。"
    summary_ids = [c.id for c in supported]

    claims_out = []
    for c in supported:
        rec = records_by_claim[c.id]
        claims_out.append(
            {
                "claimId": c.id,
                "claimType": c.claim_type,
                "criterionId": c.criterion_id,
                "dimensionKey": c.dimension_key,
                "text": c.text,
                "status": c.proposed_status,
                "answerRefs": [
                    {
                        "messageId": c.answer_message_id,
                        "quote": c.quote,
                        "quoteStart": c.quote_start,
                        "quoteEnd": c.quote_end,
                    }
                ],
                "knowledgeRefs": evidence_by_claim.get(c.id, []),
                "verification": {
                    "verificationId": rec.id,
                    "method": rec.method,
                    "status": rec.status,
                    "verdict": rec.verdict,
                    "rationale": rec.rationale,
                },
            }
        )

    published_at = now_ms()
    content: dict[str, Any] = {
        "schemaVersion": "report-v0.2",
        "reportVersion": report.report_version,
        "reportId": report.id,
        "sessionId": report.session_id,
        "jobId": session_data["jobId"],
        "sessionVersion": report.session_version,
        "snapshotId": report.snapshot_id,
        "rubricVersion": report.rubric_version,
        "knowledgeVersion": report.knowledge_version,
        "generatedAt": published_at,
        "publishedAt": published_at,
        "status": "ready",
        "releaseStatus": "published",
        "scale": scoring["scale"],
        "overallScore": overall,
        "summary": summary,
        "summaryClaimIds": summary_ids,
        "dimensions": dims_out,
        "strengths": strengths,
        "strengthClaimIds": strength_ids,
        "weaknesses": weaknesses,
        "weaknessClaimIds": weakness_ids,
        "suggestions": suggestions,
        "claims": claims_out,
        "verificationSummary": verification["summary"],
        "scoringCalculation": scoring["calculation"],
    }

    # Hard invariants before anything is persisted as published.
    if len(strengths) != len(strength_ids) or len(weaknesses) != len(weakness_ids):
        raise ReportAssemblyError("结论与 claim 引用数量不一致")
    for s in suggestions:
        if s.get("claimId") not in supported_ids:
            raise ReportAssemblyError("建议未绑定已核验 claim")
    for cid in content["summaryClaimIds"]:
        if cid not in supported_ids:
            raise ReportAssemblyError("摘要引用了未核验 claim")

    content_hash = sha256_json(content)
    content["integrity"] = {"algorithm": "sha256", "contentHash": content_hash}
    rv = ReportVersion(
        id=new_id("rv"),
        report_id=report.id,
        version=report.report_version,
        snapshot_id=report.snapshot_id or snapshot.id,
        status="published",
        content=content,
        content_hash=content_hash,
        verification_summary=verification["summary"],
        created_at=published_at,
        published_at=published_at,
    )
    db.add(rv)
    report.status = "ready"
    report.verification_summary = verification["summary"]
    report.published_at = published_at
    report.updated_at = published_at
    db.flush()
    return rv
