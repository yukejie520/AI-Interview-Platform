"""进程内的业务类型，不替代 HTTP 合同。版本、标识及确认记录由服务端提供。"""

from dataclasses import dataclass, field
from enum import Enum
from typing import TypeAlias


class Status(Enum):
    AWAITING_ANSWER = "awaiting_answer"
    GENERATING = "generating"
    GENERATION_FAILED = "generation_failed"
    PAUSED = "paused"
    READY_TO_END = "ready_to_end"
    ENDED = "ended"


class Modality(Enum):
    TEXT = "text"
    VOICE = "voice"


class Decision(Enum):
    FOLLOW_UP = "follow_up"
    NEXT_QUESTION = "next_question"
    READY_TO_END = "ready_to_end"


def nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def natural(value: object) -> bool:
    # bool 是 int 的子类，不能当作版本或计数。
    return type(value) is int and value >= 0


@dataclass(frozen=True, slots=True, kw_only=True)
class Policy:
    """外部批准的场次规则。时间阈值以毫秒为单位，不提供生产默认值。"""

    main_question_count: int
    max_follow_ups_per_main: int
    max_follow_ups_total: int
    min_follow_up_ms: int
    min_main_ms: int
    max_retries: int
    supports_pause: bool
    supports_skip: bool

    def __post_init__(self) -> None:
        if not all(map(natural, (self.main_question_count, self.max_follow_ups_per_main,
                                 self.max_follow_ups_total, self.min_follow_up_ms,
                                 self.min_main_ms, self.max_retries))):
            raise ValueError("invalid_policy_counter")
        if not self.main_question_count:
            raise ValueError("empty_question_plan")
        if type(self.supports_pause) is not bool or type(self.supports_skip) is not bool:
            raise ValueError("invalid_capability")


@dataclass(frozen=True, slots=True)
class Question:
    question_id: str
    job_id: str
    main_index: int
    text: str
    parent_question_id: str | None = None


@dataclass(frozen=True, slots=True)
class TurnRef:
    session_id: str
    expected_version: int
    turn: int
    question_id: str


@dataclass(frozen=True, slots=True)
class VoiceConfirmation:
    """服务端查得的当前有效 V4 记录。授权、撤销、过期和一次性消费由后端保证。"""

    ref: TurnRef
    guest_id: str
    confirmation_id: str
    task_id: str
    audio_id: str
    revision: int
    final_text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConfirmedAnswer:
    """C1 候选写入的统一回答。生成与重试只使用确认后的原样文本。"""

    message_id: str
    question_id: str
    modality: Modality
    final_text: str = field(repr=False)
    confirmation_id: str | None = None


@dataclass(frozen=True, slots=True)
class Generation:
    """当前输入的任务链。answer 为空仅代表 C2，重试沿用原消息。"""

    attempts: tuple[str, ...]
    answer: ConfirmedAnswer | None
    retryable: bool = False

    @property
    def generation_id(self) -> str:
        return self.attempts[-1]

    @property
    def retry_of(self) -> str | None:
        return self.attempts[-2] if len(self.attempts) > 1 else None


@dataclass(frozen=True, slots=True)
class SessionState:
    """可投影的状态值。turn 由已处理输入推导，主问题和追问均计入。"""

    status: Status
    version: int
    current: Question | None
    asked_ids: frozenset[str]
    answered: int = 0
    skipped: int = 0
    follow_ups_used: int = 0
    generation: Generation | None = None

    @property
    def turn(self) -> int:
        return self.answered + self.skipped


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionSnapshot:
    """后端提供的权威快照。每次校验重新取有效时间和最新确认记录。"""

    session_id: str
    guest_id: str
    job_id: str
    policy: Policy
    remaining_ms: int
    state: SessionState
    confirmation: VoiceConfirmation | None = None


@dataclass(frozen=True, slots=True)
class Submit:
    ref: TurnRef
    generation_id: str
    message_id: str
    modality: Modality
    final_text: str = field(repr=False)
    original_text: str | None = field(default=None, repr=False)
    confirmation_id: str | None = None


@dataclass(frozen=True, slots=True)
class Skip:
    ref: TurnRef
    generation_id: str


@dataclass(frozen=True, slots=True)
class Control:
    session_id: str
    expected_version: int


@dataclass(frozen=True, slots=True)
class Pause(Control):
    pass


@dataclass(frozen=True, slots=True)
class Resume(Control):
    pass


@dataclass(frozen=True, slots=True)
class End(Control):
    reason: str


@dataclass(frozen=True, slots=True)
class Retry(Control):
    failed_generation_id: str
    new_generation_id: str


@dataclass(frozen=True, slots=True)
class GenerationRef(TurnRef):
    job_id: str
    generation_id: str


@dataclass(frozen=True, slots=True)
class GenerationFailed:
    ref: GenerationRef
    retryable: bool


@dataclass(frozen=True, slots=True)
class ModelSuggestion:
    """不受信的建议，无权签发任务、题目或触发转移。"""

    message_id: str
    suggested_action: Decision
    proposed_text: str
    trigger_keywords: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OrchestratorDecision:
    """I2 控制字段投影。只接收编排器已审题目，语义核验由上游负责。"""

    ref: GenerationRef
    decision: Decision
    next_question: Question | None
    trigger_keywords: tuple[str, ...] = ()


Action: TypeAlias = Submit | Skip | Pause | Resume | End | Retry | GenerationFailed | OrchestratorDecision


@dataclass(frozen=True, slots=True)
class CandidateTransition:
    """仅供后端复查的写入建议，不能作为下一次调用的权威快照。"""

    session_id: str
    expected_version: int
    projected: SessionState


@dataclass(frozen=True, slots=True)
class AppliedResult:
    """仅后端提交成功后可从持久化结果构造。状态机不返回此类型。"""

    snapshot: SessionSnapshot
    previous_version: int
    generation_id: str | None


@dataclass(frozen=True, slots=True)
class Rejected:
    reason: str


@dataclass(frozen=True, slots=True)
class AlreadyEnded:
    """S5 重放标记。调用方读取原回执，不重新申请报告。"""

    session_id: str
    version: int
