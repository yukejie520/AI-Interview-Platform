"""Question bank import & session plan selection from the official xlsx workbook."""
from __future__ import annotations

import hashlib
import random
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..errors import AppError
from ..ids import now_ms, sha256_text
from ..models import Question, QuestionBankVersion

JOB_LABELS: dict[str, str] = {
    "java-backend": "Java 后端",
    "web-frontend": "Web 前端",
}

# xlsx label -> canonical API question type
TYPE_MAP: dict[str, str] = {
    "技术知识题": "technical",
    "项目经历深挖题": "project",
    "场景题": "scenario",
    "行为题": "behavior",
}

# Fixed session structure: 2 technical (基础 + 应用), 1 project, 1 scenario, 1 behavior.
PLAN_LAYOUT: list[tuple[str, str]] = [
    ("technical", "技术基础"),
    ("project", "项目深挖"),
    ("scenario", "场景分析"),
    ("technical", "技术应用"),
    ("behavior", "行为沟通"),
]

REQUIRED_COLUMNS = [
    "题目编号",
    "所属岗位",
    "题目类型",
    "难度",
    "知识模块",
    "面试问题",
    "参考答案／思路",
    "评分要点",
    "追问方向",
    "资料来源",
]

CORE_MAX_NUMBER = 40


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _question_number(qid: str) -> int:
    tail = qid.rsplit("_", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return 999


def import_question_bank(db: Session, xlsx_path: Path) -> dict[str, Any]:
    """Import/replace the question bank from the xlsx workbook. Idempotent by content hash."""
    from openpyxl import load_workbook

    xlsx_path = Path(xlsx_path)
    if not xlsx_path.exists():
        raise FileNotFoundError(str(xlsx_path))
    raw_bytes = xlsx_path.read_bytes()
    source_hash = hashlib.sha256(raw_bytes).hexdigest()
    version_id = f"qb-{source_hash[:12]}"

    existing = db.get(QuestionBankVersion, version_id)
    if existing is not None:
        if not existing.active:
            db.execute(update(QuestionBankVersion).values(active=False))
            existing.active = True
        count = db.query(Question).filter(Question.bank_version == version_id).count()
        return {"versionId": version_id, "questionCount": count, "reused": True}

    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    if "题库填写" not in wb.sheetnames:
        raise AppError(422, "QUESTION_BANK_INVALID", "题库缺少「题库填写」工作表")
    ws = wb["题库填写"]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        raise AppError(422, "QUESTION_BANK_INVALID", "题库为空")
    header = [_cell(c) for c in rows[0]]
    col = {name: idx for idx, name in enumerate(header)}
    missing = [c for c in REQUIRED_COLUMNS if c not in col]
    if missing:
        raise AppError(422, "QUESTION_BANK_INVALID", f"题库缺少列: {', '.join(missing)}")

    records: list[dict[str, Any]] = []
    for row_no, row in enumerate(rows[1:], start=2):
        qid = _cell(row[col["题目编号"]])
        if not qid:
            continue
        job_label = _cell(row[col["所属岗位"]])
        type_label = _cell(row[col["题目类型"]])
        job_id = next((k for k, v in JOB_LABELS.items() if v == job_label), None)
        if job_id is None:
            continue
        qtype = TYPE_MAP.get(type_label)
        if qtype is None:
            continue
        question_text = _cell(row[col["面试问题"]])
        if not question_text:
            continue
        records.append(
            {
                "id": qid,
                "job_id": job_id,
                "job_label": job_label,
                "question_type": qtype,
                "type_label": type_label,
                "difficulty": _cell(row[col["难度"]]),
                "knowledge_module": _cell(row[col["知识模块"]]),
                "question": question_text,
                "reference_answer": _cell(row[col["参考答案／思路"]]),
                "scoring_points": _cell(row[col["评分要点"]]),
                "follow_up_hints": _cell(row[col["追问方向"]]),
                "source_refs": _cell(row[col["资料来源"]]),
                "is_core": _question_number(qid) <= CORE_MAX_NUMBER,
                "bank_version": version_id,
                "source_row": row_no,
            }
        )
    if not records:
        raise AppError(422, "QUESTION_BANK_INVALID", "题库中没有可用题目")

    db.execute(update(QuestionBankVersion).values(active=False))
    db.execute(delete(Question))
    db.add(
        QuestionBankVersion(
            id=version_id,
            source_file=xlsx_path.name,
            source_hash=source_hash,
            question_count=len(records),
            imported_at=now_ms(),
            active=True,
        )
    )
    db.add_all([Question(**r) for r in records])
    db.flush()
    return {"versionId": version_id, "questionCount": len(records), "reused": False}


def active_bank_version(db: Session) -> QuestionBankVersion | None:
    return (
        db.execute(select(QuestionBankVersion).where(QuestionBankVersion.active.is_(True)))
        .scalars()
        .first()
    )


def get_question(db: Session, question_id: str, bank_version: str | None = None) -> Question | None:
    q = db.get(Question, question_id)
    if q is None:
        return None
    if bank_version and q.bank_version != bank_version:
        return None
    return q


def list_questions(db: Session, job_id: str, *, bank_version: str | None = None, core_only: bool = False) -> list[Question]:
    stmt = select(Question).where(Question.job_id == job_id)
    if bank_version:
        stmt = stmt.where(Question.bank_version == bank_version)
    if core_only:
        stmt = stmt.where(Question.is_core.is_(True))
    return list(db.execute(stmt.order_by(Question.id)).scalars().all())


def select_session_plan(db: Session, job_id: str, *, bank_version: str, rng_seed: str, count: int = 5) -> list[dict[str, Any]]:
    """Pick the main-question plan for a new interview (deterministic per seed)."""
    if job_id not in JOB_LABELS:
        raise AppError(422, "UNKNOWN_JOB", "不支持该岗位")
    pool = list_questions(db, job_id, bank_version=bank_version)
    if not pool:
        raise AppError(503, "QUESTION_BANK_UNAVAILABLE", "题库暂不可用", retryable=True)

    by_type: dict[str, list[Question]] = {}
    for q in pool:
        by_type.setdefault(q.question_type, []).append(q)
    core_by_type = {k: [q for q in v if q.is_core] for k, v in by_type.items()}

    rng = random.Random(rng_seed)
    layout = PLAN_LAYOUT[:count]
    chosen: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, (qtype, stage) in enumerate(layout):
        candidates = [q for q in core_by_type.get(qtype, []) if q.id not in used]
        if not candidates:
            candidates = [q for q in by_type.get(qtype, []) if q.id not in used]
        if not candidates:
            # fall back to any remaining question rather than failing the session
            candidates = [q for q in pool if q.id not in used]
        if not candidates:
            break
        pick = rng.choice(sorted(candidates, key=lambda q: q.id))
        used.add(pick.id)
        chosen.append({"index": index, "stage": stage, "question": pick})
    if not chosen:
        raise AppError(503, "QUESTION_BANK_UNAVAILABLE", "题库暂不可用", retryable=True)
    return chosen


def plan_question_rows(db: Session, job_id: str, *, bank_version: str) -> list[dict[str, Any]]:
    """All questions usable by a job for prompt assembly (kept small)."""
    return [
        {
            "id": q.id,
            "type": q.question_type,
            "text": q.question,
            "module": q.knowledge_module,
        }
        for q in list_questions(db, job_id, bank_version=bank_version)
    ]
