"""Offline transport contract: no supplier calls, retries or disclosure of user/model text."""
import json
from unittest.mock import patch
import httpx,pytest
from app.config import Settings
from app.llm import LLMClient

MARK="SYNTHETIC_PRIVACY_CANARY"
@pytest.mark.asyncio
@pytest.mark.parametrize(("case","category"), [
    ("ok","OK"),("empty","OUTPUT_EMPTY"),("nonjson","MALFORMED_JSON"),("duplicate","MALFORMED_JSON"),
    ("short","OUTPUT_TRUNCATED"),("refusal","REFUSED"),("array","INVALID_SHAPE"),("unexpected_finish","INVALID_ENVELOPE"),
    ("bad_envelope","INVALID_ENVELOPE"),("http401","AUTH_FAILED"),("http429","RATE_LIMITED"),("timeout","TIMEOUT"),
])
async def test_teaching_part_transport(case,category):
    cfg=Settings(_env_file=None,llm_provider="deepseek",llm_model="deepseek-flash",llm_api_base="https://api.deepseek.com/v1",llm_api_key=MARK,llm_max_retries=0)
    client=LLMClient(cfg); native=httpx.AsyncClient;seen=[]
    def responder(request):
        body=json.loads(request.content);seen.append(1)
        assert body["thinking"]=={"type":"disabled"} and body["max_tokens"]==800
        assert len(request.headers["X-Client-Request-Id"])>16
        if case=="timeout":raise httpx.ReadTimeout("private: "+MARK,request=request)
        k=case
        val={"ok":'{"x":1}',"empty":" ","nonjson":"model payload "+MARK,"duplicate":'{"a":1,"a":2}',"array":"[]"}.get(k,'{"x":1}')
        finish={"unexpected_finish":MARK,"short":"length","refusal":"content_filter"}.get(k,"stop")
        msg={"content":val,"reasoning_content":MARK}
        env={"choices":[{"finish_reason":finish,"message":msg}],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}
        if k=="bad_envelope":env={"debug":MARK}
        return httpx.Response({"http401":401,"http429":429}.get(k,200),json=env,headers={"x-request-id":MARK})
    with patch("app.llm.httpx.AsyncClient",lambda **kw:native(transport=httpx.MockTransport(responder),**kw)):
        payload,diag=await client.chat_teaching_part(system="Synthetic JSON",user=MARK,purpose="question",max_tokens=800,timeout=30)
    assert len(seen)==1 and diag["category"]==category
    assert MARK not in json.dumps(diag) and diag["providerRequestId"] is None
    assert (payload=={"x":1}) if case=="ok" else payload is None
    if case=="ok":
        assert diag["finishReason"]=="stop" and diag["totalTokens"]==5 and diag["status"]=="ok"
    if case=="short":
        assert diag["finishReason"]=="length" and diag["completionTokens"]==2

@pytest.mark.asyncio
async def test_bad_purpose_or_limit_is_rejected_without_http():
    client=LLMClient(Settings(_env_file=None,llm_provider="deepseek",llm_model="deepseek-flash",llm_api_base="https://api.deepseek.com/v1",llm_api_key=MARK))
    with patch("app.llm.httpx.AsyncClient",side_effect=AssertionError("must not dispatch")):
        for purpose,cap in [("unexpected",1000),("question",3000),("dimensions",0)]:
            payload,diag=await client.chat_teaching_part(system="",user=MARK,purpose=purpose,max_tokens=cap,timeout=20)
            assert payload is None and diag["category"]=="BUDGET_INVALID"
