"""All examples are synthetic; no network.
The pilot schema exercised with 'JSON' absent from the candidate and question."""
import asyncio,json
import httpx,pytest
from app.llm import _safe_rejection
from app.agent.interviewer import _pilot_llm
from app.services import frozen_report as fr, assessment_path as ap

def example(spec):
    assert "JSON" in spec
    return json.JSONDecoder().raw_decode(spec[spec.index("{"):])[0]

def test_live_pilot_valid_schema_without_user_json():
    class Stub:
        async def chat_json(self, *,system,user,**kw):
            assert "json" not in user.lower()
            data=example(system)
            assert data=={"decision":"next_question","anchor":None,"probe":None}
            return data
    assert asyncio.run(_pilot_llm(Stub(),{"canFollow":True,"canNext":True,"currentQuestion":{"text":"网络缓存如何工作？"}},"会依次查找缓存。","main"))==("next_question",None)

def test_both_assessment_roles_have_parseable_shape():
    for role in (fr.PROPOSER, fr.REVIEWER):
        item=example(role+"\n"+fr.RULES)["items"][0]
        assert item=={"atom":"<实际指标ID>","status":"INSUFFICIENT","messageId":None,"quote":None,"knowledgeId":None}
        item["atom"]="SYNTHETIC"
        assert fr._decode({"items":[item]},{"answers":[],"kb":[],"anchors":{"SYNTHETIC":{"d":"T"}}})==({"SYNTHETIC":("INSUFFICIENT",None)}, {})

def test_branch_valid_schema_is_conservative(monkeypatch):
    monkeypatch.setattr(ap.r,"provider_allowed",lambda _:True)
    class Stub:
        async def chat_json(self,*,system,**kw):
            data=example(system)
            assert data=={"approved":False,"path":None,"quote":None}
            return data
    assert asyncio.run(ap.review(Stub(),{"choice":"LOCK","text":"只是离线样例"})) is None

@pytest.mark.parametrize("error,suffix",[
    ({"code":"invalid_request_error","param":"response_format","message":"PRIVATE_SAMPLE"},"响应格式配置未获接受"),
    ({"code":"X_PRIVATE_SAMPLE","param":"X_PRIVATE_SAMPLE","message":"PRIVATE_SAMPLE"},""),
    ({"param":[],"code":{},"message":"PRIVATE_SAMPLE"},""),
])
def test_safe_provider_diagnostics(error,suffix):
    out=_safe_rejection(httpx.Response(400,json={"error":error}))
    assert "PRIVATE" not in out and "HTTP 400" in out and out.endswith(suffix)
