"""A04 只构建在线建议请求，不调用模型、解析响应或决定下一步动作。"""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .context_manager import CharacterBudget, ContextWindow, Exchange
from .contracts import Decision, Modality, natural, nonblank
from .ports import ModelCall, ModelRequest, Origin, Retrieval, Source

SCHEMA_VERSION = "interview-suggestion-v1"
TEMPLATE_VERSION = "interview-v1"
_JOB_FILES = {"java-backend": "java_backend.md", "web-frontend": "web_frontend.md"}
# 正式题型及 A02/A03 夹具中的短名。外部题型不能直接拼入系统消息。
_CATEGORIES = {label: name for name in ("技术知识题", "项目经历深挖题", "场景题", "行为题")
               for label in (name, name.removesuffix("题"))}


class PromptError(Exception):
    """只传稳定原因码，不记录提示正文或回答。"""


def suggestion_schema(*, allow_follow_up: bool) -> dict:
    """供 A05 复用的内部草稿形状。原文、引用与动作合法性仍须独立验证。"""
    actions = [Decision.NEXT_QUESTION.value]
    if allow_follow_up:
        actions.append(Decision.FOLLOW_UP.value)
    # 窗口没有主问题计划的结束证明，是否 ready_to_end 由编排器判断。
    text = {"type": "string", "minLength": 1}
    strings = {"type": "array", "items": text, "uniqueItems": True}
    fields = {
        "messageId": text, "suggestedAction": {"enum": actions},
        "coverage": strings, "gaps": strings, "knowledgeRefs": strings,
        "triggerKeywords": strings, "followUpPurpose": {"type": "string"},
        "proposedText": {"type": "string"},
    }
    return {
        "type": "object", "additionalProperties": False,
        "required": list(fields), "properties": fields,
        "if": {"properties": {"suggestedAction": {"const": Decision.FOLLOW_UP.value}}},
        "then": {"properties": {"triggerKeywords": {"minItems": 1},
                                "followUpPurpose": text, "proposedText": text}},
        "else": {"properties": {"triggerKeywords": {"maxItems": 0},
                                "followUpPurpose": {"const": ""}, "proposedText": {"const": ""}}},
    }


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _read(path: Path) -> str:
    try:
        content = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise PromptError("template_unavailable") from None
    if not content:
        raise PromptError("empty_template")
    return content


def _strategy(path: Path, category: str) -> str:
    intro, *sections = _read(path).split("\n## ")
    strategies = {}
    for section in sections:
        name, _, body = section.partition("\n")
        if name in strategies or not body.strip():
            raise PromptError("invalid_strategy_template")
        strategies[name] = body.strip()
    if not intro.strip() or set(strategies) != set(_CATEGORIES.values()):
        raise PromptError("invalid_strategy_template")
    return f"{intro.strip()}\n\n## {category}\n{strategies[category]}"


def _references(pair: Exchange) -> dict:
    return {"questionId": pair.question.question_id, "questionMessageId": pair.question.message_id,
            "answerMessageId": pair.answer.message_id if pair.answer else None}


def _check_parent(window: ContextWindow) -> None:
    """保留 A03 对稀疏关系字段的兼容，同时确保模型一定能回查主答。"""
    parent = window.parent
    current = window.current.question
    if parent is None:
        if current.follow_up or current.parent_question_id is not None:
            raise PromptError("invalid_parent_window")
        return
    q, a = parent.question, parent.answer
    if (a is None or q.role != "interviewer" or a.role != "candidate"
            or q.question_id != a.question_id or q.question_id == current.question_id
            or current.follow_up is False or current.parent_question_id not in (None, q.question_id)
            or not q.seq < a.seq < current.seq
            or q not in window.context.history or a not in window.context.history):
        raise PromptError("invalid_parent_window")


def _knowledge(window: ContextWindow, retrieval: Retrieval | None) -> dict | None:
    """仅接受已过 A02 检查的本题检索结果。None 表示未检索，空列表表示未命中。"""
    if retrieval is None:
        return None
    scope = window.context.scope.ref
    request = retrieval.request
    if (retrieval.origin is not window.context.origin
            or (request.session_id, request.job_id, request.question_id)
            != (scope.session_id, scope.job_id, scope.question_id)):
        raise PromptError("retrieval_scope_mismatch")
    if not nonblank(retrieval.retrieval_id) or not nonblank(request.knowledge_version):
        raise PromptError("invalid_evidence")
    items = []
    seen = set()
    for hit in retrieval.items:
        source = hit.source
        if (not isinstance(source, Source) or hit.job_id != scope.job_id
                or hit.knowledge_version != request.knowledge_version
                or hit.evidence_id in seen or not all(map(nonblank, (
                    hit.evidence_id, hit.excerpt, source.document_id, source.title,
                    source.revision, source.locator)))):
            raise PromptError("invalid_evidence")
        seen.add(hit.evidence_id)
        items.append({"evidenceId": hit.evidence_id, "excerpt": hit.excerpt,
                      "source": {"documentId": source.document_id, "revision": source.revision,
                                 "title": source.title, "locator": source.locator}})
    return {"retrievalId": retrieval.retrieval_id, "knowledgeVersion": request.knowledge_version,
            "items": items}


