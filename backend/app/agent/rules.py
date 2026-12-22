"""Deterministic rubric rule functions shared by proposal and independent guard.

Guard re-runs these functions from raw answer text; it never trusts evaluator
rationale, status or any model-reported score.
"""
from __future__ import annotations

import re
from typing import Any

from ..rag.tokenize import tokenize

_PUNCT_RE = re.compile(r"[。！？；.!?;\n]")


def _reference_tokens(reference: str, limit: int = 36) -> list[str]:
    out: list[str] = []
    for tok in tokenize(reference):
        if tok not in out:
            out.append(tok)
        if len(out) >= limit:
            break
    return out


def rule_assess(criterion: dict[str, Any], answer_text: str, question_data: dict[str, Any]) -> dict[str, Any]:
    """Return a deterministic assessment from answer text and rubric reference.

    The function never invents INCORRECT from low overlap alone: absence of
    matching evidence yields INSUFFICIENT, which cannot reduce a score.
    """
    text = (answer_text or "").strip()
    min_chars = int(criterion.get("minChars") or 0)
    max_chars = criterion.get("maxChars")
    source = criterion.get("source")
    rule = criterion.get("rule")
    markers = [str(m) for m in (criterion.get("markers") or [])]
    min_markers = int(criterion.get("minMarkers") or 0)

    if rule == "clarity":
        if len(text) < min_chars:
            return {"status": "INSUFFICIENT", "coverage": 0.0, "matched": [], "reason": "回答长度不足以形成可核验的表达样本"}
        if max_chars and len(text) > int(max_chars):
            return {"status": "PARTIAL", "coverage": 0.5, "matched": [], "reason": "回答超过建议长度，可读性受到影响"}
        has_structure = bool(_PUNCT_RE.search(text))
        unique_chars = len(set(text))
        distinct_ratio = unique_chars / max(1, len(text))
        if distinct_ratio < 0.18:
            return {"status": "PARTIAL", "coverage": 0.5, "matched": [], "reason": "回答存在明显重复堆砌"}
        if has_structure:
            return {"status": "MET", "coverage": 1.0, "matched": [], "reason": "回答完整、有停顿结构且长度适中"}
        return {"status": "PARTIAL", "coverage": 0.6, "matched": [], "reason": "回答完整但缺少标点或分层结构"}

    if source in ("reference_answer", "scoring_points"):
        reference = str(question_data.get("referenceAnswer" if source == "reference_answer" else "scoringPoints") or "")
        ref_tokens = _reference_tokens(reference)
        if not ref_tokens:
            return {"status": "INSUFFICIENT", "coverage": 0.0, "matched": [], "reason": "该题冻结参考资料为空，无法规则核验"}
        answer_tokens = set(tokenize(text))
        matched = [t for t in ref_tokens if t in answer_tokens]
        coverage = len(matched) / len(ref_tokens)
        min_cov = float(criterion.get("minCoverage") or 0.30)
        partial_cov = float(criterion.get("partialCoverage") or 0.10)
        if len(text) < min_chars:
            status = "PARTIAL" if coverage >= partial_cov and len(text) >= max(8, min_chars // 2) else "INSUFFICIENT"
        elif coverage >= min_cov:
            status = "MET"
        elif coverage >= partial_cov:
            status = "PARTIAL"
        else:
            status = "INSUFFICIENT"
        return {
            "status": status,
            "coverage": round(coverage, 4),
            "matched": matched[:12],
            "reason": f"与冻结题库参考资料匹配 {len(matched)}/{len(ref_tokens)} 个词项",
        }

    found = [m for m in markers if m in text]
    if min_markers > 0 and len(found) >= min_markers and len(text) >= min_chars:
        return {"status": "MET", "coverage": 1.0, "matched": found, "reason": f"回答包含评分规则要求的 {len(found)} 个结构/行为标记"}
    if found and len(text) >= max(8, min_chars // 2):
        return {"status": "PARTIAL", "coverage": 0.5, "matched": found, "reason": f"回答包含部分评分规则标记（{len(found)}/{max(min_markers, 1)}）"}
    return {"status": "INSUFFICIENT", "coverage": 0.0, "matched": found, "reason": "回答中未观察到足够的评分规则标记"}
