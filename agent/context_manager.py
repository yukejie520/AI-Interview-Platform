"""I2 在线任务的只读上下文。只处理已受理输入，不调用模型或推进面试。"""

import json
from dataclasses import asdict, dataclass, replace
from typing import Literal

from .contracts import (
    ConfirmedAnswer, GenerationRef, Modality, Policy, Question, SessionSnapshot, Status, natural,
)
from .ports import AgentPorts, BankRequest, ContextRequest, HistoryMessage, InterviewContext
from .state_machine import _valid_snapshot, follow_up_budget_allows


class ContextError(Exception):
    """任务与证据不一致时只返回原因码，不携带回答原文。端口错误原样上抛。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ContextTask:
    """I2 在本进程的输入，scope 取受理后版本。跳过时 answer 必须为空。"""

    scope: ContextRequest
    action: Literal["answer", "skip"]
    answer: ConfirmedAnswer | None
    max_follow_ups: int


@dataclass(frozen=True, slots=True)
class CharacterBudget:
    """测试用 Unicode 字符预算。reserved 为封装和输出预留，均非模型 Token。"""

    limit: int
    reserved: int = 0

    def __post_init__(self) -> None:
        if not natural(self.limit) or not natural(self.reserved) or self.reserved > self.limit:
            raise ValueError("invalid_character_budget")


@dataclass(frozen=True, slots=True)
class Exchange:
    """引用 I1 中的原始消息。只有当前跳题允许保留无回答的问句。"""

    question: HistoryMessage
    answer: HistoryMessage | None


@dataclass(frozen=True, slots=True)
class ContextWindow:
    """context.history 是唯一计入输入的消息序列。current 和 parent 仅作索引。"""

    context: InterviewContext
    action: Literal["answer", "skip"]
    category: str
    modality: Modality | None
    max_follow_ups: int
    current: Exchange
    parent: Exchange | None
    required_chars: int
    used_chars: int
    omitted_messages: int
    summary_omitted: bool
    policy: Policy

    @property
    def allows_follow_up(self) -> bool:
        return (self.action == "answer" and self.parent is None and self.max_follow_ups > 0
                and follow_up_budget_allows(self.policy, self.context.follow_ups_used,
                                            self.context.remaining_ms))


def _check_task(snapshot: SessionSnapshot, task: ContextTask) -> Question:
    # 复用 A01 校验，含任务链、轮次、已确认语音凭据和岗位的结构约束。
    if not _valid_snapshot(snapshot) or snapshot.state.status != Status.GENERATING:
        raise ContextError("inactive_snapshot")
    state = snapshot.state
    q, generation = state.current, state.generation
    if q is None or generation is None:
        raise ContextError("missing_generation")
    expected = GenerationRef(snapshot.session_id, state.version, state.turn, q.question_id,
                             snapshot.job_id, generation.generation_id)
    if (not isinstance(task, ContextTask) or not isinstance(task.scope, ContextRequest)
            or task.scope.ref != expected
            or not natural(task.max_follow_ups)):
        raise ContextError("task_mismatch")
    policy = snapshot.policy
    if task.max_follow_ups > min(policy.max_follow_ups_per_main, policy.max_follow_ups_total):
        raise ContextError("follow_up_limit_mismatch")
    saved, supplied = generation.answer, task.answer
    if saved is None:
        if task.action != "skip" or supplied is not None:
            raise ContextError("skip_mismatch")
    elif task.action != "answer" or not isinstance(supplied, ConfirmedAnswer):
        raise ContextError("answer_required")
    elif (supplied.message_id != saved.message_id or supplied.question_id != saved.question_id
          or supplied.modality != saved.modality or supplied.final_text != saved.final_text
          or supplied.confirmation_id not in (None, saved.confirmation_id)):
        # I2 只传已确认文本和消息身份，语音凭据以受理记录为准，不要求再次传输。
        raise ContextError("accepted_answer_mismatch")
    return q


def _index(history: tuple[HistoryMessage, ...], asked: frozenset[str]) -> dict[str, Exchange]:
    """在裁剪前检查唯一性。按题号和角色区分原文，不把系统通知当作回答。"""
    if not history:
        raise ContextError("empty_history")
    questions: dict[str, HistoryMessage] = {}
    answers: dict[str, HistoryMessage] = {}
    for msg in history:
        if msg.role == "system":
            continue
        key = msg.question_id
        if key is None or key not in asked:
            raise ContextError("unknown_question")
        if msg.role == "interviewer":
            if key in questions:
                raise ContextError("ambiguous_question")
            questions[key] = msg
        else:
            if key in answers:
                raise ContextError("ambiguous_answer")
            answers[key] = msg
    result = {}
    for key, question in questions.items():
        answer = answers.get(key)
        if answer is not None and answer.seq <= question.seq:
            raise ContextError("answer_before_question")
        result[key] = Exchange(question, answer)
    return result


def _check_relation(pair: Exchange, main_index: int | None, parent_id: str | None) -> None:
    # I1 可省略部分关系字段，此时按权威快照的父题 ID 定位，绝不猜测相邻题。
    for msg in (pair.question, pair.answer):
        if msg is None:
            continue
        if main_index is None:
            main_index = msg.main_index
        if (msg.main_index not in (None, main_index)
                or msg.parent_question_id not in (None, parent_id)
                or msg.follow_up not in (None, parent_id is not None)):
            raise ContextError("question_relation_mismatch")


def _locate(pairs: dict[str, Exchange], q: Question,
            accepted: ConfirmedAnswer | None) -> tuple[Exchange, Exchange | None]:
    current = pairs.get(q.question_id)
    if current is None:
        raise ContextError("missing_current_question")
    if current.question.text != q.text:
        raise ContextError("question_text_mismatch")
    _check_relation(current, q.main_index, q.parent_question_id)
    reply = current.answer
    if accepted is None:
        if reply is not None:
            raise ContextError("unexpected_skip_answer")
    elif reply is None:
        raise ContextError("missing_current_answer")
    elif reply.message_id != accepted.message_id:
        raise ContextError("answer_id_mismatch")
    elif reply.text != accepted.final_text:
        raise ContextError("answer_text_mismatch")

    if q.parent_question_id is None:
        return current, None
    parent = pairs.get(q.parent_question_id)
    if parent is None:
        raise ContextError("missing_parent_question")
    _check_relation(parent, q.main_index, None)
    if parent.answer is None:
        raise ContextError("missing_parent_answer")
    if parent.answer.seq >= current.question.seq:
        raise ContextError("invalid_parent_order")
    return current, parent


def _groups(context: InterviewContext, pairs: dict[str, Exchange],
            current: Exchange, parent: Exchange | None) -> dict[str, list[HistoryMessage]]:
    """按主问题分组。可选旧轮的孤立消息不进入窗口，已明确要求的缺口由调用方拒绝。"""
    groups: dict[str, list[HistoryMessage]] = {}
    first = parent or current
    # 当前主题下标由快照确认。旧题仅检查显式下标，不用消息位置补齐缺失项。
    owners = {context.main_index: first.question.question_id}
    for msg in context.history:
        if msg.role == "system" or msg.question_id is None:
            continue
        key = msg.question_id
        pair = pairs.get(key)
        if pair is current or (parent is not None and pair is parent):
            root = first.question.question_id
        else:
            if msg.seq >= first.question.seq:
                raise ContextError("interleaved_turn")
            if pair is None:
                continue
            root = pair.question.parent_question_id or key
            if pair.question.follow_up and root == key:
                continue
            index = pair.question.main_index
            if root != key:
                main = pairs.get(root)
                if main is None or main.answer is None:
                    continue
                if (main.question.parent_question_id is not None or main.question.follow_up
                        or main.answer.seq >= pair.question.seq):
                    raise ContextError("invalid_parent_order")
                index = main.question.main_index
                if index is None:
                    index = main.answer.main_index
            _check_relation(pair, index, pair.question.parent_question_id)
            if msg.main_index is not None and owners.setdefault(msg.main_index, root) != root:
                raise ContextError("main_index_conflict")
            if pair.answer is None:
                continue
        if root is not None:
            groups.setdefault(root, []).append(msg)
    # 同一主问题及追问共享一个下标。按主问题的实际提问顺序检查，允许缺项和跳号。
    if len(set(owners.values())) != len(owners):
        raise ContextError("main_index_conflict")
    if sorted(owners, key=lambda i: pairs[owners[i]].question.seq) != sorted(owners):
        raise ContextError("main_index_out_of_order")
    return groups


def _chars(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _select(context: InterviewContext, groups: dict[str, list[HistoryMessage]],
            required_ids: frozenset[str], budget: CharacterBudget, base: int
            ) -> tuple[tuple[HistoryMessage, ...], int, int]:
    """整组保留指定证据，再按最近一条消息优先选取可选轮次。最终恢复原始顺序。"""
    retained: set[str] = set()
    available = budget.limit - budget.reserved
    used = base
    optional = []
    # base 已计入空数组的方括号。以下计入消息及分隔逗号，不重复计算原话。
    for group in groups.values():
        ids = {msg.message_id for msg in group}
        size = sum(_chars(asdict(msg)) + 1 for msg in group)
        if ids.isdisjoint(required_ids):
            optional.append((group[-1].seq, ids, size))
        else:
            used += size - (0 if retained else 1)
            retained.update(ids)
    if not required_ids <= retained:
        raise ContextError("missing_required_evidence")
    if used > available:
        raise ContextError("context_limit_exceeded")
    required = used
    for _, ids, size in sorted(optional, reverse=True):
        if used + size <= available:
            retained.update(ids)
            used += size
    return tuple(m for m in context.history if m.message_id in retained), required, used


@dataclass(frozen=True, slots=True)
class ContextManager:
    ports: AgentPorts

    def build(self, snapshot: SessionSnapshot, task: ContextTask, budget: CharacterBudget,
              *, required_message_ids: frozenset[str] = frozenset()) -> ContextWindow:
        """构造单次在线窗口。保留必要历史原文，未经来源绑定的 I1 摘要不进入窗口。"""
        q = _check_task(snapshot, task)
        context = self.ports.read_context(task.scope)
        if (context.main_index != q.main_index
                or context.follow_ups_used != snapshot.state.follow_ups_used):
            raise ContextError("progress_mismatch")
        pairs = _index(context.history, snapshot.state.asked_ids)
        current, parent = _locate(pairs, q, task.answer)
        groups = _groups(context, pairs, current, parent)

        # I1 没有题型。按本场版本查已发布主问题，追问继承主问题题型，不推测类别。
        bank = self.ports.read_bank(BankRequest(snapshot.job_id, context.question_bank_version))
        main = (parent or current).question
        entry = next((item for item in bank.items if item.question_id == main.question_id), None)
        if entry is None or entry.text != main.text:
            raise ContextError("main_question_not_in_bank")

        # 版本相同期间有效时间仍可能流逝，取两个服务端读数中较小值，不决定结束策略。
        header = replace(context, history=(), summary="",
                         remaining_ms=min(snapshot.remaining_ms, context.remaining_ms))
        modality = task.answer.modality if task.answer else None
        # I2 给出上限，窗口只能使用本场尚未消耗的额度。动作合法性仍由 A01 裁决。
        limit = min(task.max_follow_ups, snapshot.policy.max_follow_ups_total - context.follow_ups_used)
        # 固定元数据及每条原始消息以紧凑 JSON 计字符。索引、统计与摘要不作为模型输入。
        base = _chars({**asdict(header), "origin": header.origin.value, "action": task.action,
                       "category": entry.category, "max_follow_ups": limit,
                       "modality": modality.value if modality else None})
        required = required_message_ids | {current.question.message_id}
        selected, minimum, used = _select(context, groups, required, budget, base)
        return ContextWindow(replace(header, history=selected), task.action, entry.category,
                             modality, limit, current, parent, minimum, used,
                             len(context.history) - len(selected), bool(context.summary), snapshot.policy)
