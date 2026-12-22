"""Contract/unit only: no real audio provider called, all credentials are synthetic."""
from __future__ import annotations
import asyncio, io, wave
from types import SimpleNamespace
import httpx, pytest
from app.config import Settings
from app.errors import AppError
from app.services import audio_service as audio

def wav(width=2, rate=16000):
    buf=io.BytesIO()
    with wave.open(buf,"wb") as w:
        w.setparams((1,width,rate,0,"NONE","not compressed"));w.writeframes(bytes(rate*width//10))
    return buf.getvalue()

@pytest.mark.parametrize("provider,path,with_model", [("deepseek","/v1/tools/asr",False),("openai_compat","/v1/audio/transcriptions",True)])
def test_provider_wire(monkeypatch,tmp_path,provider,path,with_model):
    cfg=Settings(_env_file=None,asr_provider=provider,asr_api_base="https://api.deepseek.com/v1",asr_api_key="unit-only",asr_model="unit-model")
    p=tmp_path/"clip.wav";p.write_bytes(wav()); taken=[]
    async def handler(req):
        body=await req.aread()
        assert req.url.path==path and req.headers['Authorization']=="Bearer unit-only"
        assert b'name="file"' in body and b'RIFF' in body
        assert (b'name="model"' in body)==with_model and (b'name="language"' in body)==with_model
        taken.append(1);return httpx.Response(200,json={"text":"离线接口示例"})
    original=httpx.AsyncClient
    monkeypatch.setattr(audio.httpx,"AsyncClient",lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    clip=SimpleNamespace(storage_path=str(p),filename="clip.wav",content_type="audio/wav",duration_ms=100)
    assert asyncio.run(audio.transcribe_with_provider(cfg,clip,"zh"))=="离线接口示例" and len(taken)==1

@pytest.mark.parametrize("bad,host",[("8bit","https://api.deepseek.com/v1"),("truncated","https://api.deepseek.com/v1"),
                                  ("rate","https://api.deepseek.com/v1"),("valid","https://wrong.invalid/v1")])
def test_deepseek_refuses_before_dispatch(monkeypatch,tmp_path,bad,host):
    cfg=Settings(_env_file=None,asr_provider="deepseek",asr_api_base=host,asr_api_key="unit-only")
    p=tmp_path/"clip.wav";p.write_bytes({"8bit":wav(1),"truncated":wav()[:-12],"rate":wav(rate=11025),"valid":wav()}[bad])
    clip=SimpleNamespace(storage_path=str(p),filename="clip.wav",content_type="audio/wav",duration_ms=25)
    monkeypatch.setattr(audio.httpx,"AsyncClient",lambda **_:pytest.fail("must not dispatch"))
    with pytest.raises(AppError):asyncio.run(audio.transcribe_with_provider(cfg,clip,"zh"))
