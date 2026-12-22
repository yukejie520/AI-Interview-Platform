"""六态纯规则。调用方先鉴权、查幂等回执，提交前再用最新快照复查。"""

from dataclasses import replace

from .contracts import (
    Action, AlreadyEnded, CandidateTransition, ConfirmedAnswer, Decision, End,
    Generation, GenerationFailed, GenerationRef, Modality, OrchestratorDecision,
    Pause, Policy, Question, Rejected, Resume, Retry, SessionSnapshot, SessionState,
    Skip, Status, Submit, TurnRef, VoiceConfirmation, natural, nonblank,
)

# 合同 S1 的岗位范围。服务端仍负责校验题库、岗位权限和题目发布状态。
SUPPORTED_JOBS = ("java-backend", "web-frontend")


def _valid_question(q: Question, job_id: str, index: int) -> bool:
    return (isinstance(q, Question) and nonblank(q.question_id) and nonblank(q.text)
            and q.job_id == job_id and natural(q.main_index) and q.main_index == index)


def initial_state(job_id: str, first: Question, version: int) -> SessionState | Rejected:
    """S1 首题、岗位和初始版本由服务端分配。这里只构造初值。"""
    if not natural(version):
        return Rejected("invalid_version")
    if job_id not in SUPPORTED_JOBS:
        return Rejected("unsupported_job")
    if not _valid_question(first, job_id, 0) or first.parent_question_id is not None:
        return Rejected("invalid_first_question")
    return SessionState(Status.AWAITING_ANSWER, version, first, frozenset({first.question_id}))


def _valid_task(task: Generation, state: SessionState, policy: Policy) -> bool:
    if not isinstance(task, Generation) or type(task.retryable) is not bool:
        return False
    ids = task.attempts
    if (not isinstance(ids, tuple) or not ids or not all(map(nonblank, ids))
            or len(set(ids)) != len(ids) or len(ids) - 1 > policy.max_retries
            or (task.retryable and state.status != Status.GENERATION_FAILED)):
        return False
    a = task.answer
    if a is None:
        return state.skipped > 0 and len(ids) == 1
    return (isinstance(a, ConfirmedAnswer) and state.answered > 0
            and state.current is not None and a.question_id == state.current.question_id
            and nonblank(a.message_id) and nonblank(a.final_text)
            and ((a.modality == Modality.TEXT and a.confirmation_id is None)
                 or (a.modality == Modality.VOICE and nonblank(a.confirmation_id))))


def _valid_snapshot(snapshot: SessionSnapshot) -> bool:
    if not isinstance(snapshot, SessionSnapshot):
        return False
    s, p = snapshot.state, snapshot.policy
    if (not isinstance(p, Policy) or not isinstance(s, SessionState)
            or not isinstance(s.status, Status)
            or snapshot.job_id not in SUPPORTED_JOBS
            or not nonblank(snapshot.session_id) or not nonblank(snapshot.guest_id)
            or not all(map(natural, (s.version, s.answered, s.skipped, s.follow_ups_used,
                                     snapshot.remaining_ms)))
            or not isinstance(s.asked_ids, frozenset) or not all(map(nonblank, s.asked_ids))):
        return False

    # 待答或暂停时仅当前题尚未处理。生成或生成失败时当前题已计入 turn。
    count = len(s.asked_ids)
    mains = count - s.follow_ups_used
    if (not 1 <= mains <= p.main_question_count or s.version < s.turn
            or s.follow_ups_used > min(p.max_follow_ups_total, mains, s.answered)
            or (s.follow_ups_used and not p.max_follow_ups_per_main)):
        return False
    if s.status in (Status.ENDED, Status.READY_TO_END):
        return (s.current is None and s.generation is None and
                (s.turn == count or (s.status == Status.ENDED and s.turn == count - 1)))
    q = s.current
    if (q is None or not _valid_question(q, snapshot.job_id, mains - 1)
            or q.question_id not in s.asked_ids):
        return False
    if q.parent_question_id is not None:
        if (not nonblank(q.parent_question_id) or q.parent_question_id == q.question_id
                or q.parent_question_id not in s.asked_ids or not s.follow_ups_used):
            return False
    elif s.follow_ups_used >= mains:
        return False
    if s.status in (Status.GENERATING, Status.GENERATION_FAILED):
        return s.turn == count and s.generation is not None and _valid_task(s.generation, s, p)
    return s.turn == count - 1 and s.generation is None


