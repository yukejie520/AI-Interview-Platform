"""在线追问的独立审查。仅离线替身可在 A07-A 产生支持结果。"""

import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from unicodedata import normalize
from uuid import uuid4

from .context_manager import CharacterBudget
from .contracts import natural, nonblank
from .evidence import digest
from .guard import ReviewFailure, ReviewInput, ReviewReply, ReviewTrace, Verdict, claim_digest
from .llm_adapter import LLMAdapter, _InvalidJSON, _parse
from .ports import Failure, ModelRequest, Origin, PortError

CHECKS = ("mention", "ownership", "experience", "outcome", "history", "technical",
          "relevance", "novelty", "safety")
FIELDS = {"messageId", "quote", "checks", "requiresKnowledge", "sources"}
TEMPLATE = Path(__file__).with_name("prompts") / "verification.md"


def _require(ok: bool) -> None:
    if not ok:
        raise ReviewFailure(Failure.INVALID_RESPONSE)


def needs_knowledge(text: str) -> bool:
    """无引用只放行单句操作/澄清问法。未识别的句式按需证据处理。"""
    question = "".join(normalize("NFKC", text).split())
    neutral = re.fullmatch(
        r"(?:请问)?(?:你(?:会|打算)?)?(?:"
        r"(?:如何|怎样|怎么|在何时|何时)(?:处理|验证|检查|选择|判定|判断|调用|配置|区分|排查|设计|测试|确认|实现|观察|更新|确定|解释|使用|取消)"
        r"|检查\w+哪些|在\w+时如何处理|\w+中如何处理"
        r")\w+\?", question)
    # 限定疑问句也可能嵌入结论。对因果、绝对断言、数值和附加分句保守处理。
    return not neutral or bool(re.search(
        r"总是|总能|保证|确保|一定|永远|必然|必定|绝对|所有|任何|从不|天然|不会|"
        r"证明|为何|为什么|由于|既然|因此|导致|意味着|可以|能够|等于|优于|[0-9]", question))


def _model_verdict(data: object, claim: ReviewInput) -> Verdict:
    """校验封闭结构和原文引用，再由程序汇总。模型没有写入 Verification 的权限。"""
    _require(isinstance(data, dict) and data.keys() == FIELDS)
    checks, sources = data["checks"], data["sources"]
    _require(isinstance(checks, dict) and checks.keys() == set(CHECKS))
    _require(type(data["requiresKnowledge"]) is bool)
    _require(data["messageId"] == claim.evidence.message_id)
    quote = data["quote"]
    # 引用范围由服务端固定为本轮完整确认消息，不接受模型自行选择片段。
    _require(nonblank(quote) and quote == claim.answer and bool(claim.evidence.triggers))
    _require(isinstance(sources, list) and len(sources) == len(claim.evidence.citations))
    votes = list(checks.values())
    for row, citation, excerpt in zip(sources, claim.evidence.citations, claim.excerpts, strict=True):
        _require(isinstance(row, dict) and row.keys() == {"id", "quote", "support"})
        _require(row["id"] == citation.evidence_id and nonblank(row["quote"])
                 and row["quote"] in excerpt)
        votes.append(row["support"])
    _require(all(v in ("pass", "conflict", "unknown") for v in votes))
    if "conflict" in votes:
        return Verdict.CONTRADICTED
    if "unknown" in votes or (data["requiresKnowledge"] and not sources):
        return Verdict.INSUFFICIENT
    return Verdict.SUPPORTED


def assess(data: object, claim: ReviewInput, *, require_knowledge: bool = False) -> Verdict:
    return _constrain(_model_verdict(data, claim), claim, require_knowledge)


def _constrain(observed: Verdict, claim: ReviewInput, required: bool) -> Verdict:
    if (observed is Verdict.SUPPORTED and not claim.evidence.citations
            and (required or needs_knowledge(claim.proposed_text))):
        return Verdict.INSUFFICIENT
    return observed


