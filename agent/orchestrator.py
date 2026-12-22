"""单次 I2 在线编排。返回一个候选转移或明确拒绝，不负责提交、调度重试或发布。"""

from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

from .context_manager import (
    CharacterBudget, ContextError, ContextManager, ContextTask, ContextWindow, _check_task,
)
from .contracts import (
    CandidateTransition, Decision, GenerationFailed, OrchestratorDecision,
    Question, Rejected, SessionSnapshot, Status, nonblank,
)
from .decision import CandidateAdvice, DecisionError
from .evidence import EvidenceBundle, EvidenceManager, digest, read_current
from .guard import HallucinationGuard, SemanticVerifier, Verification, claim_digest
from .llm_adapter import CallRecord, LLMAdapter, OutputError
from .ports import ContextRequest, Failure, KnowledgeRequest, Origin, PortError
from .prompt_manager import PromptError
from .question_strategy import InterviewPlan, QuestionStrategy, SelectionError
from .state_machine import propose


@dataclass(frozen=True, slots=True)
class Outcome:
    """只供服务端复查。降级原因独立保留，不能将换题统计为动态追问。"""

    origin: Origin
    reason: str
    scope: ContextRequest | None = None
    transition: CandidateTransition | None = field(default=None, repr=False)
    decision: Decision | None = None
    fallback: str | None = None
    retrieval_status: Literal["not_requested", "ok", "degraded"] = "not_requested"
    retrieval_id: str | None = None
    record: CallRecord | None = None
    evidence: EvidenceBundle | None = None
    verification: Verification | None = None
    follow_up_purpose: str | None = field(default=None, repr=False)
    action: OrchestratorDecision | GenerationFailed | None = field(default=None, repr=False)


def _bound_follow_up(snapshot: SessionSnapshot, out: Outcome, action: OrchestratorDecision) -> bool:
    """用最终动作及权威原文重算，不接受只含 supported 的标记。"""
    check, evidence, scope = out.verification, out.evidence, out.scope
    current, proposed = snapshot.state.current, action.next_question
    generation = snapshot.state.generation
    answer = generation.answer if generation else None
    if (type(check) is not Verification or not check.supported
            or (out.origin is Origin.SERVICE and check.trace is None)
            or type(evidence) is not EvidenceBundle or scope is None or action.ref != scope.ref
            or current is None or answer is None or not isinstance(proposed, Question)
            or not nonblank(proposed.text) or not nonblank(out.follow_up_purpose)
            or out.fallback is not None or out.record != evidence.record
            or evidence.record.origin is not out.origin or evidence.record.scope != scope
            or evidence.record.retrieval_id != out.retrieval_id
            or evidence.message_id != answer.message_id or evidence.answer_sha256 != digest(answer.final_text)
            or not evidence.triggers or (evidence.citations and not check.recheck_id)):
        return False
    words = tuple(dict.fromkeys(t.word for t in evidence.triggers))
    return (words == action.trigger_keywords
            and all(answer.final_text[t.start:t.end] == t.word for t in evidence.triggers)
            and check.claim_id == claim_digest(evidence, current.text, proposed.text, out.follow_up_purpose))


