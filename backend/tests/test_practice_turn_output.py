"""Exercise ordinary practice through the real client against an in-memory HTTP transport."""
import json
from unittest.mock import patch

import httpx
import pytest

from app.agent.interviewer import _pilot_llm
from app.config import Settings
from app.errors import AppError
from app.llm import LLMClient, LLMError

ANSWER = "这是合成测例，不代表真实候选人的任何经历。"
SECRET = "DO_NOT_LOG_SYNTHETIC_SENTINEL"
OPT = {"bankPractice": True, "currentQuestion": {"text": "请说明你的理由。"}, "canFollow": True, "canNext": True}
GOOD = '{"decision":"next_question","anchor":null,"probe":null}'


def completion(content, finish="stop", **extra):
    return {"choices": [{"finish_reason": finish, "message": {"content": content, **extra}}]}


OFFICIAL = "https://api.deepseek.com/v1"


def model(provider="deepseek", api_base=OFFICIAL, name="deepseek-flash"):
    return LLMClient(Settings(_env_file=None, llm_provider=provider, llm_api_base=api_base,
                              llm_model=name, llm_api_key=SECRET, llm_max_retries=0))


async def exercise(reply, status=200, *, answer=ANSWER, regular=True, provider="deepseek",
                   api_base=OFFICIAL, name="deepseek-flash", expect_thinking=True):
    llm = model(provider, api_base, name)
    requests = []
    def synthetic(request):
        requests.append(True)
        assert request.method == "POST" and str(request.url) == api_base.rstrip("/") + "/chat/completions"
        wire = json.loads(request.content)
        assert wire["response_format"] == {"type": "json_object"} and wire["stream"] is False
        assert wire["model"] == name and wire["temperature"] == 0
        assert wire["max_tokens"] == (1200 if regular else 240) and "practice_turn" not in wire
        if expect_thinking:
            assert wire["thinking"] == {"type": "disabled"}
        else:
            assert "thinking" not in wire
        assert ("不加 Markdown" in wire["messages"][0]["content"]) is regular
        assert json.loads(wire["messages"][1]["content"])["answer"] == answer
        return httpx.Response(status, json=reply)
    constructor = httpx.AsyncClient
    def offline(**kwargs):
        assert kwargs["timeout"] == (25 if regular else 12)
        return constructor(transport=httpx.MockTransport(synthetic), **kwargs)
    with patch("app.llm.httpx.AsyncClient", new=offline):
        try:
            return await _pilot_llm(llm, {**OPT, "bankPractice":regular}, answer, "answer")
        finally:
            assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,expected", [
    (completion(GOOD), ("next_question", None)),
    (completion(json.dumps({"decision": "follow_up", "anchor": ANSWER, "probe": "verify"}, ensure_ascii=False)),
     ("follow_up", ANSWER)),
])
async def test_typed_adapter_accepts_exact_server_decisions(reply, expected):
    action, grounding = await exercise(reply)
    assert (action, grounding[0] if grounding else None) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,code", [
    (completion(""), "MODEL_OUTPUT_EMPTY"),
    (completion("  \n"), "MODEL_OUTPUT_EMPTY"),
    (completion(None), "MODEL_OUTPUT_EMPTY"),
    (completion("partial: " + SECRET, finish="length"), "MODEL_OUTPUT_TRUNCATED"),
    (completion(GOOD, finish="length"), "MODEL_OUTPUT_TRUNCATED"),
    (completion('{"anchor": "' + SECRET), "MODEL_OUTPUT_MALFORMED"),
    (completion(GOOD + " trailing " + SECRET), "MODEL_OUTPUT_MALFORMED"),
    (completion("```json\n" + GOOD + "\n```"), "MODEL_OUTPUT_MALFORMED"),
    (completion('{"decision":"next_question","decision":"ready_to_end","anchor":null,"probe":null}'), "MODEL_OUTPUT_MALFORMED"),
    (completion('{"decision":"next_question","anchor":null,"probe":1e10000}'), "MODEL_OUTPUT_MALFORMED"),
    (completion('["' + SECRET + '"]'), "MODEL_OUTPUT_SHAPE"),
    (completion('{"decision":"follow_up","anchor":null,"probe":' + json.dumps(SECRET) + '}'), "MODEL_OUTPUT_SHAPE"),
    (completion('{"decision":"next_question","anchor":"unwanted","probe":null}'), "MODEL_OUTPUT_SHAPE"),
    (completion('{"decision":"skip_question","anchor":null,"probe":null}'), "MODEL_OUTPUT_SHAPE"),
    (completion('{"decision":"next_question","anchor":null,"probe":null,"leak":123}'), "MODEL_OUTPUT_SHAPE"),
    (completion(None, finish="content_filter"), "MODEL_OUTPUT_REFUSED"),
    (completion(None, refusal=SECRET), "MODEL_OUTPUT_REFUSED"),
    (completion(None, finish="tool_calls"), "MODEL_INVALID_RESPONSE"),
    ({"providerError": SECRET}, "MODEL_INVALID_RESPONSE"),
])
async def test_typed_adapter_rejects_without_sensitive_diagnostics(reply, code, caplog):
    with pytest.raises((LLMError, AppError)) as exc:
        await exercise(reply)
    assert exc.value.code == code and exc.value.retryable is False
    assert all(x not in str(exc.value) + caplog.text for x in (SECRET, ANSWER))


