"""五维岗位量表（rubric v1）。

量表是「维度 × 评分要点」的结构化定义：评估器（LLM 或本地规则）只能提出
「候选状态」，Hallucination Guard 独立核验，最后由服务端程序依据本量表的
权重、覆盖阈值和汇总规则计算分数（见 agent/scoring.py）。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..ids import now_ms
from ..models import RubricVersion
from .question_bank import JOB_LABELS

RUBRIC_RELEASE = "rubric-v1"
SCALE = 100
ALL_TYPES = ["technical", "project", "scenario", "behavior"]
TECH_TYPES = ["technical", "scenario"]
EXPERIENCE_TYPES = ["project", "behavior"]

DIMENSION_LABELS = [
    "技术正确性",
    "知识掌握深度",
    "逻辑严谨性",
    "岗位匹配度",
    "沟通表达能力",
]


def rubric_version_id(job_id: str) -> str:
    return f"{RUBRIC_RELEASE}-{job_id}"


def _criteria_for_job(job_id: str) -> list[dict[str, Any]]:
    is_java = job_id == "java-backend"
    stack_hint = "集合、并发、事务与服务可靠性" if is_java else "事件循环、组件设计、渲染与交互"
    return [
        # ---- technicalCorrectness ----
        {
            "id": "tc_core_accuracy",
            "label": "核心结论准确",
            "dimensionKey": "technicalCorrectness",
            "weight": 0.6,
            "questionTypes": TECH_TYPES,
            "source": "reference_answer",
            "minCoverage": 0.30,
            "partialCoverage": 0.12,
            "markers": [],
            "minMarkers": 0,
            "minChars": 24,
            "description": f"回答的核心结论与参考答案要点一致；重点核对 {stack_hint}。",
        },
        {
            "id": "tc_boundary",
            "label": "适用条件与边界",
            "dimensionKey": "technicalCorrectness",
            "weight": 0.4,
            "questionTypes": TECH_TYPES,
            "source": "scoring_points",
            "minCoverage": 0.25,
            "partialCoverage": 0.08,
            "markers": [],
            "minMarkers": 0,
            "minChars": 24,
            "description": "回答覆盖评分要点中的前提、限制条件或反例，而非只给结论。",
        },
        # ---- knowledgeDepth ----
        {
            "id": "kd_mechanism",
            "label": "机制解释",
            "dimensionKey": "knowledgeDepth",
            "weight": 0.5,
            "questionTypes": TECH_TYPES,
            "source": "reference_answer",
            "minCoverage": 0.25,
            "partialCoverage": 0.10,
            "markers": [],
            "minMarkers": 0,
            "minChars": 60,
            "description": "能解释背后的机制、原因或实现方式，而不是只背结论。",
        },
        {
            "id": "kd_tradeoff",
            "label": "取舍与替代方案",
            "dimensionKey": "knowledgeDepth",
            "weight": 0.5,
            "questionTypes": TECH_TYPES,
            "source": None,
            "markers": ["区别", "对比", "场景", "取舍", "适用", "替代", "优点", "缺点", "边界", "差别", "相比"],
            "minMarkers": 1,
            "minChars": 24,
            "description": "能比较不同方案的适用场景、代价或边界。",
        },
        # ---- logicalRigor ----
        {
            "id": "lr_structure",
            "label": "论述有条理",
            "dimensionKey": "logicalRigor",
            "weight": 0.6,
            "questionTypes": ALL_TYPES,
            "source": None,
            "markers": ["首先", "其次", "最后", "第一", "第二", "因为", "所以", "因此", "例如", "比如", "然后", "如果", "那么", "另外", "同时"],
            "minMarkers": 1,
            "minChars": 24,
            "description": "回答有明确的前提、展开和结论，论述顺序可跟随。",
        },
        {
            "id": "lr_condition",
            "label": "条件与反例意识",
            "dimensionKey": "logicalRigor",
            "weight": 0.4,
            "questionTypes": ["technical", "scenario", "project"],
            "source": None,
            "markers": ["但是", "前提", "条件", "只有在", "否则", "不能", "不会", "必须", "取决于", "如果", "不过", "反过来"],
            "minMarkers": 1,
            "minChars": 24,
            "description": "能区分前提条件、例外或反例，避免绝对化结论。",
        },
        # ---- roleFit ----
        {
            "id": "rf_experience",
            "label": "本人职责与行动",
            "dimensionKey": "roleFit",
            "weight": 0.6,
            "questionTypes": EXPERIENCE_TYPES,
            "source": None,
            "markers": ["我", "负责", "参与", "设计", "实现", "完成", "承担", "推进", "开发"],
            "minMarkers": 1,
            "minChars": 20,
            "description": "能说清本人承担的具体任务与行动，区分个人贡献与团队工作。",
        },
        {
            "id": "rf_outcome",
            "label": "结果与验证",
            "dimensionKey": "roleFit",
            "weight": 0.4,
            "questionTypes": EXPERIENCE_TYPES,
            "source": None,
            "markers": ["结果", "效果", "提升", "降低", "解决", "指标", "测试", "验证", "上线", "优化", "收尾", "复盘"],
            "minMarkers": 1,
            "minChars": 20,
            "description": "能说明做法带来的可检查结果或验证方式。",
        },
        # ---- communication ----
        {
            "id": "cm_clarity",
            "label": "表达清晰简洁",
            "dimensionKey": "communication",
            "weight": 1.0,
            "questionTypes": ALL_TYPES,
            "source": None,
            "markers": [],
            "minMarkers": 0,
            "minChars": 20,
            "maxChars": 2000,
            "rule": "clarity",
            "description": "围绕问题作答，表述简洁、有标点或分行、无明显重复堆砌。",
        },
    ]


def build_rubric_payload(job_id: str) -> dict[str, Any]:
    criteria = _criteria_for_job(job_id)
    dimensions: list[dict[str, Any]] = [
        {
            "key": "technicalCorrectness",
            "label": "技术正确性",
            "weight": 0.30,
            "coverageThreshold": 0.5,
            "criteria": [c["id"] for c in criteria if c["dimensionKey"] == "technicalCorrectness"],
            "description": "结论是否正确、是否覆盖适用条件与边界。",
        },
        {
            "key": "knowledgeDepth",
            "label": "知识掌握深度",
            "weight": 0.20,
            "coverageThreshold": 0.5,
            "criteria": [c["id"] for c in criteria if c["dimensionKey"] == "knowledgeDepth"],
            "description": "是否解释机制、并能讨论取舍与替代方案。",
        },
        {
            "key": "logicalRigor",
            "label": "逻辑严谨性",
            "weight": 0.20,
            "coverageThreshold": 0.5,
            "criteria": [c["id"] for c in criteria if c["dimensionKey"] == "logicalRigor"],
            "description": "论述是否有条理、是否区分条件与反例。",
        },
        {
            "key": "roleFit",
            "label": "岗位匹配度",
            "weight": 0.20,
            "coverageThreshold": 0.5,
            "criteria": [c["id"] for c in criteria if c["dimensionKey"] == "roleFit"],
            "description": "项目与行为回答中本人职责、行动与结果的匹配程度。",
        },
        {
            "key": "communication",
            "label": "沟通表达能力",
            "weight": 0.10,
            "coverageThreshold": 0.5,
            "criteria": [c["id"] for c in criteria if c["dimensionKey"] == "communication"],
            "description": "仅基于确认后的文本，评估围绕问题的清晰表达。",
        },
    ]
    return {
        "rubricVersion": rubric_version_id(job_id),
        "release": RUBRIC_RELEASE,
        "jobId": job_id,
        "scale": SCALE,
        "dimensions": dimensions,
        "criteria": criteria,
        "statusScore": {"MET": 1.0, "PARTIAL": 0.5, "INCORRECT": 0.0},
        "overallRule": {"minScoredDimensions": 3, "minWeightCoverage": 0.6},
        "notes": "权重与阈值是 rubric v1 的初始版本，需与 Agent 负责人共同校准后更新版本号。",
    }


def seed_rubrics(db: Session) -> list[str]:
    """Insert rubric rows if missing; keep existing rows immutable."""
    ids: list[str] = []
    for job_id in JOB_LABELS:
        rid = rubric_version_id(job_id)
        ids.append(rid)
        if db.get(RubricVersion, rid) is None:
            db.add(RubricVersion(id=rid, payload=build_rubric_payload(job_id), active=True, created_at=now_ms()))
    db.flush()
    return ids


def get_rubric(db: Session, rubric_version: str) -> dict[str, Any] | None:
    row = db.get(RubricVersion, rubric_version)
    return row.payload if row is not None else None


def active_rubric_for_job(db: Session, job_id: str) -> dict[str, Any]:
    rid = rubric_version_id(job_id)
    payload = get_rubric(db, rid)
    if payload is None:
        seed_rubrics(db)
        payload = get_rubric(db, rid)
    assert payload is not None
    return payload