@dataclass(frozen=True, slots=True)
class IndependentVerifier:
    adapter: LLMAdapter
    budget: CharacterBudget
    timeout_ms: int
    require_knowledge: bool = False  # 仅受信服务端装配，可收紧单次任务

    @property
    def origin(self) -> Origin:
        return self.adapter.ports.origin

    def _request(self, claim: ReviewInput) -> ModelRequest:
        bundle = claim.evidence
        record = bundle.record
        ref = record.scope.ref
        if (record.origin is not self.origin or record.purpose != "decision"
                or not nonblank(claim.category) or not natural(self.timeout_ms) or not self.timeout_ms
                or claim.claim_id != claim_digest(bundle, claim.question, claim.proposed_text, claim.purpose)
                or type(self.require_knowledge) is not bool
                or digest(claim.answer) != bundle.answer_sha256
                or not bundle.triggers
                or any(not (0 <= t.start < t.end <= len(claim.answer))
                       or claim.answer[t.start:t.end] != t.word for t in bundle.triggers)
                or len(bundle.citations) != len(claim.excerpts)
                or any(c.excerpt_sha256 != digest(text)
                       for c, text in zip(bundle.citations, claim.excerpts))
                or any(m.session_id != ref.session_id or m.job_id != ref.job_id
                       or m.seq > record.scope.through_seq for m in claim.history)):
            raise ReviewFailure(Failure.SCOPE_MISMATCH)
        # 不发送生成调用、分析理由、追问目的、检索分数或历史摘要。
        payload = {
            "job": ref.job_id, "category": claim.category, "question": claim.question,
            "messageId": bundle.message_id, "answer": claim.answer, "proposal": claim.proposed_text,
            "triggers": [asdict(t) for t in bundle.triggers],
            "answerRange": [0, len(claim.answer)],
            "knowledgeRequired": self.require_knowledge or needs_knowledge(claim.proposed_text),
            "history": [{"id": m.message_id, "questionId": m.question_id,
                         "role": m.role, "text": m.text} for m in claim.history],
            "knowledge": [{"id": c.evidence_id, "version": c.knowledge_version,
                           "source": asdict(c.source), "excerpt": text}
                          for c, text in zip(bundle.citations, claim.excerpts)],
        }
        system = TEMPLATE.read_text(encoding="utf8")
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if not system.strip() or len(system) + len(body) + self.budget.reserved > self.budget.limit:
            raise ReviewFailure(Failure.INVALID_REQUEST)
        call = replace(record.call, call_id="verify-" + uuid4().hex)
        if call.call_id == record.call.call_id:
            raise ReviewFailure(Failure.SCOPE_MISMATCH)
        return ModelRequest(call=call, purpose="verification",
                            template_version="verification-v2-" + digest(system),
                            system_text=system, input_text=body, timeout_ms=self.timeout_ms)

    def _evaluate(self, claim: ReviewInput) -> tuple[Verdict, ReviewTrace]:
        request = self._request(claim)
        try:
            response = self.adapter.ports.generate(request)
            data = _parse(response.raw_text, self.adapter.max_response_chars, self.adapter.max_depth)
            verdict = _model_verdict(data, claim)
        except PortError as error:
            raise ReviewFailure(error.code) from None
        except _InvalidJSON:
            raise ReviewFailure(Failure.INVALID_RESPONSE) from None
        trace = ReviewTrace("independent_checklist", request.template_version,
                            response.call.call_id, datetime.now(timezone.utc))
        return verdict, trace

    def review(self, claim: ReviewInput) -> ReviewReply:
        observed, trace = self._evaluate(claim)
        verdict = _constrain(observed, claim, self.require_knowledge)
        # 联调前真实服务的正向结果仅供离线对照，不放行到候选追问。
        if self.origin is Origin.SERVICE and verdict is Verdict.SUPPORTED:
            verdict = Verdict.INSUFFICIENT
        return ReviewReply(self.origin, claim.claim_id, verdict, trace)
