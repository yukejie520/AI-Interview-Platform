"""Server-authoritative scoring.

Only claims with verification status completed AND verdict supported can enter
the calculation. Missing/insufficient evidence yields null, never zero.
"""
from __future__ import annotations

from typing import Any

from ..services.rubric import SCALE

STATUS_VALUE = {"MET": 1.0, "PARTIAL": 0.5, "INCORRECT": 0.0}


def score_report(
    rubric: dict[str, Any],
    claims: list[Any],
    records_by_claim: dict[str, Any],
) -> dict[str, Any]:
    criteria = rubric.get("criteria") or []
    dimensions = rubric.get("dimensions") or []
    supported_value: dict[str, tuple[float, Any, Any]] = {}
    supported_claims = []
    for claim in claims:
        rec = records_by_claim.get(claim.id)
        if rec is None or rec.status != "completed" or rec.verdict != "supported":
            continue
        if claim.proposed_status not in STATUS_VALUE:
            continue
        supported_claims.append(claim)
        supported_value[claim.criterion_id] = (STATUS_VALUE[claim.proposed_status], claim, rec)

    criterion_map = {c["id"]: c for c in criteria}
    dim_results: list[dict[str, Any]] = []
    calc_dims: list[dict[str, Any]] = []
    for dim in dimensions:
        dim_criteria = [criterion_map[cid] for cid in dim.get("criteria", []) if cid in criterion_map]
        total_w = sum(float(c.get("weight") or 0) for c in dim_criteria)
        observed = [c for c in dim_criteria if c["id"] in supported_value]
        observed_w = sum(float(c.get("weight") or 0) for c in observed)
        coverage = (observed_w / total_w) if total_w > 0 else 0.0
        threshold = float(dim.get("coverageThreshold") or 0.5)
        score: int | None
        if not observed or coverage + 1e-9 < threshold:
            score = None
        else:
            numerator = sum(supported_value[c["id"]][0] * float(c.get("weight") or 0) for c in observed)
            score = int(round(SCALE * numerator / observed_w))
        claim_ids = [supported_value[c["id"]][1].id for c in observed]
        message_ids = []
        evidence_ids = []
        for c in observed:
            cl = supported_value[c["id"]][1]
            if cl.answer_message_id and cl.answer_message_id not in message_ids:
                message_ids.append(cl.answer_message_id)
        calc_dims.append(
            {
                "key": dim["key"],
                "label": dim["label"],
                "weight": float(dim.get("weight") or 0),
                "score": score,
                "coverage": round(coverage, 4),
                "coverageThreshold": threshold,
                "claimIds": claim_ids,
                "messageIds": message_ids,
                "criterionResults": [
                    {
                        "criterionId": c["id"],
                        "weight": float(c.get("weight") or 0),
                        "value": supported_value[c["id"]][0] if c["id"] in supported_value else None,
                        "claimId": supported_value[c["id"]][1].id if c["id"] in supported_value else None,
                    }
                    for c in dim_criteria
                ],
            }
        )
        dim_results.append({"key": dim["key"], "label": dim["label"], "score": score, "claimIds": claim_ids})

    overall_rule = rubric.get("overallRule") or {}
    min_dims = int(overall_rule.get("minScoredDimensions") or 3)
    min_cov = float(overall_rule.get("minWeightCoverage") or 0.6)
    weight_total = sum(d["weight"] for d in calc_dims)
    nonnull = [d for d in calc_dims if d["score"] is not None]
    nonnull_weight = sum(d["weight"] for d in nonnull)
    weight_coverage = (nonnull_weight / weight_total) if weight_total else 0.0
    overall: int | None = None
    if len(nonnull) >= min_dims and weight_coverage + 1e-9 >= min_cov:
        overall = int(round(sum(d["score"] * d["weight"] for d in nonnull) / nonnull_weight))
    return {
        "scale": SCALE,
        "overallScore": overall,
        "overallCoverage": round(weight_coverage, 4),
        "dimensions": dim_results,
        "calculation": {
            "statusMap": STATUS_VALUE,
            "overallRule": {"minScoredDimensions": min_dims, "minWeightCoverage": min_cov},
            "dimensions": calc_dims,
            "supportedClaimIds": [c.id for c in supported_claims],
        },
    }
