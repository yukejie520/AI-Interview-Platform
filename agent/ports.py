"""Agent 进程内只读调用边界。后端注入实现，调用方通过 AgentPorts 校验交接。

沿用 I1/I3 业务含义。同步调用方式、来源标记、任务关联、题库结构及模型元数据
是待双方确认的内部约定，不新增 HTTP 字段。适配器须从授权数据或调用记录取得
响应归属，不能用请求值覆盖实际返回值。这里不做授权、重试、选题或状态写入。
适配器负责执行时限并将供应商特有的预期异常转换为脱敏 PortError。
"""

from dataclasses import dataclass, field
from enum import Enum
from math import isfinite
from typing import Callable, Protocol, TypeVar

from .contracts import GenerationRef, natural, nonblank
from .state_machine import SUPPORTED_JOBS


class Origin(Enum):
    """适配器声明的来源。单凭 SERVICE 标记不能证明真实服务已运行。"""

    SERVICE = "service"
    TEST_DOUBLE = "test_double"


class Failure(Enum):
    INVALID_REQUEST = "invalid_request"
    INVALID_RESPONSE = "invalid_response"
    ORIGIN_MISMATCH = "origin_mismatch"
    SCOPE_MISMATCH = "scope_mismatch"
    CONTEXT_STALE = "context_stale"
    ACCESS_DENIED = "access_denied"
    BANK_UNAVAILABLE = "bank_unavailable"
    MODEL_TIMEOUT = "model_timeout"
    MODEL_UNAVAILABLE = "model_unavailable"
    RETRIEVAL_UNAVAILABLE = "retrieval_unavailable"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"


class PortError(Exception):
    """预期失败只传分类、可重试性和脱敏请求标识。可重试不代表自动重试。"""

    def __init__(self, code: Failure, *, retryable: bool = False, request_id: str | None = None):
        super().__init__(code.value)
        self.code = code
        self.retryable = retryable
        self.request_id = request_id


@dataclass(frozen=True, slots=True)
class ContextRequest:
    """I2 受理后的任务引用，through_seq 是 I1 的消息上界，跳过也沿用真实上界。"""

    ref: GenerationRef
    through_seq: int


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryMessage:
    session_id: str
    job_id: str
    message_id: str
    seq: int
    role: str
    text: str = field(repr=False)
    at: int
    question_id: str | None
    main_index: int | None = None
    parent_question_id: str | None = None
    follow_up: bool | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class InterviewContext:
    origin: Origin
    scope: ContextRequest
    history: tuple[HistoryMessage, ...]
    summary: str = field(repr=False)
    main_index: int
    follow_ups_used: int
    remaining_ms: int
    question_bank_version: str
    rubric_version: str


@dataclass(frozen=True, slots=True)
class ModelCall:
    """调用标识用于区分同一任务的不同尝试。task_id 可关联生成或评估任务。"""

    session_id: str
    job_id: str
    task_id: str
    call_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRequest:
    call: ModelCall
    purpose: str
    template_version: str
    system_text: str = field(repr=False)
    input_text: str = field(repr=False)
    timeout_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RawModelResponse:
    """原始输出仍不可信。禁止当作 I2 决策、核验结论、分数或发布结果。"""

    origin: Origin
    call: ModelCall
    model_id: str
    raw_text: str = field(repr=False)
    elapsed_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class BankRequest:
    job_id: str
    question_bank_version: str


@dataclass(frozen=True, slots=True)
class BankQuestion:
    """题库条目尚未分配面试顺序，不与已出题的 contracts.Question 混用。"""

    bank: BankRequest
    question_id: str
    category: str
    text: str
    published: bool