@pytest.mark.asyncio
async def test_credentials_and_provider_rejection_not_misclassified(caplog):
    with pytest.raises(LLMError) as exc:
        await exercise({"error": {"message": SECRET}}, status=401)
    assert exc.value.code == "MODEL_REJECTED" and not exc.value.retryable
    assert SECRET not in str(exc.value) + caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,line", [
    ({**completion(SECRET, finish="length"), "usage": {"completion_tokens": 1200, "ignored": SECRET}},
     f"practice_turn_output code=MODEL_OUTPUT_TRUNCATED finish_reason=length completion_tokens=1200 output_chars={len(SECRET)}"),
    ({**completion(SECRET, finish=SECRET), "usage": {"completion_tokens": SECRET}},
     f"practice_turn_output code=MODEL_INVALID_RESPONSE finish_reason=unknown output_chars={len(SECRET)}"),
    ({**completion(None), "usage": {"completion_tokens": False}},
     "practice_turn_output code=MODEL_OUTPUT_EMPTY finish_reason=stop"),
    (completion('{"decision":"invalid"}'),
     'practice_turn_output code=MODEL_OUTPUT_SHAPE finish_reason=stop output_chars=22'),
])
async def test_failed_turn_only_logs_allowlisted_metadata(reply, line, caplog):
    with pytest.raises(LLMError):
        await exercise(reply)
    warnings = [r for r in caplog.records if r.name == "zhimian.practice_turn"]
    assert [r.getMessage() for r in warnings] == [line]
    assert warnings[0].exc_info is None
    assert SECRET not in caplog.text and ANSWER not in caplog.text and "Bearer" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("regular,provider,base,name,enabled", [
    (True, "deepseek", OFFICIAL, "deepseek-flash", True),
    (True, "deepseek", "https://api.deepseek.com/", "deepseek-v4-pro", True),
    (True, "deepseek", "https://different.invalid/v1", "deepseek-flash", False),
    (True, "compatible", OFFICIAL, "deepseek-flash", False),
    (True, "deepseek", OFFICIAL, "deepseek-chat", False),
    (False, "deepseek", OFFICIAL, "deepseek-flash", False),
])
async def test_wire_options_only_for_allowlisted_ordinary_turn(regular, provider, base, name, enabled):
    assert await exercise(completion(GOOD), regular=regular, provider=provider, api_base=base,
                          name=name, expect_thinking=enabled) == ("next_question", None)


# JSON escapes make a long but valid wire response; they do not increase the decoded quote's length.
BOUND = "我没有" + "测" * 176 + "。"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,quote,accepted", [
    ("先说明前提。" + BOUND + "再说明限制。", BOUND, True),
    (BOUND + "。", BOUND + "。", False),                # 181 characters
    (BOUND, BOUND[3:], False),                          # negative subject removed
    (BOUND, BOUND[:-8], False),                         # incomplete sentence
    (BOUND, "我做过" + BOUND[3:], False),               # fabricated or altered
    (BOUND + BOUND, BOUND, False),                      # ambiguous offset
])
async def test_long_json_does_not_relax_verbatim_grounding(answer, quote, accepted):
    wire = json.dumps({"decision": "follow_up", "probe": "verify", "anchor": quote}, ensure_ascii=True)
    assert len(BOUND) == 180 and len(wire) > 1000
    decision, detail = await exercise(completion(wire), answer=answer)
    if accepted:
        assert decision == "follow_up" and detail[:2] == (quote, answer.index(quote))
    else:
        assert (decision, detail) == ("next_question", None)


@pytest.mark.asyncio
async def test_truncation_in_ordinary_session_only_retries_once_then_can_advance_without_model(env, monkeypatch):
    from test_practice_teaching import start, submit

    calls = []
    def limited(request):
        wire = json.loads(request.content)
        assert str(request.url) == OFFICIAL + "/chat/completions"
        assert wire["thinking"] == {"type": "disabled"} and wire["max_tokens"] == 1200
        assert json.loads(wire["messages"][1]["content"])["answer"] == ANSWER
        calls.append(request.url.path)
        return httpx.Response(200, json=completion(GOOD, finish="length"))

    constructor = httpx.AsyncClient
    async with env.client() as c:
        sid = await start(env, c, "web-frontend")
        receipt = await submit(env, c, sid, ANSWER)
        base = f"/api/v1/interviews/{sid}/generations/"
        worker = env.app.state.worker
        monkeypatch.setenv("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED", "1")
        monkeypatch.setattr(worker.decision_service, "llm", model())
        monkeypatch.setattr("app.llm.httpx.AsyncClient",
                            lambda **kw: constructor(transport=httpx.MockTransport(limited), **kw))
        async def state(gid):
            result = (await c.get(base + gid)).json()
            assert result["error"]["code"] == "MODEL_OUTPUT_TRUNCATED"
            return result["emptyReplyRecovery"]
        async def action(gid, op, key):
            snap = await env.snapshot(c, sid)
            return await env.post(c, base + gid + "/" + op, key=key, json={"expectedVersion":snap["version"]})
        first = receipt["generationId"]
        assert await env.drain_worker() == 1 and len(calls) == 1
        assert await state(first) == {"canRetry":True,"canContinue":True} and len(calls) == 1
        retry = await action(first, "retry", "explicit-retry")
        assert retry.status_code == 202
        second = retry.json()["generationId"]
        assert await env.drain_worker() == 1 and len(calls) == 2
        assert await state(second) == {"canRetry":False,"canContinue":True}
        assert (await action(second, "retry", "forbidden-second-retry")).status_code == 409
        before = await env.snapshot(c, sid)
        assert (await action(second, "continue-plan", "free-continue")).status_code == 202
        assert await env.drain_worker() == 1 and len(calls) == 2
        after = await env.snapshot(c, sid)
        assert after["status"] == "awaiting_answer" and after["current"] == before["current"] + 1
        assert after["answered"] == 1 and after["skipped"] == 0