def _answer(snapshot: SessionSnapshot, action: Submit) -> ConfirmedAnswer | Rejected:
    if not nonblank(action.message_id) or not nonblank(action.final_text):
        return Rejected("invalid_answer")
    if action.modality == Modality.TEXT:
        if not nonblank(action.original_text) or action.confirmation_id is not None:
            return Rejected("invalid_text_input")
    elif action.modality == Modality.VOICE:
        c = snapshot.confirmation
        if not isinstance(c, VoiceConfirmation) or not nonblank(action.confirmation_id):
            return Rejected("voice_unconfirmed")
        if (action.original_text is not None or c.guest_id != snapshot.guest_id
                or c.ref != action.ref or not natural(c.ref.turn)
                or not natural(c.ref.expected_version) or not natural(c.revision)
                or not nonblank(c.task_id) or not nonblank(c.audio_id)
                or c.audio_id.startswith(("local-", "blob:"))
                or c.confirmation_id != action.confirmation_id or c.final_text != action.final_text):
            return Rejected("confirmation_mismatch")
    else:
        return Rejected("invalid_modality")
    return ConfirmedAnswer(action.message_id, action.ref.question_id, action.modality,
                           action.final_text, action.confirmation_id)


def _accept(snapshot: SessionSnapshot, action: Submit | Skip) -> SessionState | Rejected:
    s = snapshot.state
    if s.status != Status.AWAITING_ANSWER:
        return Rejected("not_awaiting_answer")
    if not nonblank(action.generation_id):
        return Rejected("invalid_generation_id")
    if isinstance(action, Skip):
        if not snapshot.policy.supports_skip:
            return Rejected("skip_disabled")
        return replace(s, status=Status.GENERATING, skipped=s.skipped + 1,
                       generation=Generation((action.generation_id,), None))
    answer = _answer(snapshot, action)
    if isinstance(answer, Rejected):
        return answer
    return replace(s, status=Status.GENERATING, answered=s.answered + 1,
                   generation=Generation((action.generation_id,), answer))


def _retry(snapshot: SessionSnapshot, action: Retry) -> SessionState | Rejected:
    s = snapshot.state
    task = s.generation
    if s.status != Status.GENERATION_FAILED or task is None:
        return Rejected("not_generation_failed")
    if action.failed_generation_id != task.generation_id:
        return Rejected("generation_mismatch")
    # C5 只授权重试仍为当前输入的原答。跳题失败的恢复方式尚未约定。
    if task.answer is None or not task.retryable:
        return Rejected("not_retryable")
    if len(task.attempts) - 1 >= snapshot.policy.max_retries or not snapshot.remaining_ms:
        return Rejected("retry_budget_exhausted")
    if not nonblank(action.new_generation_id) or action.new_generation_id in task.attempts:
        return Rejected("invalid_generation_id")
    retry = Generation(task.attempts + (action.new_generation_id,), task.answer)
    return replace(s, status=Status.GENERATING, generation=retry)


def follow_up_budget_allows(policy: Policy, used: int, remaining_ms: int) -> bool:
    """输入窗口和最终状态机共用同一额度与时间边界。"""
    return (policy.max_follow_ups_per_main > 0
            and used < min(policy.max_follow_ups_total, policy.main_question_count)
            and remaining_ms > 0 and remaining_ms >= policy.min_follow_up_ms)


