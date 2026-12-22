"""Production entry gates with real ASGI/SQLite and no external request."""
import asyncio
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import uuid
from unittest.mock import patch

import httpx
from sqlalchemy import select

from app.agent.interviewer import finalize_decision
from app.config import Settings
from app.errors import AppError
from app.llm import LLMClient
from app.main import create_app
from app.models import InterviewSession

ROOT = Path(__file__).resolve().parents[2]
RUBRIC = ROOT / "runtime/ZHIMIAN_P0_C00_R1_v1.2.1_FINAL_REVIEW.zip"


def test_normal_entry_gates():
    async def exercise(directory):
        tmp = Path(directory)
        settings = Settings(_env_file=None, env="dev", data_dir=tmp,
                            database_url=f"sqlite:///{(tmp / 'offline-entry.sqlite3').as_posix()}",
                            worker_enabled=False, embedding_provider="local", asr_provider="unconfigured",
                            llm_provider="local", llm_api_key="", guest_rate_limit_per_minute=100)
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                async def post(path, body):
                    return await client.post("/api/v1/" + path, json=body, headers={"Idempotency-Key": str(uuid.uuid4())})
                assert (await post("guests", {"reuse": True})).status_code == 200
                good = {"jobId": "java-backend", "allowProvider": True, "allowTeaching": True}
                assert (await post("interviews", {"jobId": "java-backend"})).status_code == 409
                unsigned = await post("assessment/pilot", {**good, "allowTeaching": False})
                assert unsigned.status_code == 422
                assert unsigned.json()["code"] == "INTERVIEW_CONSENT_REQUIRED"
                missing = await post("assessment/pilot", good)
                assert missing.status_code == 503
                assert missing.json()["code"] == "INTERVIEW_MODEL_NOT_READY"
                with app.state.session_factory() as db:
                    assert list(db.scalars(select(InterviewSession))) == []
                settings.llm_provider = "deepseek"
                settings.llm_api_base = "https://api.deepseek.com/v1"
                settings.llm_model = "deepseek-flash"
                settings.llm_api_key = "test-only-not-a-real-token"
                settings.llm_max_retries = 0
                settings.report_max_attempts = 1
                assert (await post("assessment/pilot", good)).status_code == 503  # stopped worker
                settings.worker_enabled = True   # readiness only; lifespan already skipped starting worker
                settings.llm_max_retries = 1
                assert (await post("assessment/pilot", good)).status_code == 503  # invisible retry disallowed
                settings.llm_max_retries = 0
                for job, q in (("java-backend", "JAVA_001"), ("web-frontend", "WEB_001")):
                    created = await post("assessment/pilot", {**good, "jobId": job})
                    assert created.status_code == 201, created.text
                    sid = created.json()["id"]
                    restored = await client.get(f"/api/v1/interviews/{sid}")
                    assert restored.status_code == 200
                    assert restored.json()["currentQuestionId"] == q

    def no_network(*args, **kwargs):
        raise AssertionError("network must not be used during the entry checks")

    with TemporaryDirectory() as d:
        with patch.dict(os.environ, {"ZHIMIAN_FROZEN_RUBRIC_ZIP": str(RUBRIC),
                                      "ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED": "1"}):
            with patch("socket.getaddrinfo", new=no_network):
                asyncio.run(exercise(d))


def test_missing_model_cannot_switch_running_interview_to_local():
    settings = Settings(_env_file=None, env="dev", llm_provider="local", llm_api_key="")
    for pilot in (True, False):
        try:
            asyncio.run(finalize_decision(settings, LLMClient(settings),
                {"frozenPilot": pilot, "frozenExternalAllowed": True}, trigger_type="answer",
                answer_text="consented and already accepted", generation_id="test"))
        except AppError as error:
            assert error.status_code == 503
            assert error.code == "INTERVIEW_MODEL_NOT_READY"
        else:
            raise AssertionError(f"running interview must not switch to rules (pilot={pilot})")


if __name__ == "__main__":
    test_normal_entry_gates()
    print("PASS production entry gates, two roles, no external HTTP, no empty created session on refusal")
    test_missing_model_cannot_switch_running_interview_to_local()
    print("PASS model failure does not fall back to local questions")