@dataclass(frozen=True, slots=True, kw_only=True)
class PromptManager:
    """由服务端配置可信模板目录与来源。不得使用访客提供的路径。"""

    origin: Origin
    template_dir: Path = Path(__file__).with_name("prompts")

    def build(self, window: ContextWindow, *, call_id: str, timeout_ms: int,
              budget: CharacterBudget, retrieval: Retrieval | None = None) -> ModelRequest | None:
        """输入为 A03 只读窗口。跳题返回 None，交编排器按计划换题，不请求模型。"""
        ctx = window.context
        scope = ctx.scope
        ref = scope.ref
        current = window.current
        answer = current.answer
        if not isinstance(self.origin, Origin) or ctx.origin is not self.origin:
            raise PromptError("origin_mismatch")
        if window.action == "skip":
            if answer is not None or window.modality is not None:
                raise PromptError("invalid_skip")
            return None
        if (window.action != "answer" or answer is None or not isinstance(window.modality, Modality)
                or not natural(window.max_follow_ups) or current.question.question_id != ref.question_id
                or current.question.role != "interviewer" or answer.seq <= current.question.seq
                or answer.question_id != ref.question_id or answer.role != "candidate"
                or answer not in ctx.history or current.question not in ctx.history):
            raise PromptError("invalid_answer_window")
        _check_parent(window)
        if not nonblank(call_id) or not natural(timeout_ms) or not timeout_ms:
            raise PromptError("invalid_call")
        job_file = _JOB_FILES.get(ref.job_id)
        category = _CATEGORIES.get(window.category)
        if not job_file or not category:
            raise PromptError("unsupported_strategy")

        messages = []
        for msg in ctx.history:
            if (msg.session_id != ref.session_id or msg.job_id != ref.job_id
                    or msg.role not in ("interviewer", "candidate") or msg.seq > scope.through_seq):
                raise PromptError("history_scope_mismatch")
            messages.append({"messageId": msg.message_id, "seq": msg.seq, "role": msg.role,
                             "questionId": msg.question_id, "parentQuestionId": msg.parent_question_id,
                             "mainIndex": msg.main_index, "followUp": msg.follow_up, "text": msg.text})

        schema = suggestion_schema(allow_follow_up=window.allows_follow_up)
        system = "\n\n".join((
            _read(self.template_dir / "system.md"),
            _read(self.template_dir / "interview.md"),
            _strategy(self.template_dir / job_file, category),
            f"## 输出约束 {SCHEMA_VERSION}\n{_json(schema)}",
        ))
        # 仅对实际使用的受控指令与约束取摘要，不混入候选人或检索数据。
        version = f"{TEMPLATE_VERSION}:{sha256(system.encode('utf-8')).hexdigest()}"
        task = {
            "jobId": ref.job_id, "version": ref.expected_version, "turn": ref.turn,
            "throughSeq": scope.through_seq, "mainIndex": ctx.main_index, "category": category,
            "questionBankVersion": ctx.question_bank_version, "rubricVersion": ctx.rubric_version,
            "current": _references(current), "parent": _references(window.parent) if window.parent else None,
            "action": window.action, "modality": window.modality.value,
            "remainingMs": ctx.remaining_ms, "maxFollowUps": window.max_follow_ups,
            "followUpsUsed": ctx.follow_ups_used, "schemaVersion": SCHEMA_VERSION,
            "allowedActions": schema["properties"]["suggestedAction"]["enum"],
        }
        # 唯一正文来源是原始消息序列，索引只引用 ID。在线任务不携带参考答案。
        payload = _json({"task": task, "untrustedData": {
            "messages": messages, "referenceAnswer": None, "knowledge": _knowledge(window, retrieval),
        }})
        # 计实际发送的两段 Unicode 文本，调用方另预留协议开销与输出空间。
        if len(system) + len(payload) + budget.reserved > budget.limit:
            raise PromptError("prompt_limit_exceeded")
        return ModelRequest(call=ModelCall(ref.session_id, ref.job_id, ref.generation_id, call_id),
                            purpose="decision", template_version=version, system_text=system,
                            input_text=payload, timeout_ms=timeout_ms)
