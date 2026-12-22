"""在线追问独立复核。语义核验依赖由服务端注入，缺失时一律不能放行。"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Literal, Protocol

from .contracts import natural, nonblank
from .decision import CandidateAdvice
from .evidence import Citation, EvidenceBundle, EvidenceManager, digest, read_current
from .ports import Failure, HistoryMessage, Origin, PortError


class Verdict(Enum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    INSUFFICIENT = "insufficient"


def claim_digest(evidence: EvidenceBundle, question: str, proposed: str, purpose: str) -> str:
    """沿用原 claim_id 编码。仅核对内容一致性，不认证调用者；原话、空白均不改写。"""
    # evidence.record.scope 含 generation_id、版本、岗位、题号、轮次与截止序号。
    return digest(json.dumps(
        [asdict(evidence), question, proposed, purpose],
        default=lambda value: value.value, sort_keys=True, ensure_ascii=False, allow_nan=False,
    ))


@dataclass(frozen=True, slots=True)
class ReviewTrace:
    """仅由独立核验端提供，不能用生成模型的调用号或本地当前时间补齐。"""

    method: str
    method_version: str
    call_id: str
    checked_at: datetime

    def __post_init__(self) -> None:
        if (not all(map(nonblank, (self.method, self.method_version, self.call_id)))
                or not isinstance(self.checked_at, datetime) or self.checked_at.utcoffset() is None):
            raise ValueError("invalid_review_trace")


@dataclass(frozen=True, slots=True)
class ReviewInput:
    """核对整段原话、岗位相关性、问题前提及引用支持度。不给出模型自评或检索分数。"""

    claim_id: str
    evidence: EvidenceBundle
    question: str = field(repr=False)
    answer: str = field(repr=False)
    proposed_text: str = field(repr=False)
    purpose: str = field(repr=False)
    excerpts: tuple[str, ...] = field(repr=False)
    category: str = ""
    history: tuple[HistoryMessage, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class ReviewReply:
    origin: Origin
    claim_id: str
    verdict: Verdict
    trace: ReviewTrace | None = None


class ReviewFailure(Exception):
    """仅传受控的失败类别，避免将外部异常正文写入结果。"""

    def __init__(self, code: Failure):
        self.code = code
        super().__init__(code.value)


class SemanticVerifier(Protocol):
    """必须由可信独立核验方实现。单凭关键词、相似度、模型自述均不能签发支持结论。"""

    @property
    def origin(self) -> Origin: ...

    def review(self, claim: ReviewInput) -> ReviewReply: ...


@dataclass(frozen=True, slots=True)
class Verification:
    """可表示待审记录。同步 Guard 只返回 completed 或 failed，reason 为理由码。"""

    claim_id: str
    status: Literal["pending", "completed", "failed"]
    verdict: Verdict | None
    reason: str
    recheck_id: str | None
    remaining_ms: int
    trace: ReviewTrace | None = None

    def __post_init__(self) -> None:
        if (self.status not in ("pending", "completed", "failed")
                or (self.status == "completed" and not isinstance(self.verdict, Verdict))
                or (self.status != "completed" and self.verdict is not None)
                or not nonblank(self.claim_id) or not nonblank(self.reason)
                or not natural(self.remaining_ms)
                or (self.recheck_id is not None and not nonblank(self.recheck_id))
                or (self.trace is not None and not isinstance(self.trace, ReviewTrace))):
            raise ValueError("invalid_verification_record")

    @property
    def supported(self) -> bool:
        return self.status == "completed" and self.verdict is Verdict.SUPPORTED


@dataclass(frozen=True, slots=True)
class HallucinationGuard:
    verifier: SemanticVerifier | None

    def verify(self, manager: EvidenceManager, evidence: EvidenceBundle,
               advice: CandidateAdvice) -> Verification:
        ports, window = manager.ports, manager.window
        proposed = advice.suggestion.proposed_text
        purpose = advice.follow_up_purpose
        claim_id = claim_digest(evidence, window.current.question.text, proposed, purpose)
        fresh = read_current(ports, window)
        answer = next((m for m in fresh.history if m.message_id == evidence.message_id
                       and m.role == "candidate" and m.question_id == fresh.scope.ref.question_id), None)
        if (answer is None or digest(answer.text) != evidence.answer_sha256
                or evidence.record.scope != fresh.scope
                or advice.suggestion.message_id != evidence.message_id
                or tuple(c.evidence_id for c in evidence.citations) != advice.knowledge_refs
                or not evidence.triggers
                or any(answer.text[t.start:t.end] != t.word for t in evidence.triggers)):
            raise PortError(Failure.CONTEXT_STALE)

        recheck_id = None

        def result(reason: str, verdict: Verdict | None = None,
                   trace: ReviewTrace | None = None) -> Verification:
            return Verification(claim_id, "completed" if verdict is not None else "failed",
                                verdict, reason, recheck_id, fresh.remaining_ms, trace)

        excerpts = []
        if evidence.citations:
            if manager.query is None:
                raise PortError(Failure.SCOPE_MISMATCH)
            try:
                again = ports.search(manager.query)
            except PortError as error:
                if error.code not in (Failure.RETRIEVAL_UNAVAILABLE, Failure.UNAVAILABLE, Failure.TIMEOUT):
                    raise
                return result("knowledge_recheck_failed")
            recheck_id = again.retrieval_id
            hits = {hit.evidence_id: hit for hit in again.items}
            for citation in evidence.citations:
                hit = hits.get(citation.evidence_id)
                if hit is None or Citation.of(hit) != citation:
                    return result("knowledge_changed_or_missing", Verdict.INSUFFICIENT)
                excerpts.append(hit.excerpt)

        if self.verifier is None:
            return result("no_independent_support", Verdict.INSUFFICIENT)
        if self.verifier.origin is not ports.origin or self.verifier is ports.llm:
            raise PortError(Failure.ORIGIN_MISMATCH)
        history = tuple(m for m in fresh.history if m.role in ("interviewer", "candidate")
                        and m.question_id != fresh.scope.ref.question_id)
        claim = ReviewInput(claim_id, evidence, window.current.question.text, answer.text,
                            proposed, purpose, tuple(excerpts), window.category, history)
        try:
            reply = self.verifier.review(claim)
        except ReviewFailure as error:
            return result("verification_" + error.code.value)
        except Exception:
            return result("verification_failed")
        if (not isinstance(reply, ReviewReply) or reply.origin is not ports.origin
                or reply.claim_id != claim_id or not isinstance(reply.verdict, Verdict)
                or (reply.trace is not None and not isinstance(reply.trace, ReviewTrace))
                or (reply.trace and reply.trace.call_id == evidence.record.call.call_id)
                or (ports.origin is Origin.SERVICE and reply.trace is None)):
            return result("invalid_verification")
        return result(reply.verdict.value, reply.verdict, reply.trace)
