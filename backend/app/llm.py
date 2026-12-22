"""OpenAI-compatible chat-completions client used by the in-process agents.

The client only ever returns parsed JSON objects; structured validation of the
payload belongs to the callers (agents/guard). When ``llm_provider == "local"``
the agents never call this module: they use the deterministic local rules.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
import logging
import math
import time
from collections.abc import Callable
from typing import Any

import httpx

from .config import Settings

_turn_log = logging.getLogger("zhimian.practice_turn")


class LLMError(Exception):
    """Normalised model error ready to be persisted on Generation / Report."""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.api_base = (settings.llm_api_base or "").rstrip("/")
        self.api_key = settings.llm_api_key
        self.model = settings.llm_model
        self.provider = settings.llm_provider

    @property
    def configured(self) -> bool:
        return self.provider != "local" and bool(self.api_key)

    async def chat_json(
        self,
        *,
        system: str,
        user: str,
        temperature: float | None = None,
        timeout: float | None = None,
        max_tokens: int | None = None,
        practice_turn: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """Call ``/chat/completions`` and parse the assistant content as one JSON object."""
        if not self.configured:
            raise LLMError("MODEL_NOT_CONFIGURED", "大模型服务未配置", retryable=False)

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.settings.llm_temperature if temperature is None else temperature,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        # Only the official DeepSeek practice turn needs a compact action decision.
        # Teaching controls its own budget; no provider-specific option leaks to compatible servers.
        if (practice_turn is not None and self.provider == "deepseek"
                and self.api_base in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
                and self.model in {"deepseek-flash", "deepseek-v4-pro"}):
            payload["thinking"] = {"type": "disabled"}
        if max_tokens is not None:
            if type(max_tokens) is not int or not 1 <= max_tokens <= 3000:
                raise LLMError("MODEL_BUDGET_INVALID", "输出预算非法", retryable=False)
            payload["max_tokens"] = max_tokens
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.api_base}/chat/completions"
        attempts = max(0, self.settings.llm_max_retries) + 1
        last_error: LLMError | None = None

        for attempt in range(attempts):
            started = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout or self.settings.llm_timeout_seconds) as client:
                    resp = await client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException:
                last_error = LLMError("MODEL_TIMEOUT", "模型响应超时", retryable=True)
                continue
            except httpx.HTTPError as exc:
                last_error = LLMError("MODEL_ERROR", f"模型服务连接失败: {type(exc).__name__}", retryable=True)
                continue
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = LLMError("MODEL_ERROR", f"模型服务暂时不可用（HTTP {resp.status_code}）", retryable=True)
                if attempt + 1 < attempts:
                    continue
                break
            if resp.status_code >= 400:
                # 4xx (bad key / bad request) is not retryable automatically.
                raise LLMError(
                    "MODEL_REJECTED",
                    _safe_rejection(resp),
                    retryable=False,
                )
            if practice_turn is not None:
                return _practice_response(resp, practice_turn)
            try:
                body = resp.json()
                content = body["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise LLMError("MODEL_INVALID_RESPONSE", "模型返回结构无法解析", retryable=False) from exc
            _ = elapsed_ms
            return _extract_json_object(content)

        assert last_error is not None
        raise last_error


    async def chat_teaching_part(self, *, system: str, user: str, purpose: str,
                                 max_tokens: int, timeout: float):
        """One opt-in teaching part; no SDK retries, raw body/answer in diagnostics or logs."""
        meta = {"requestId": "req_" + uuid.uuid4().hex, "providerRequestId": None,
                "status": "failed", "category": None, "httpStatus": None, "finishReason": None,
                "promptTokens": None, "completionTokens": None, "totalTokens": None, "outputChars": None}
        def fail(code):
            meta["category"] = code
            return None, meta
        if (not self.configured or self.provider != "deepseek" or self.api_base not in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
                or self.model not in {"deepseek-flash","deepseek-v4-pro"}):
            return fail("NOT_CONFIGURED")
        if (purpose not in {"question","dimensions"} or type(max_tokens) is not int
                or not 1 <= max_tokens <= 1600 or not 0 < timeout <= 120):
            return fail("BUDGET_INVALID")
        if len(system.encode("utf-8")) + len(user.encode("utf-8")) > 60000:
            return fail("INPUT_TOO_LARGE")
        payload = {"model": self.model, "messages": [{"role":"system","content":system},{"role":"user","content":user}],
                   "thinking":{"type":"disabled"}, "response_format":{"type":"json_object"},
                   "stream":False, "max_tokens":max_tokens}
        try:
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp=await client.post(self.api_base+"/chat/completions",json=payload,
                        headers={"Authorization":"Bearer "+self.api_key,"X-Client-Request-Id":meta["requestId"]})
        except (TimeoutError, httpx.TimeoutException):
            return fail("TIMEOUT")
        except httpx.HTTPError:
            return fail("TRANSPORT_ERROR")
        meta["httpStatus"]=resp.status_code
        # Restrict IDs to opaque UUID/hex forms, never arbitrary upstream text.
        for header in ("x-request-id","x-ds-trace-id"):
            opaque = resp.headers.get(header, "")
            if re.fullmatch(r"(?:req[-_])?[A-Fa-f0-9]{12,64}|[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}",opaque):
                meta["providerRequestId"]=opaque
                break
        if not 200 <= resp.status_code < 300:
            return fail({401:"AUTH_FAILED",402:"PAYMENT_REQUIRED",403:"ACCESS_DENIED",429:"RATE_LIMITED",
                         400:"REQUEST_REJECTED",422:"REQUEST_REJECTED"}.get(resp.status_code,"PROVIDER_HTTP_ERROR"))
        if len(resp.content)>1_000_000: return fail("INVALID_ENVELOPE")
        try:
            body=resp.json()
            if not isinstance(body,dict):raise ValueError
            usage=body.get("usage")
            if isinstance(usage,dict):
                for key,wire in (("promptTokens","prompt_tokens"),("completionTokens","completion_tokens"),("totalTokens","total_tokens")):
                    n=usage.get(wire)
                    if type(n) is int and 0 <= n < 2**31:meta[key]=n
            choice=body["choices"]
            if not isinstance(choice,list) or len(choice)!=1 or not isinstance(choice[0],dict):raise ValueError
            choice=choice[0];finish=choice.get("finish_reason");msg=choice["message"]
            if not isinstance(msg,dict):raise ValueError
            meta["finishReason"] = finish if finish in ("stop","length","content_filter","tool_calls","insufficient_system_resource") else "unknown"
            text=msg.get("content")
        except (KeyError,TypeError,ValueError,RecursionError):
            return fail("INVALID_ENVELOPE")
        if isinstance(text,str): meta["outputChars"]=len(text)
        if finish=="content_filter" or msg.get("refusal"):return fail("REFUSED")
        if finish=="length":return fail("OUTPUT_TRUNCATED")
        if finish not in (None,"stop") or msg.get("tool_calls"):return fail("INVALID_ENVELOPE")
        if text is None or isinstance(text,str) and not text.strip():return fail("OUTPUT_EMPTY")
        if not isinstance(text,str):return fail("INVALID_SHAPE")
        try:
            def strict_object(pairs):
                obj=dict(pairs)
                if len(obj)!=len(pairs):raise ValueError
                return obj
            parsed=json.loads(text,object_pairs_hook=strict_object)
            _reject_non_finite(parsed)
        except (ValueError,LLMError,RecursionError):return fail("MALFORMED_JSON")
        if not isinstance(parsed,dict):return fail("INVALID_SHAPE")
        meta.update(status="ok",category="OK")
        return parsed,meta


def _practice_response(resp: httpx.Response, matches_shape: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """Decode a bank-practice turn without inferring truncation from a parse failure.

    Only stable local error codes/messages leave this boundary. Never persist the raw
    body, model text, reasoning, or arbitrary provider strings. One failure log may
    retain an allowlisted finish reason and numeric output lengths, never text.
    """
    finish_label = "unknown"
    counts = {}
    def reject(code, message):
        # code/message are constants at the call sites below. Do not add repr(body),
        # HTTP text, exception info, prompt data or identifiers to this diagnostic.
        lengths = "".join(f" {name}={count}" for name, count in counts.items())
        _turn_log.warning("practice_turn_output code=%s finish_reason=%s%s", code, finish_label, lengths)
        raise LLMError(code, message, retryable=False) from None

    try:
        body = resp.json()
        choices = body["choices"]
        usage = body.get("usage")
        tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        if type(tokens) is int and 0 <= tokens <= 2**31 - 1:
            counts["completion_tokens"] = tokens
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError
        choice = choices[0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        reject("MODEL_INVALID_RESPONSE", "模型服务返回结构无法解析。")
    finish = choice.get("finish_reason")
    if finish in ("stop", "length", "content_filter", "tool_calls", "function_call"):
        finish_label = finish
    text = message.get("content")
    if isinstance(text, str):
        counts["output_chars"] = len(text)
    if finish == "content_filter" or message.get("refusal"):
        reject("MODEL_OUTPUT_REFUSED", "模型服务未提供这轮回复。")
    if finish == "length":
        reject("MODEL_OUTPUT_TRUNCATED", "模型回复达到输出长度上限。")
    if finish not in (None, "stop") or message.get("tool_calls") or message.get("function_call"):
        reject("MODEL_INVALID_RESPONSE", "模型服务未返回预期的文本回复。")
    if text is None or isinstance(text, str) and not text.strip():
        reject("MODEL_OUTPUT_EMPTY", "模型未返回 JSON 内容。")
    if not isinstance(text, str):
        reject("MODEL_OUTPUT_SHAPE", "模型回复不是单个 JSON 对象。")

    def unique_object(pairs):
        result = {}
        for key, val in pairs:
            if key in result:
                raise ValueError
            result[key] = val
        return result

    try:
        # No brace scraping, Markdown removal, spelling repair, duplicate members or NaN.
        value = json.loads(text, object_pairs_hook=unique_object)
        _reject_non_finite(value)
    except (ValueError, LLMError, RecursionError):
        reject("MODEL_OUTPUT_MALFORMED", "模型回复不是有效的严格 JSON。")
    if not isinstance(value, dict) or not matches_shape(value):
        reject("MODEL_OUTPUT_SHAPE", "模型未返回本轮允许的决策结构。")
    return value


def _safe_rejection(resp: httpx.Response) -> str:
    """Only emit stable local labels; provider bodies may echo interview data or credentials."""
    label = {401: "鉴权未通过", 402: "供应商余额不足", 403: "访问未获授权"}.get(resp.status_code)
    if label is None and resp.status_code in (400, 422) and len(resp.content) <= 8192:
        try:
            err = resp.json().get("error", {})
            code, param = err.get("code"), err.get("param")
            if param == "response_format":
                label = "响应格式配置未获接受"
            elif param == "model" or code == "model_not_found":
                label = "模型配置未获接受"
            elif param == "max_tokens":
                label = "输出长度配置未获接受"
            elif code == "invalid_request_error":
                label = "请求参数未获接受"
        except (AttributeError, ValueError, TypeError):
            pass
    return f"模型服务拒绝请求（HTTP {resp.status_code}）" + (f"：{label}" if label else "")


def _extract_json_object(content: Any) -> dict[str, Any]:
    """Strictly accept a single JSON object (optionally wrapped in a code fence)."""
    if not isinstance(content, str) or not content.strip():
        raise LLMError("MODEL_INVALID_JSON", "模型未返回 JSON 内容", retryable=False)
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        # drop leading fence line and trailing fence
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError("MODEL_INVALID_JSON", "模型输出的 JSON 格式非法", retryable=False) from exc
    if not isinstance(data, dict):
        raise LLMError("MODEL_INVALID_JSON", "模型必须返回单个 JSON 对象", retryable=False)
    _reject_non_finite(data)
    return data


def _reject_non_finite(value: Any) -> None:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise LLMError("MODEL_INVALID_JSON", "模型输出包含非有限数值", retryable=False)
    if isinstance(value, dict):
        for v in value.values():
            _reject_non_finite(v)
    elif isinstance(value, list):
        for v in value:
            _reject_non_finite(v)
