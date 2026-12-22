"""A05 单次在线建议调用。没有重试、写入、降级到演示或发布路径。"""

import json
from dataclasses import dataclass, field
from math import isfinite

from .context_manager import ContextWindow
from .contracts import natural
from .decision import CandidateAdvice, DecisionError, InterviewDecision, SchemaError
from .ports import (
    AgentPorts, ContextRequest, Failure, ModelCall, ModelRequest, Origin, PortError, Retrieval,
)
from .prompt_manager import PromptManager, SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class CallRecord:
    """只保留通过 A02 校验的调用元数据，拒绝模型正文时也可核对调用成本。"""

    call: ModelCall
    scope: ContextRequest
    origin: Origin
    purpose: str
    template_version: str
    schema_version: str
    question_bank_version: str
    rubric_version: str
    model_id: str
    elapsed_ms: int
    input_tokens: int | None
    output_tokens: int | None
    retrieval_id: str | None
    knowledge_version: str | None


@dataclass(frozen=True, slots=True)
class ModelResult:
    record: CallRecord
    candidate: CandidateAdvice = field(repr=False)


class OutputError(Exception):
    """模型正文被拒。stage 区分 JSON 解析、结构和回答证据校验。"""

    def __init__(self, stage: str, reason: str, record: CallRecord):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason
        self.record = record


class _InvalidJSON(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    # json 解码器会对每层对象调用此函数，键此时已完成转义还原。
    result = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidJSON("duplicate_key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise _InvalidJSON("non_finite_number")


def _finite_float(token: str) -> float:
    value = float(token)
    if not isfinite(value):
        raise _InvalidJSON("non_finite_number")
    return value


def _parse(raw: str, max_chars: int, max_depth: int) -> object:
    if len(raw) > max_chars:
        raise _InvalidJSON("response_too_long")
    # 解码前限制容器深度，根对象深度为 1。跳过字符串中的转义、引号和括号。
    depth = 0
    quoted = escaped = False
    for char in raw:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted:
            if char in "[{":
                depth += 1
                if depth > max_depth:
                    raise _InvalidJSON("response_too_deep")
            elif char in "]}":
                depth -= 1
                if depth < 0:
                    raise _InvalidJSON("invalid_json")
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant,
                          parse_float=_finite_float)
        # json.loads 接受孤立的 UTF-16 代理码，禁止其进入后续 UTF-8 证据记录。
        json.dumps(data, ensure_ascii=False).encode("utf-8")
        return data
    except _InvalidJSON:
        raise
    except RecursionError:
        raise _InvalidJSON("response_too_deep") from None
    except ValueError:
        raise _InvalidJSON("invalid_json") from None


@dataclass(frozen=True, slots=True, kw_only=True)
class LLMAdapter:
    """限制由调用方显式提供。max_response_chars 按 Unicode 字符计，不是 Token 数。"""

    ports: AgentPorts
    prompts: PromptManager
    max_response_chars: int
    max_depth: int

    def __post_init__(self) -> None:
        if not all(natural(n) and n > 0 for n in (self.max_response_chars, self.max_depth)):
            raise ValueError("invalid_response_limits")
        if self.ports.origin is not self.prompts.origin:
            raise PortError(Failure.ORIGIN_MISMATCH)

    def generate(self, request: ModelRequest | None, *, window: ContextWindow,
                 retrieval: Retrieval | None = None) -> ModelResult | None:
        """跳题只接受 A04 的 None。服务调用失败沿用 PortError，错误均不自动重试。"""
        if window.context.origin is not self.ports.origin:
            raise PortError(Failure.ORIGIN_MISMATCH)
        if (window.action == "skip" and request is None
                and window.current.answer is None and window.modality is None):
            return None
        if (not isinstance(request, ModelRequest) or not isinstance(request.call, ModelCall)
                or not isinstance(request.input_text, str) or not isinstance(request.system_text, str)):
            raise PortError(Failure.INVALID_REQUEST)
        decision = InterviewDecision(request=request, window=window, prompts=self.prompts,
                                     retrieval=retrieval)
        try:
            # A02 核对提供者、响应来源、完整 ModelCall、耗时及可选用量。
            response = self.ports.generate(request)
        except PortError:
            raise
        except Exception:
            # 未按端口约定分类的提供者异常也不可泄露正文或回退到其他提供者。
            raise PortError(Failure.MODEL_UNAVAILABLE) from None

        record = CallRecord(
            call=response.call, scope=window.context.scope, origin=response.origin,
            purpose=request.purpose, template_version=request.template_version,
            schema_version=SCHEMA_VERSION, question_bank_version=window.context.question_bank_version,
            rubric_version=window.context.rubric_version, model_id=response.model_id,
            elapsed_ms=response.elapsed_ms, input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            retrieval_id=retrieval.retrieval_id if retrieval else None,
            knowledge_version=retrieval.request.knowledge_version if retrieval else None,
        )
        try:
            payload = _parse(response.raw_text, self.max_response_chars, self.max_depth)
        except _InvalidJSON as error:
            raise OutputError("json", str(error), record) from None
        try:
            candidate = decision.candidate(payload)
        except SchemaError as error:
            raise OutputError("schema", str(error), record) from None
        except DecisionError as error:
            raise OutputError("decision", str(error), record) from None
        return ModelResult(record, candidate)
