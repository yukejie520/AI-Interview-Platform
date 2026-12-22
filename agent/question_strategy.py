"""只消费本场经批准的题型序列和已发布题库。没有默认难度、比例或题族规则。"""

from dataclasses import dataclass
from unicodedata import normalize

from .context_manager import ContextWindow
from .contracts import Question, SessionSnapshot, nonblank
from .ports import AgentPorts, BankRequest, InterviewContext, QuestionBank
from .prompt_manager import _CATEGORIES


class SelectionError(Exception):
    """题库缺配或出题约束冲突，不等于面试自然完成。"""


@dataclass(frozen=True, slots=True)
class InterviewPlan:
    """服务端固定的内部配置，每道主问题对应一个已批准的题型。"""

    bank: BankRequest
    rubric_version: str
    categories: tuple[str, ...]
    knowledge_version: str | None = None

    def check(self, window: ContextWindow) -> None:
        ctx = window.context
        if (self.bank != BankRequest(ctx.scope.ref.job_id, ctx.question_bank_version)
                or self.rubric_version != ctx.rubric_version
                or not isinstance(self.categories, tuple)
                or len(self.categories) != window.policy.main_question_count
                or any(not isinstance(c, str) or c not in _CATEGORIES for c in self.categories)
                or _CATEGORIES.get(window.category) != _CATEGORIES[self.categories[ctx.main_index]]):
            raise SelectionError("plan_mismatch")


def _key(text: str) -> str:
    # 确定性去重，近义改写仍需独立审查。
    return "".join(normalize("NFKC", text).casefold().split()).rstrip("。?!.！")


@dataclass(frozen=True, slots=True)
class QuestionStrategy:
    plan: InterviewPlan
    bank: QuestionBank
    asked: frozenset[str]
    seen_text: frozenset[str]

    @classmethod
    def load(cls, ports: AgentPorts, plan: InterviewPlan, snapshot: SessionSnapshot,
             history: InterviewContext) -> "QuestionStrategy":
        # A02 对混岗、混版本、未发布及重复 ID 的整批响应拒收。
        bank = ports.read_bank(plan.bank)
        if any(item.category not in _CATEGORIES for item in bank.items):
            raise SelectionError("unknown_category")
        current = snapshot.state.current
        if current is None:
            raise SelectionError("missing_current")
        main_id = current.parent_question_id or current.question_id
        entries = {item.question_id: item for item in bank.items}
        main = entries.get(main_id)
        if (main is None or _CATEGORIES[main.category] != _CATEGORIES[plan.categories[current.main_index]]
                or (current.parent_question_id and current.question_id in entries)):
            raise SelectionError("bank_main_mismatch")
        asked = snapshot.state.asked_ids
        texts = {item.question_id: item.text for item in bank.items if item.question_id in asked}
        for msg in history.history:
            if msg.role == "interviewer":
                if msg.question_id not in asked or texts.get(msg.question_id, msg.text) != msg.text:
                    raise SelectionError("question_history_mismatch")
                item = entries.get(msg.question_id)
                if item and (msg.follow_up or msg.parent_question_id is not None
                             or (msg.main_index is not None and _CATEGORIES[item.category]
                                 != _CATEGORIES[plan.categories[msg.main_index]])):
                    raise SelectionError("question_plan_conflict")
                texts[msg.question_id] = msg.text
        if texts.keys() != asked:
            raise SelectionError("missing_question_history")
        return cls(plan, bank, asked, frozenset(_key(t) for t in texts.values()))

    def next_main(self, index: int) -> Question:
        category = _CATEGORIES[self.plan.categories[index]]
        eligible = (item for item in self.bank.items if item.question_id not in self.asked
                    and _CATEGORIES[item.category] == category and _key(item.text)
                    and _key(item.text) not in self.seen_text)
        selected = min(eligible, key=lambda item: item.question_id, default=None)
        if selected is None:
            raise SelectionError("no_eligible_main")
        # 沿用 A03 当前的主问题 ID 直连约定，最终映射由后端确认。
        return Question(selected.question_id, self.plan.bank.job_id, index, selected.text)

    def check_dynamic(self, question_id: str | None, text: str) -> None:
        key = _key(text)
        if (not nonblank(question_id) or question_id in self.asked
                or any(item.question_id == question_id for item in self.bank.items)):
            raise SelectionError("invalid_dynamic_id")
        if not key or key in self.seen_text or any(_key(i.text) == key for i in self.bank.items):
            raise SelectionError("repeated_or_bank_question")
