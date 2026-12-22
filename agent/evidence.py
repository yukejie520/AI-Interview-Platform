"""一次在线任务的证据链。只接受受控 I3 查询，不接收调用方提交的检索结果。"""

from dataclasses import dataclass, field, replace
from hashlib import sha256

from .context_manager import ContextWindow
from .llm_adapter import CallRecord, ModelResult
from .ports import (
    AgentPorts, Evidence, Failure, InterviewContext, KnowledgeRequest, ModelRequest,
    PortError, Retrieval, Source,
)


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Trigger:
    """原始确认文本的 Unicode 码点区间 [start, end)，保留重复出现的位置。"""

    word: str = field(repr=False)
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Citation:
    evidence_id: str
    knowledge_version: str
    source: Source
    excerpt_sha256: str

    @classmethod
    def of(cls, hit: Evidence) -> "Citation":
        return cls(hit.evidence_id, hit.knowledge_version, hit.source, digest(hit.excerpt))


@dataclass(frozen=True, slots=True)
class EvidenceBundle:
    record: CallRecord
    message_id: str
    answer_sha256: str
    triggers: tuple[Trigger, ...]
    citations: tuple[Citation, ...]


def read_current(ports: AgentPorts, window: ContextWindow) -> InterviewContext:
    """按原版本重新取得 I1。核对已送出的原文和当前问答唯一性，计时只减不增。"""
    ctx = window.context
    fresh = ports.read_context(ctx.scope)
    ids = {m.message_id for m in ctx.history}
    retained = tuple(m for m in fresh.history if m.message_id in ids
                     or (m.role != "system" and m.question_id == ctx.scope.ref.question_id))
    if replace(fresh, history=retained, summary="", remaining_ms=ctx.remaining_ms) != ctx:
        raise PortError(Failure.CONTEXT_STALE)
    return replace(fresh, remaining_ms=min(fresh.remaining_ms, ctx.remaining_ms))


def _triggers(text: str, words: tuple[str, ...]) -> tuple[Trigger, ...]:
    result = []
    for word in words:
        pos = text.find(word)
        if not word or pos < 0:
            raise PortError(Failure.INVALID_RESPONSE)
        while pos >= 0:
            result.append(Trigger(word, pos, pos + len(word)))
            pos = text.find(word, pos + 1)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class EvidenceManager:
    ports: AgentPorts
    window: ContextWindow
    query: KnowledgeRequest | None
    knowledge_version: str | None
    retrieval: Retrieval | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        if self.query is None:
            return
        ref = self.window.context.scope.ref
        q = self.query
        if (not isinstance(q, KnowledgeRequest) or self.window.action != "answer"
                or (q.session_id, q.job_id, q.question_id, q.knowledge_version)
                != (ref.session_id, ref.job_id, ref.question_id, self.knowledge_version)):
            raise PortError(Failure.SCOPE_MISMATCH)
        object.__setattr__(self, "retrieval", self.ports.search(q))

    def bind(self, request: ModelRequest, result: ModelResult) -> EvidenceBundle:
        record, advice = result.record, result.candidate
        ctx = self.window.context
        answer = self.window.current.answer
        found = self.retrieval
        if (answer is None or advice.suggestion.message_id != answer.message_id
                or record.scope != ctx.scope or record.origin is not self.ports.origin
                or record.call != request.call or record.template_version != request.template_version
                or record.retrieval_id != (found.retrieval_id if found else None)
                or record.knowledge_version != (self.query.knowledge_version if self.query else None)
                or record.question_bank_version != ctx.question_bank_version
                or record.rubric_version != ctx.rubric_version):
            raise PortError(Failure.SCOPE_MISMATCH)
        hits = {hit.evidence_id: hit for hit in found.items} if found else {}
        if not hits.keys() >= set(advice.knowledge_refs):
            raise PortError(Failure.INVALID_RESPONSE)
        return EvidenceBundle(record, answer.message_id, digest(answer.text),
                              _triggers(answer.text, advice.suggestion.trigger_keywords),
                              tuple(Citation.of(hits[key]) for key in advice.knowledge_refs))