def _project(snapshot: SessionSnapshot, outcome: Outcome,
             action: GenerationFailed | OrchestratorDecision) -> Outcome:
    # 复查失败不能在返回对象上遗留旧的投影或决策。
    result = replace(outcome, transition=None, decision=None, action=None)
    if (isinstance(action, OrchestratorDecision) and action.decision is Decision.FOLLOW_UP
            and not _bound_follow_up(snapshot, outcome, action)):
        return replace(result, reason="verification_binding_mismatch")
    if outcome.action is not None and outcome.action != action:
        return replace(result, reason="action_mismatch")
    candidate = propose(snapshot, action)
    if not isinstance(candidate, CandidateTransition):
        return replace(result, reason=candidate.reason)
    decision = action.decision if isinstance(action, OrchestratorDecision) else None
    return replace(result, transition=candidate, decision=decision, action=action)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentOrchestrator:
    adapter: LLMAdapter
    context_budget: CharacterBudget
    request_budget: CharacterBudget
    timeout_ms: int
    verifier: SemanticVerifier | None = None

    def _retrieve(self, window: ContextWindow, plan: InterviewPlan, out: Outcome,
                  search: KnowledgeRequest | None) -> tuple[Outcome, EvidenceManager | None]:
        try:
            manager = EvidenceManager(self.adapter.ports, window, search, plan.knowledge_version)
        except PortError as error:
            if search is None or error.code not in (
                Failure.TIMEOUT, Failure.UNAVAILABLE, Failure.RETRIEVAL_UNAVAILABLE
            ):
                raise
            return replace(out, retrieval_status="degraded", fallback=error.code.value), None
        found = manager.retrieval
        if found:
            out = replace(out, retrieval_id=found.retrieval_id, retrieval_status="ok")
            if not found.has_hits:
                return replace(out, retrieval_status="degraded", fallback="no_knowledge_hits"), None
        return out, manager

    def _analyze(self, manager: EvidenceManager, call_id: str | None
                 ) -> tuple[EvidenceBundle, CandidateAdvice]:
        if not nonblank(call_id):
            raise PortError(Failure.INVALID_REQUEST)
        request = self.adapter.prompts.build(
            manager.window, call_id=call_id, timeout_ms=self.timeout_ms,
            budget=self.request_budget, retrieval=manager.retrieval,
        )
        result = self.adapter.generate(request, window=manager.window, retrieval=manager.retrieval)
        if request is None or result is None:
            raise PortError(Failure.INVALID_RESPONSE)
        return manager.bind(request, result), result.candidate

    def run(self, snapshot: SessionSnapshot, task: ContextTask, *, plan: InterviewPlan,
            call_id: str | None = None, follow_up_id: str | None = None,
            search: KnowledgeRequest | None = None) -> Outcome:
        """不接收外部建议、检索结果或已核验标志。S5 结束和 C5 重试仍走独立控制路径。"""
        ports = self.adapter.ports
        out = Outcome(ports.origin, "inactive_snapshot")
        if snapshot.state.status in (Status.GENERATION_FAILED, Status.READY_TO_END, Status.ENDED):
            return replace(out, reason=snapshot.state.status.value)
        window = None
        retryable = False
        try:
            window = ContextManager(ports).build(snapshot, task, self.context_budget)
            ref = task.scope.ref
            out = replace(out, scope=task.scope)
            plan.check(window)
            manager = None
            suggestion = None
            if task.action == "answer":
                out, manager = self._retrieve(window, plan, out, search)
            if manager:
                # 分步保留审计记录。后续服务异常不能抹掉已完成的检索或调用。
                bundle, advice = self._analyze(manager, call_id)
                out = replace(out, record=bundle.record, evidence=bundle)
                if advice.suggestion.suggested_action is Decision.FOLLOW_UP:
                    check = HallucinationGuard(self.verifier).verify(manager, bundle, advice)
                    out = replace(out, verification=check, follow_up_purpose=advice.follow_up_purpose)
                    if check.supported:
                        suggestion = advice.suggestion
                    else:
                        out = replace(out, fallback=check.reason)
                        if check.reason in ("knowledge_recheck_failed", "knowledge_changed_or_missing"):
                            out = replace(out, retrieval_status="degraded")

            # 重新读取版本和计时，含跳题、换题及核验期间状态变化。
            fresh = read_current(ports, window)
            if out.verification:
                fresh = replace(fresh, remaining_ms=min(fresh.remaining_ms, out.verification.remaining_ms))
            snapshot = replace(snapshot, remaining_ms=fresh.remaining_ms)
            current = snapshot.state.current
            selection = QuestionStrategy.load(ports, plan, snapshot, fresh)
            if suggestion and out.verification and out.verification.supported:
                if replace(window, context=fresh).allows_follow_up:
                    selection.check_dynamic(follow_up_id, suggestion.proposed_text)
                    question = Question(follow_up_id, snapshot.job_id, current.main_index,
                                        suggestion.proposed_text, current.question_id)
                    action = OrchestratorDecision(ref, Decision.FOLLOW_UP, question,
                                                  suggestion.trigger_keywords)
                    return _project(snapshot, replace(out, reason="verified_follow_up"), action)
                out = replace(out, fallback="follow_up_no_longer_allowed")

            index = current.main_index + 1
            if (index >= snapshot.policy.main_question_count or fresh.remaining_ms == 0
                    or fresh.remaining_ms < snapshot.policy.min_main_ms):
                action = OrchestratorDecision(ref, Decision.READY_TO_END, None)
            else:
                action = OrchestratorDecision(ref, Decision.NEXT_QUESTION, selection.next_main(index))
            return _project(snapshot, replace(out, reason=action.decision.value), action)

        except ContextError as error:
            return replace(out, reason=error.reason)
        except OutputError as error:
            out = replace(out, reason=error.reason, record=error.record)
        except (SelectionError, PromptError, DecisionError) as error:
            out = replace(out, reason=str(error))
        except PortError as error:
            out = replace(out, reason=error.code.value)
            if window is None or error.code in (
                Failure.CONTEXT_STALE, Failure.SCOPE_MISMATCH, Failure.ACCESS_DENIED,
                Failure.ORIGIN_MISMATCH, Failure.INVALID_REQUEST
            ):
                return out
            retryable = task.action == "answer" and error.retryable
        # 失败也可能迟到。不把旧任务的超时写入一个已结束或已换轮的会话。
        try:
            read_current(ports, window)
        except PortError as error:
            return replace(out, reason=error.code.value)
        return _project(snapshot, out, GenerationFailed(task.scope.ref, retryable))


