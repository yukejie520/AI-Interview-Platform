"""Single v1.2.1 fixed-denominator calculation. No I/O or publication."""
from dataclasses import dataclass
from fractions import Fraction as F
from collections import defaultdict

DIMENSIONS = ("T", "D", "L", "R", "C")
LABELS = dict(zip(DIMENSIONS, ("技术正确性", "知识掌握深度", "逻辑严谨性", "岗位匹配度", "沟通表达能力")))
KEYS = dict(zip(DIMENSIONS, ("technicalCorrectness", "knowledgeDepth", "logicalRigor", "roleFit", "communication")))
WEIGHTS = dict(zip(DIMENSIONS, map(F, ("0.3", "0.2", "0.2", "0.2", "0.1"))))
PLANS = {
    "java-backend": ("JAVA_001", "JAVA_025", "JAVA_029", "JAVA_008", "JAVA_038"),
    "web-frontend": ("WEB_001", "WEB_026", "WEB_032", "WEB_006", "WEB_039"),
}
SLOTS = (("T", "D"), ("R", "C"), ("T", "L"), ("T", "D"), ("L", "R", "C"))
VALUES = {"MET": F(1), "PARTIAL": F(1, 2), "INCORRECT": F(0), "OMITTED": F(0)}
STATE = frozenset((*VALUES, "INSUFFICIENT", "NOT_OBSERVED", "NOT_APPLICABLE", "FAILED"))


@dataclass(frozen=True, slots=True)
class Finding:
    """Only independently admitted decisions may reach the publication caller."""

    state: str
    evidence: tuple[str, ...] = ()


def required(rubric, qid: str, axis: str, path: str | None) -> tuple[str, ...]:
    rows = (rubric.atoms[a["id"]] for a in rubric.questions[qid]["atoms"] if a["d"] == axis)
    active = [a.fields["id"] for a in rows if a.kind == "REQUIRED" or a.kind == "REQUIRED_IF" and a.fields["branch"] == path]
    if (qid, axis) == ("JAVA_025", "R") and path is None:
        active.extend(rubric.questions[qid]["activation"]["pending"])
    return tuple(active)


def display(value: F | None) -> int | None:
    if value is None:
        return None
    y = value + F(1, 2)
    return y.numerator // y.denominator


def evaluate(rubric, job: str, findings: dict[tuple[str, str], Finding], path: str | None = None):
    if job not in PLANS or path not in {None, "LOCK", "NONLOCK"} or (job != "java-backend" and path is not None):
        raise ValueError("frozen plan or route invalid")
    planned_axes = dict(zip(PLANS[job], SLOTS, strict=True))
    allowed = {q: {a for d in slots for a in required(rubric, q, d, path)} for q, slots in planned_axes.items()}
    for (q, a), result in findings.items():
        if a not in allowed.get(q, ()) or a not in rubric.atoms or not isinstance(result, Finding) or result.state not in STATE:
            raise ValueError("unplanned atom")
    slots, dimensions, slot_values = {}, {}, defaultdict(list)
    by_axis_evidence = defaultdict(dict)
    duplicate = set()
    for q, axes in planned_axes.items():
        for axis in axes:
            for aid in required(rubric, q, axis, path):
                r = findings.get((q, aid))
                if not r or r.state not in (set(VALUES) - {"OMITTED"}):
                    continue
                for ev in set(r.evidence):
                    by_axis_evidence[(axis, ev)].setdefault(q, aid)
                    if len(by_axis_evidence[(axis, ev)]) > 1:
                        duplicate.update((axis, root) for root in by_axis_evidence[(axis, ev)])
    for q, axes in planned_axes.items():
        for axis in axes:
            ids = required(rubric, q, axis, path)
            detections = [findings.get((q, a), Finding("NOT_OBSERVED")) for a in ids]
            admitted = [r for r in detections if r.state in VALUES and (r.state == "OMITTED" or r.evidence)]
            substantive = sum(r.state != "OMITTED" for r in admitted)
            valid = len(admitted) == len(ids) and substantive > 0 and (axis, q) not in duplicate and not (q == "JAVA_025" and axis == "R" and path is None)
            score = 100 * sum((VALUES[r.state] for r in admitted), F(0)) / len(ids) if valid and ids else None
            slots[f"{q}:{axis}"] = {"A": len(admitted), "N": len(ids), "E": substantive, "exact": str(score) if score is not None else None}
            slot_values[axis].append(score)
    exact_dimensions = {}
    for axis in DIMENSIONS:
        scores = slot_values[axis]
        value = sum(scores, F(0)) / len(scores) if all(s is not None for s in scores) else None
        exact_dimensions[axis] = value
        dimensions[axis] = {"exact": str(value) if value is not None else None, "score": display(value)}
    exact = sum((exact_dimensions[d] * WEIGHTS[d] for d in DIMENSIONS), F(0)) if all(v is not None for v in exact_dimensions.values()) and all(x.state != "FAILED" for x in findings.values()) else None
    return {"slots": slots, "dimensions": dimensions, "totalExact": (str(exact) if exact is not None else None), "overallScore": display(exact)}