@dataclass(frozen=True, slots=True)
class QuestionBank:
    origin: Origin
    bank: BankRequest
    items: tuple[BankQuestion, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class KnowledgeRequest:
    session_id: str
    job_id: str
    question_id: str
    query: str = field(repr=False)
    top_k: int
    knowledge_version: str


@dataclass(frozen=True, slots=True)
class Source:
    document_id: str
    title: str
    revision: str
    locator: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Evidence:
    evidence_id: str
    job_id: str
    knowledge_version: str
    excerpt: str = field(repr=False)
    source: Source
    score: float  # 只用于检索排序


@dataclass(frozen=True, slots=True)
class Retrieval:
    """成功可为空。retrieval_id 关联本次检索记录，命中不代表事实已获核验。"""

    origin: Origin
    request: KnowledgeRequest
    retrieval_id: str
    items: tuple[Evidence, ...]

    @property
    def has_hits(self) -> bool:
        return bool(self.items)


class _Provider(Protocol):
    @property
    def origin(self) -> Origin: ...


class ContextPort(_Provider, Protocol):
    """I1 固定版本的授权历史。版本已失效时抛 PortError(CONTEXT_STALE)。"""

    def read_context(self, request: ContextRequest) -> InterviewContext: ...


class LLMPort(_Provider, Protocol):
    """后端只执行一次模型调用，超时或不可用时抛 PortError，禁止用演示内容补位。"""

    def generate(self, request: ModelRequest) -> RawModelResponse: ...


class QuestionPort(_Provider, Protocol):
    """读取指定岗位及版本的已发布题库，缺配或不可用时抛 PortError。"""

    def read_bank(self, request: BankRequest) -> QuestionBank: ...


class KnowledgePort(_Provider, Protocol):
    """I3 只查授权资料。无命中返回空元组，故障抛 PortError(RETRIEVAL_UNAVAILABLE)。"""

    def search(self, request: KnowledgeRequest) -> Retrieval: ...


def _require(valid: bool, code: Failure = Failure.INVALID_RESPONSE) -> None:
    if not valid:
        raise PortError(code)


def _valid_scope(scope: ContextRequest) -> bool:
    if not isinstance(scope, ContextRequest) or not isinstance(scope.ref, GenerationRef):
        return False
    ref = scope.ref
    return (ref.job_id in SUPPORTED_JOBS
            and all(map(nonblank, (ref.session_id, ref.question_id, ref.generation_id)))
            and all(map(natural, (ref.expected_version, ref.turn, scope.through_seq))))


def _check_history(context: InterviewContext) -> None:
    ref = context.scope.ref
    ids = set()
    previous = -1
    _require(isinstance(context.history, tuple))
    for msg in context.history:
        _require(isinstance(msg, HistoryMessage))
        _require((msg.session_id, msg.job_id) == (ref.session_id, ref.job_id), Failure.SCOPE_MISMATCH)
        _require(natural(msg.seq) and previous < msg.seq <= context.scope.through_seq
                 and nonblank(msg.message_id) and msg.message_id not in ids
                 and msg.role in ("interviewer", "candidate", "system")
                 and nonblank(msg.text) and natural(msg.at)
                 and (nonblank(msg.question_id) or (msg.role == "system" and msg.question_id is None))
                 and (msg.parent_question_id is None or nonblank(msg.parent_question_id))
                 and (msg.follow_up is None or type(msg.follow_up) is bool))
        if msg.main_index is not None:
            _require(natural(msg.main_index) and msg.main_index <= context.main_index)
            if msg.question_id == ref.question_id:
                _require(msg.main_index == context.main_index, Failure.SCOPE_MISMATCH)
        if msg.parent_question_id is not None:
            _require(msg.parent_question_id != msg.question_id and msg.follow_up is not False)
        previous = msg.seq
        ids.add(msg.message_id)


def _valid_call(call: ModelCall) -> bool:
    return (isinstance(call, ModelCall) and call.job_id in SUPPORTED_JOBS
            and all(map(nonblank, (call.session_id, call.task_id, call.call_id))))


def _valid_search(request: KnowledgeRequest) -> bool:
    return (isinstance(request, KnowledgeRequest) and request.job_id in SUPPORTED_JOBS
            and natural(request.top_k) and request.top_k > 0
            and all(map(nonblank, (request.session_id, request.question_id,
                                    request.query, request.knowledge_version))))


_Result = TypeVar("_Result", InterviewContext, RawModelResponse, QuestionBank, Retrieval)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentPorts:
    """显式注入四个适配器。单次调用只校验输入、响应归属与结构，无默认实现。"""

    origin: Origin
    context: ContextPort
    llm: LLMPort
    questions: QuestionPort
    knowledge: KnowledgePort

    def _call(self, provider: _Provider, invoke: Callable[[], _Result],
              expected: type[_Result]) -> _Result:
        _require(isinstance(self.origin, Origin) and getattr(provider, "origin", None) is self.origin,
                 Failure.ORIGIN_MISMATCH)
        try:
            result = invoke()
        except TimeoutError:
            code = Failure.MODEL_TIMEOUT if expected is RawModelResponse else Failure.TIMEOUT
            raise PortError(code) from None
        except ConnectionError:
            raise PortError(Failure.UNAVAILABLE) from None
        _require(isinstance(result, expected))
        _require(result.origin is self.origin, Failure.ORIGIN_MISMATCH)
        return result

    def read_context(self, request: ContextRequest) -> InterviewContext:
        _require(_valid_scope(request), Failure.INVALID_REQUEST)
        result = self._call(self.context, lambda: self.context.read_context(request), InterviewContext)
        _require(_valid_scope(result.scope))
        _require(result.scope == request, Failure.SCOPE_MISMATCH)
        _require(all(map(natural, (result.main_index, result.follow_ups_used, result.remaining_ms)))
                 and nonblank(result.question_bank_version) and nonblank(result.rubric_version)
                 and isinstance(result.summary, str))
        _check_history(result)
        return result

    def generate(self, request: ModelRequest) -> RawModelResponse:
        _require(isinstance(request, ModelRequest) and _valid_call(request.call)
                 and all(map(nonblank, (request.purpose, request.template_version,
                                        request.system_text, request.input_text)))
                 and natural(request.timeout_ms) and request.timeout_ms > 0, Failure.INVALID_REQUEST)
        result = self._call(self.llm, lambda: self.llm.generate(request), RawModelResponse)
        _require(_valid_call(result.call) and result.call == request.call, Failure.SCOPE_MISMATCH)
        _require(nonblank(result.model_id) and nonblank(result.raw_text) and natural(result.elapsed_ms)
                 and all(n is None or natural(n) for n in (result.input_tokens, result.output_tokens)))
        return result

    def read_bank(self, request: BankRequest) -> QuestionBank:
        _require(isinstance(request, BankRequest) and request.job_id in SUPPORTED_JOBS
                 and nonblank(request.question_bank_version), Failure.INVALID_REQUEST)
        result = self._call(self.questions, lambda: self.questions.read_bank(request), QuestionBank)
        _require(result.bank == request, Failure.SCOPE_MISMATCH)
        _require(isinstance(result.items, tuple))
        _require(bool(result.items), Failure.BANK_UNAVAILABLE)
        ids = set()
        for item in result.items:
            _require(isinstance(item, BankQuestion))
            _require(item.bank == request, Failure.SCOPE_MISMATCH)
            _require(item.published is True and nonblank(item.text) and nonblank(item.category)
                     and nonblank(item.question_id) and item.question_id not in ids)
            ids.add(item.question_id)
        return result

    def search(self, request: KnowledgeRequest) -> Retrieval:
        _require(_valid_search(request), Failure.INVALID_REQUEST)
        result = self._call(self.knowledge, lambda: self.knowledge.search(request), Retrieval)
        _require(_valid_search(result.request) and result.request == request, Failure.SCOPE_MISMATCH)
        _require(nonblank(result.retrieval_id) and isinstance(result.items, tuple)
                 and len(result.items) <= request.top_k)
        ids = set()
        for item in result.items:
            _require(isinstance(item, Evidence) and isinstance(item.source, Source))
            _require(item.job_id == request.job_id and item.knowledge_version == request.knowledge_version,
                     Failure.SCOPE_MISMATCH)
            source = item.source
            _require(all(map(nonblank, (item.evidence_id, item.excerpt, source.document_id,
                                        source.title, source.locator, source.revision)))
                     and item.evidence_id not in ids
                     and (type(item.score) is int or (type(item.score) is float and isfinite(item.score))))
            ids.add(item.evidence_id)
        return result