@dataclass(frozen=True, slots=True)
class ReviewSnapshot:
    """受信后端同一事务内重读。issued 是编排器原始留档，后两项来自独立权威记录。"""

    snapshot: SessionSnapshot
    task: ContextTask
    issued: Outcome
    evidence: EvidenceBundle | None
    verification: Verification | None


class ReviewSource(Protocol):
    """仅由后端装配。鉴权后按任务取最新状态、有效证据和核验记录，不得回显送审对象。"""

    @property
    def origin(self) -> Origin: ...

    def read_for_review(self, scope: ContextRequest) -> ReviewSnapshot | None: ...


@dataclass(frozen=True, slots=True)
class SubmissionReviewer:
    """进程内预提交复查。摘要只做一致性比对，信任来自后端装配和授权读取。

    不将此接口暴露给浏览器或模型。后端必须在持锁或版本条件写事务内调用，
    自行保证任务唯一、撤销检查与幂等。返回的 Outcome 不是权限凭证或写入回执。
    """

    source: ReviewSource

    def for_commit(self, scope: ContextRequest, candidate: Outcome) -> Outcome | Rejected:
        """正式调用入口。禁止以模拟来源申请提交。"""
        if self.source.origin is not Origin.SERVICE:
            return Rejected("service_source_required")
        return self.recheck(scope, candidate)

    def recheck(self, scope: ContextRequest, candidate: Outcome) -> Outcome | Rejected:
        """同一套规则也供 test_double 复测。只返回权威资料重建的结果。"""
        if (type(candidate) is not Outcome or type(scope) is not ContextRequest
                or candidate.scope != scope or candidate.origin is not self.source.origin
                or type(candidate.transition) is not CandidateTransition):
            return Rejected("invalid_candidate")
        try:
            fresh = self.source.read_for_review(scope)
        except (PortError, TimeoutError, ConnectionError):
            return Rejected("review_unavailable")
        if (type(fresh) is not ReviewSnapshot or type(fresh.task) is not ContextTask
                or fresh.task.scope != scope or type(fresh.snapshot) is not SessionSnapshot):
            return Rejected("missing_or_stale_review")
        snapshot, issued = fresh.snapshot, fresh.issued
        try:
            _check_task(snapshot, fresh.task)
        except ContextError as error:
            return Rejected(error.reason)
        if type(issued) is not Outcome or issued != candidate:
            return Rejected("issued_outcome_mismatch")
        if issued.verification != fresh.verification or issued.evidence != fresh.evidence:
            return Rejected("review_record_mismatch")
        action = issued.action
        if (type(action) not in (GenerationFailed, OrchestratorDecision)
                or action.ref != scope.ref):
            return Rejected("action_mismatch")
        if isinstance(action, OrchestratorDecision) and action.decision is Decision.FOLLOW_UP:
            if fresh.task.action != "answer" or not fresh.task.max_follow_ups:
                return Rejected("follow_up_not_allowed")
        if fresh.verification is not None:
            if type(fresh.verification) is not Verification:
                return Rejected("invalid_verification_record")
            snapshot = replace(snapshot, remaining_ms=min(snapshot.remaining_ms,
                                                          fresh.verification.remaining_ms))
        rebuilt = _project(snapshot, issued, action)
        if rebuilt.transition is None:
            return Rejected(rebuilt.reason)
        if rebuilt != issued:
            return Rejected("projection_mismatch")
        return rebuilt