def _decide(snapshot: SessionSnapshot, action: OrchestratorDecision) -> SessionState | Rejected:
    s, p, ms = snapshot.state, snapshot.policy, snapshot.remaining_ms
    q, new, words = s.current, action.next_question, action.trigger_keywords
    assert q is not None and s.generation is not None  # 已验证 generating 快照
    if not isinstance(words, tuple) or not all(map(nonblank, words)):
        return Rejected("invalid_keywords")
    has_next = q.main_index + 1 < p.main_question_count and ms > 0 and ms >= p.min_main_ms
    used = s.follow_ups_used
    if action.decision == Decision.READY_TO_END:
        if new is not None or words or has_next:
            return Rejected("invalid_ready_to_end")
        return replace(s, status=Status.READY_TO_END, current=None, generation=None)

    if not isinstance(new, Question) or not nonblank(new.question_id):
        return Rejected("missing_question")
    if new.question_id in s.asked_ids:
        return Rejected("repeated_question")
    if action.decision == Decision.FOLLOW_UP:
        answer = s.generation.answer
        if answer is None:
            return Rejected("skip_cannot_follow_up")
        # 当前合同只有一层父子题。即使配置较宽也不允许追问再派生。
        if (q.parent_question_id is not None or new.parent_question_id != q.question_id
                or not _valid_question(new, snapshot.job_id, q.main_index)):
            return Rejected("invalid_follow_up")
        if not follow_up_budget_allows(p, used, ms):
            return Rejected("follow_up_budget_exhausted")
        if not words or any(word not in answer.final_text for word in words):
            return Rejected("unsupported_trigger")
        used += 1
    elif action.decision == Decision.NEXT_QUESTION:
        if (words or not has_next or new.parent_question_id is not None
                or not _valid_question(new, snapshot.job_id, q.main_index + 1)):
            return Rejected("invalid_next_question")
    else:
        return Rejected("invalid_decision")
    return replace(s, status=Status.AWAITING_ANSWER, current=new, generation=None,
                   asked_ids=s.asked_ids | {new.question_id}, follow_ups_used=used)


def _generate(snapshot: SessionSnapshot,
              action: GenerationFailed | OrchestratorDecision) -> SessionState | Rejected:
    s, ref = snapshot.state, action.ref
    if s.status != Status.GENERATING or s.generation is None:
        return Rejected("not_generating")
    if (not isinstance(ref, GenerationRef) or ref.job_id != snapshot.job_id
            or ref.generation_id != s.generation.generation_id):
        return Rejected("generation_mismatch")
    if isinstance(action, GenerationFailed):
        if type(action.retryable) is not bool:
            return Rejected("invalid_retry_flag")
        return replace(s, status=Status.GENERATION_FAILED,
                       generation=replace(s.generation, retryable=action.retryable))
    return _decide(snapshot, action)


def _project(snapshot: SessionSnapshot, action: Action) -> SessionState | Rejected:
    s = snapshot.state
    if isinstance(action, End):
        if action.reason not in ("user", "completed"):
            return Rejected("invalid_end_reason")
        return replace(s, status=Status.ENDED, current=None, generation=None)
    if isinstance(action, (Pause, Resume)):
        if not snapshot.policy.supports_pause:
            return Rejected("pause_disabled")
        if isinstance(action, Pause):
            if s.status != Status.AWAITING_ANSWER:
                return Rejected("cannot_pause")
            return replace(s, status=Status.PAUSED)
        if s.status != Status.PAUSED:
            return Rejected("not_paused")
        return replace(s, status=Status.AWAITING_ANSWER)
    if isinstance(action, Retry):
        return _retry(snapshot, action)
    if not natural(action.ref.turn) or action.ref.turn != s.turn:
        return Rejected("turn_mismatch")
    if s.current is None or action.ref.question_id != s.current.question_id:
        return Rejected("question_mismatch")
    if isinstance(action, (Submit, Skip)):
        return _accept(snapshot, action)
    return _generate(snapshot, action)


def propose(snapshot: SessionSnapshot, action: Action) -> CandidateTransition | Rejected | AlreadyEnded:
    """按 S2 权威快照检查新动作。无 I/O，候选版本和预算仅在后端提交后生效。"""
    if not _valid_snapshot(snapshot):
        return Rejected("invalid_snapshot")
    if isinstance(action, (Submit, Skip, GenerationFailed, OrchestratorDecision)):
        ref = action.ref
        if not isinstance(ref, TurnRef):
            return Rejected("invalid_reference")
    elif isinstance(action, (Pause, Resume, End, Retry)):
        ref = action
    else:
        return Rejected("unsupported_action")
    if ref.session_id != snapshot.session_id:
        return Rejected("session_mismatch")
    s = snapshot.state
    if not natural(ref.expected_version):
        return Rejected("invalid_version")
    if s.status == Status.ENDED:
        if isinstance(action, End) and action.reason in ("user", "completed"):
            return AlreadyEnded(snapshot.session_id, s.version)
        return Rejected("session_ended")
    if ref.expected_version != s.version:
        return Rejected("version_mismatch")
    projected = _project(snapshot, action)
    if isinstance(projected, Rejected):
        return projected
    return CandidateTransition(snapshot.session_id, s.version, replace(projected, version=s.version + 1))
