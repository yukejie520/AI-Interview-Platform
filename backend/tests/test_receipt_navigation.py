"""Read model flags are hints, never substitutes for authoritative user receipts."""
from pathlib import Path
import os
import pytest
from sqlalchemy import select
from app.models import SessionEvent

@pytest.mark.asyncio
@pytest.mark.parametrize("consent", [True, False])
async def test_navigation_uses_sealed_provider_choice_without_writing_receipts(env, monkeypatch, consent):
    rubric = Path(os.environ["ZHIMIAN_TEST_FROZEN_RUBRIC_ZIP"])
    monkeypatch.setenv("ZHIMIAN_FROZEN_RUBRIC_ZIP", str(rubric))
    monkeypatch.delenv("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED", raising=False)
    async with env.client() as client:
        await env.create_guest(client)
        created = await env.post(client, "/api/v1/assessment/pilot",
                                 json={"jobId":"web-frontend","allowProvider":consent})
        assert created.status_code == 201
        sid = created.json()["id"]
        route = f"/api/v1/interviews/{sid}/assessment/receipts"
        one = (await client.get(route)).json()
        two = (await client.get(route)).json()
        assert one == two and one["allowProvider"] is consent
        assert one["notice"]["question"] and not one["notice"]["acknowledged"]
        assert not any(item["canClose"] for item in one["roots"])
        assert one["answers"] == []
        async with env.db() as db:
            rows = db.execute(select(SessionEvent.event_type).where(SessionEvent.session_id==sid)).scalars().all()
            assert "assessment.plan.v1" in rows
            assert not set(rows) & {"assessment.notice_ack.v1","assessment.answer_confirmed.v1","assessment.root_closed.v1"}
