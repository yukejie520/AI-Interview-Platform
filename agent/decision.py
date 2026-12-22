"""在线模型建议的任务绑定和约束检查。此处不选择主问题，不签发编排器动作。"""

from dataclasses import dataclass, field
from unicodedata import category

from .context_manager import CharacterBudget, ContextWindow
from .contracts import Decision, ModelSuggestion
from .ports import ModelRequest, Retrieval
from .prompt_manager import PromptError, PromptManager, SCHEMA_VERSION, suggestion_schema


class DecisionError(Exception):
    """拒绝原因使用固定值，不回显模型字段、候选人原文或引用。"""


class SchemaError(DecisionError):
    """JSON 已解码，但不满足本次 A04 建议结构。"""


@dataclass(frozen=True, slots=True)
class CandidateAdvice:
    """待独立核验。保留 A01 建议及 A04 其余四项，不代表事实或发布许可。"""

    suggestion: ModelSuggestion = field(repr=False)
    coverage: tuple[str, ...] = field(repr=False)
    gaps: tuple[str, ...] = field(repr=False)
    follow_up_purpose: str = field(repr=False)
    knowledge_refs: tuple[str, ...] = field(repr=False)


def _visible(value: str) -> bool:
    # 不改写词段。拒绝仅由空白、控制符或不可见格式符组成的文本。
    return any(not c.isspace() and category(c) not in ("Cc", "Cf") for c in value)


def _check_fields(data: object, allow_follow_up: bool) -> dict:
    """仅解释 A04 v1 的封闭字段、枚举、字符串数组和条件约束。"""
    if SCHEMA_VERSION != "interview-suggestion-v1":
        raise SchemaError("unsupported_schema")
    schema = suggestion_schema(allow_follow_up=allow_follow_up)
    if not isinstance(data, dict):
        raise SchemaError("object_required")
    if data.keys() - schema["properties"].keys():
        raise SchemaError("unexpected_field")
    if set(schema["required"]) - data.keys():
        raise SchemaError("missing_field")

    follow = schema["if"]["properties"]["suggestedAction"]["const"]
    branch = "then" if data["suggestedAction"] == follow else "else"
    for key, definition in schema["properties"].items():
        value = data[key]
        rule = definition | schema[branch]["properties"].get(key, {})
        if "enum" in rule:
            if value not in rule["enum"]:
                raise SchemaError("action_not_allowed")
        elif rule["type"] == "string":
            if not isinstance(value, str):
                raise SchemaError("invalid_string")
            if "const" in rule:
                if value != rule["const"]:
                    raise SchemaError("unexpected_follow_up_content")
            elif len(value) < rule["minLength"] or not _visible(value):
                raise SchemaError("blank_text")
        elif rule["type"] == "array":
            if not isinstance(value, list) or not all(
                isinstance(item, str) and len(item) >= rule["items"]["minLength"] and _visible(item)
                for item in value
            ):
                raise SchemaError("invalid_string_array")
            if rule["uniqueItems"] and len(set(value)) != len(value):
                raise SchemaError("duplicate_item")
            if not rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", len(value)):
                raise SchemaError("invalid_keyword_count")
        else:
            raise SchemaError("unsupported_schema")
    return data


@dataclass(frozen=True, slots=True, kw_only=True)
class InterviewDecision:
    """把一次 A04 请求和服务端提供的窗口、授权检索子集绑定，再检查建议。"""

    request: ModelRequest = field(repr=False)
    window: ContextWindow = field(repr=False)
    prompts: PromptManager = field(repr=False)
    retrieval: Retrieval | None = field(default=None, repr=False)
    _sent_ids: frozenset[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.window.action != "answer" or self.window.current.answer is None:
            raise DecisionError("answer_required")
        req = self.request
        # 复用 A04 逐字复核模板、消息、版本和实际发送的证据，避免仅凭相同 ID 换包。
        # 原始输入预算由 A04 执行，此处只允许复建完全相同的请求。
        try:
            expected = self.prompts.build(
                self.window, call_id=req.call.call_id, timeout_ms=req.timeout_ms,
                budget=CharacterBudget(len(req.system_text) + len(req.input_text)),
                retrieval=self.retrieval,
            )
        except PromptError:
            raise DecisionError("request_mismatch") from None
        if req != expected:
            raise DecisionError("request_mismatch")
        # 调用前固定引用范围。响应返回后不得再从外部重新取候选集合。
        hits = self.retrieval.items if self.retrieval else ()
        object.__setattr__(self, "_sent_ids", frozenset(hit.evidence_id for hit in hits))

    def candidate(self, payload: object) -> CandidateAdvice:
        window = self.window
        answer = window.current.answer
        if answer is None:
            raise DecisionError("answer_required")
        data = _check_fields(payload, window.allows_follow_up)
        if data["messageId"] != answer.message_id:
            raise DecisionError("answer_id_mismatch")
        keywords = tuple(data["triggerKeywords"])
        # 只判断原文能否定位。否定范围、真假和追问目的留给独立核验。
        if any(word not in answer.text for word in keywords):
            raise DecisionError("unsupported_trigger")
        refs = tuple(data["knowledgeRefs"])
        if not self._sent_ids.issuperset(refs):
            raise DecisionError("unknown_knowledge_ref")
        suggestion = ModelSuggestion(answer.message_id, Decision(data["suggestedAction"]),
                                     data["proposedText"], keywords)
        return CandidateAdvice(suggestion, tuple(data["coverage"]), tuple(data["gaps"]),
                               data["followUpPurpose"], refs)
