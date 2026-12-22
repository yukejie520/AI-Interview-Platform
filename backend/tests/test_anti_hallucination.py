from __future__ import annotations

import copy
import json
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.agent.guard import verify_claims
from app.agent.report_builder import ReportAssemblyError, assemble_and_publish
from app.agent.scoring import score_report
from app.models import (
    BackgroundTask,
    InterviewSession,
    Claim,
    ClaimEvidence,
    Question,
    Report,
    ReportVersion,
    SessionSnapshot,
    SessionStep,
    VerificationRecord,
)
from app.services.rubric import active_rubric_for_job


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code, body
    assert isinstance(body["requestId"], str) and body["requestId"]
    assert body["requestId"] == response.headers["x-request-id"]
    return body


def _strong_answer(q: Question) -> str:
    text = (
        "首先，我负责设计并实现这个问题的完整方案，核心思路与参考答案保持一致。\n"
        f"{q.reference_answer}\n"
        "其次，我会结合评分要点检查前提条件、适用条件和边界，不能只背结论。\n"
        f"{q.scoring_points}\n"
        "最后，对比不同实现方案时，我会根据业务场景做取舍：因为资源与一致性要求取决于条件，"
        "所以必须通过测试和复盘验证结果，例如说明优点、缺点、替代方案、例外与收尾措施。"
    )
    if len(text) > 1900:
        text = text[:1890] + "；最后通过测试验证结果并复盘优化。"
    return text


async def _end_with_report_task(env, client: httpx.AsyncClient) -> tuple[str, str]:
    """Create one answered interview and end it, leaving the report task pending."""
    await env.create_guest(client)
    created = await env.create_interview(client)
    session_id = created["id"]
    snap = await env.snapshot(client, session_id)
    with env.app.state.session_factory() as db:
        question = db.execute(
            select(Question)
            .join(SessionStep, SessionStep.question_id == Question.id)
            .where(
                SessionStep.session_id == session_id,
                SessionStep.index == snap["current"],
                Question.bank_version == snap["questionBankVersion"],
            )
        ).scalars().first()
        assert question is not None
        answer_text = _strong_answer(question)

    await env.submit_answer(client, session_id, text=answer_text, snapshot=snap)
    await env.drain_worker(max_steps=10)  # finish interviewer generation, not end yet
    after_generation = await env.snapshot(client, session_id)
    ended = await env.post(
        client,
        f"/api/v1/interviews/{session_id}/end",
        json={"expectedVersion": after_generation["version"], "reason": "user"},
    )
    assert ended.status_code == 200, ended.text
    body = ended.json()
    assert body["status"] == "ended" and body["reportId"]
    return session_id, body["reportId"]


async def _create_ready_report(env, client: httpx.AsyncClient) -> tuple[str, str]:
    session_id, report_id = await _end_with_report_task(env, client)
    await env.drain_worker(max_steps=20)
    response = await client.get(f"/api/v1/interviews/{session_id}/report/status")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ready", response.text
    return session_id, report_id


def test_score_report_only_counts_verified_supported_claims_and_enforces_coverage():
    rubric = {
        "dimensions": [
            {"key": "A", "label": "A", "weight": 0.2, "coverageThreshold": 0.5, "criteria": ["a1", "a2"]},
            {"key": "B", "label": "B", "weight": 0.2, "coverageThreshold": 0.5, "criteria": ["b1"]},
            {"key": "C", "label": "C", "weight": 0.6, "coverageThreshold": 0.5, "criteria": ["c1"]},
        ],
        "criteria": [
            {"id": "a1", "weight": 0.6},
            {"id": "a2", "weight": 0.4},
            {"id": "b1", "weight": 1.0},
            {"id": "c1", "weight": 1.0},
        ],
        "overallRule": {"minScoredDimensions": 3, "minWeightCoverage": 0.6},
    }
    claims = [
        SimpleNamespace(id="c_a1", criterion_id="a1", proposed_status="MET", answer_message_id="m1"),
        SimpleNamespace(id="c_a2", criterion_id="a2", proposed_status="PARTIAL", answer_message_id="m1"),
        SimpleNamespace(id="c_b1", criterion_id="b1", proposed_status="INCORRECT", answer_message_id="m1"),
        SimpleNamespace(id="c_c1", criterion_id="c1", proposed_status="MET", answer_message_id="m2"),
        SimpleNamespace(id="c_failed", criterion_id="c1", proposed_status="MET", answer_message_id="m2"),
        SimpleNamespace(id="c_contra", criterion_id="c1", proposed_status="MET", answer_message_id="m2"),
    ]
    records = {
        "c_a1": SimpleNamespace(status="completed", verdict="supported"),
        "c_a2": SimpleNamespace(status="completed", verdict="supported"),
        "c_b1": SimpleNamespace(status="completed", verdict="supported"),
        "c_c1": SimpleNamespace(status="completed", verdict="supported"),
        "c_failed": SimpleNamespace(status="failed", verdict=None),
        "c_contra": SimpleNamespace(status="completed", verdict="contradicted"),
    }
    result = score_report(rubric, claims, records)
    dims = {d["key"]: d for d in result["dimensions"]}
    assert dims["A"]["score"] == 80
    assert dims["B"]["score"] == 0
    assert dims["C"]["score"] == 100
    assert result["overallScore"] == 76
    assert result["overallCoverage"] == 1.0
    assert set(result["calculation"]["supportedClaimIds"]) == {"c_a1", "c_a2", "c_b1", "c_c1"}
    assert "c_failed" not in result["calculation"]["supportedClaimIds"]
    assert "c_contra" not in result["calculation"]["supportedClaimIds"]
    assert result["calculation"]["statusMap"] == {"MET": 1.0, "PARTIAL": 0.5, "INCORRECT": 0.0}

    # Coverage below the dimension threshold keeps the dimension null (not zero).
    low_cov_rubric = {
        "dimensions": [
            {"key": "A", "label": "A", "weight": 0.4, "coverageThreshold": 0.5, "criteria": ["a"]},
            {"key": "B", "label": "B", "weight": 0.4, "coverageThreshold": 0.5, "criteria": ["b"]},
            {"key": "C", "label": "C", "weight": 0.2, "coverageThreshold": 0.6, "criteria": ["c1", "c2"]},
        ],
        "criteria": [{"id": "a", "weight": 1}, {"id": "b", "weight": 1}, {"id": "c1", "weight": 0.4}, {"id": "c2", "weight": 0.6}],
        "overallRule": {"minScoredDimensions": 3, "minWeightCoverage": 0.6},
    }
    low_claims = [
        SimpleNamespace(id="ca", criterion_id="a", proposed_status="MET", answer_message_id="m1"),
        SimpleNamespace(id="cb", criterion_id="b", proposed_status="MET", answer_message_id="m1"),
        SimpleNamespace(id="cc1", criterion_id="c1", proposed_status="MET", answer_message_id="m1"),
    ]
    low_records = {c.id: SimpleNamespace(status="completed", verdict="supported") for c in low_claims}
    low = score_report(low_cov_rubric, low_claims, low_records)
    low_dims = {d["key"]: d for d in low["dimensions"]}
    assert low_dims["A"]["score"] == 100
    assert low_dims["B"]["score"] == 100
    assert low_dims["C"]["score"] is None
    assert low["overallCoverage"] == 0.8
    assert low["overallScore"] is None  # weight coverage is sufficient, but only 2 dimensions are scored


@pytest.mark.asyncio
async def test_published_report_integrity_is_reverified_before_return(env):
    async with env.client() as client:
        session_id, report_id = await _create_ready_report(env, client)
        ok = await client.get(f"/api/v1/interviews/{session_id}/reports/{report_id}")
        assert ok.status_code == 200, ok.text
        public = ok.json()
        assert public["overallScore"] is not None
        assert len(public["dimensions"]) == 5
        assert "claims" not in public and "integrity" not in public

        with env.app.state.session_factory() as db:
            rv = db.execute(
                select(ReportVersion).where(ReportVersion.report_id == report_id)
            ).scalars().first()
            assert rv is not None
            tampered = copy.deepcopy(rv.content)
            tampered["summary"] = "被篡改后的报告摘要"
            tampered["overallScore"] = 0
            rv.content = tampered
            db.commit()

        blocked = await client.get(f"/api/v1/interviews/{session_id}/reports/{report_id}")
        assert_error(blocked, 503, "REPORT_INTEGRITY_FAILED")


@pytest.mark.asyncio
async def test_guard_rechecks_exact_quote_knowledge_evidence_and_incorrect_status(env):
    async with env.client() as client:
        session_id, report_id = await _create_ready_report(env, client)

    async with env.db() as db:
        report = db.get(Report, report_id)
        snapshot = db.get(SessionSnapshot, report.snapshot_id) if report and report.snapshot_id else None
        assert report is not None and snapshot is not None
        claims = list(db.execute(select(Claim).where(Claim.report_id == report_id)).scalars().all())
        assert len(claims) >= 3
        evidence = db.execute(select(ClaimEvidence)).scalars().first()
        assert evidence is not None

        evidence_claim = next(c for c in claims if c.id == evidence.claim_id)
        others = [c for c in claims if c.id != evidence_claim.id]
        quote_claim, incorrect_claim = others[0], others[1]

        evidence.chunk_hash = "0" * 64
        quote_claim.quote = (quote_claim.quote or "") + "（篡改）"
        incorrect_claim.proposed_status = "INCORRECT"
        db.flush()

        result = await verify_claims(
            db,
            env.settings,
            env.app.state.llm,
            env.app.state.rag,
            snapshot,
            report_id,
            claims,
        )
        by_claim = {r.claim_id: r for r in result["records"]}

        quote_rec = by_claim[quote_claim.id]
        quote_checks = {c["name"]: c for c in quote_rec.checks["deterministic"]}
        assert quote_rec.status == "completed" and quote_rec.verdict == "contradicted"
        assert quote_rec.method == "deterministic"
        assert quote_checks["quote_exact_match"]["passed"] is False

        ev_rec = by_claim[evidence_claim.id]
        ev_checks = {c["name"]: c for c in ev_rec.checks["deterministic"]}
        assert ev_rec.verdict == "contradicted" and ev_rec.method == "deterministic"
        assert ev_checks["knowledge_evidence_refetch_valid"]["passed"] is False

        inc_rec = by_claim[incorrect_claim.id]
        inc_checks = {c["name"]: c for c in inc_rec.checks["deterministic"]}
        assert all(c["passed"] for c in inc_checks.values())
        assert inc_rec.verdict == "contradicted" and inc_rec.method == "rule"
        assert result["summary"]["contradicted"] >= 3
        assert result["ok"] is False


@pytest.mark.asyncio
async def test_independent_llm_layer_has_blind_inputs_and_fails_closed(env, monkeypatch):
    async with env.client() as client:
        _, report_id = await _create_ready_report(env, client)

    old_provider, old_key = env.settings.llm_provider, env.settings.llm_api_key
    env.settings.llm_provider = "openai_compat"
    env.settings.llm_api_key = "test-key"
    calls: list[dict[str, Any]] = []

    async def fake_chat_json(*, system: str, user: str, temperature: float | None = None, timeout: float | None = None):
        data = json.loads(user)
        calls.append(data)
        return {
            "results": [
                {
                    "claimId": item["claimId"],
                    "verdict": "insufficient" if item["proposedStatus"] in ("INSUFFICIENT", "NOT_OBSERVED") else "supported",
                }
                for item in data["items"]
            ]
        }

    monkeypatch.setattr(env.app.state.llm, "chat_json", fake_chat_json)
    try:
        async with env.db() as db:
            report = db.get(Report, report_id)
            snapshot = db.get(SessionSnapshot, report.snapshot_id) if report and report.snapshot_id else None
            claims = list(db.execute(select(Claim).where(Claim.report_id == report_id)).scalars().all())
            assert report is not None and snapshot is not None and claims
            result = await verify_claims(
                db, env.settings, env.app.state.llm, env.app.state.rag, snapshot, report_id, claims
            )
            assert result["ok"] is True
            assert result["summary"]["method"] == "llm_independent"
            assert len(calls) == 1 and calls[0]["items"]
            expected_keys = {
                "claimId",
                "criterionId",
                "criterionLabel",
                "criterionDescription",
                "question",
                "referenceAnswer",
                "scoringPoints",
                "questionType",
                "rawAnswer",
                "quote",
                "proposedStatus",
            }
            for item in calls[0]["items"]:
                assert set(item) == expected_keys
                assert "rationale" not in item and "score" not in item
            assert all(r.method in ("llm_independent", "rule") for r in result["records"])

            sent_ids = [item["claimId"] for item in calls[0]["items"]]

            async def malformed_chat_json(**_kwargs):
                return {
                    "results": [
                        {"claimId": cid, "verdict": "supported", "extra": True}
                        for cid in sent_ids
                    ]
                }

            monkeypatch.setattr(env.app.state.llm, "chat_json", malformed_chat_json)
            failed = await verify_claims(
                db, env.settings, env.app.state.llm, env.app.state.rag, snapshot, report_id, claims
            )
            failed_records = {r.claim_id: r for r in failed["records"]}
            assert failed["ok"] is False
            assert failed["summary"]["failed"] == len(sent_ids)
            for cid in sent_ids:
                assert failed_records[cid].status == "failed"
                assert failed_records[cid].verdict is None
            db.rollback()
    finally:
        env.settings.llm_provider = old_provider
        env.settings.llm_api_key = old_key


@pytest.mark.asyncio
async def test_report_verification_failure_retries_then_blocks_report(env, monkeypatch):
    async def failed_verify(db, settings, llm, rag, snapshot, report_id, claims):
        return {
            "summary": {
                "total": 1,
                "supported": 0,
                "contradicted": 0,
                "insufficient": 0,
                "failed": 1,
                "verificationIds": ["ver_fake"],
                "method": "rule",
            },
            "records": [],
            "recordsByClaim": {},
            "ok": False,
        }

    monkeypatch.setattr("app.worker.verify_claims", failed_verify)
    async with env.client() as client:
        session_id, report_id = await _end_with_report_task(env, client)
        await env.drain_worker(max_steps=10)

        async with env.db() as db:
            report = db.get(Report, report_id)
            session = db.get(InterviewSession, session_id)
            task = db.execute(select(BackgroundTask).where(BackgroundTask.ref_id == report_id)).scalars().first()
            assert report is not None and task is not None and session is not None
            assert report.status == "failed"
            assert report.error_code == "VERIFICATION_FAILED"
            assert report.retryable is True
            assert task.status == "pending" and task.attempts == 1
            assert session.report_status == "pending"
            task.next_run_at = time.time() - 1
            db.commit()

        await env.drain_worker(max_steps=10)
        async with env.db() as db:
            report = db.get(Report, report_id)
            task = db.execute(select(BackgroundTask).where(BackgroundTask.ref_id == report_id)).scalars().first()
            session = db.get(InterviewSession, session_id)
            assert report is not None and task is not None and session is not None
            assert report.status == "failed" and report.error_code == "VERIFICATION_FAILED"
            assert task.status == "failed" and task.attempts == 2
            assert db.execute(select(ReportVersion).where(ReportVersion.report_id == report_id)).scalars().first() is None
            assert session.report_status == "failed"


@pytest.mark.asyncio
async def test_report_verification_contradiction_blocks_with_review_required(env, monkeypatch):
    async def contradicted_verify(db, settings, llm, rag, snapshot, report_id, claims):
        return {
            "summary": {
                "total": 1,
                "supported": 0,
                "contradicted": 1,
                "insufficient": 0,
                "failed": 0,
                "verificationIds": ["ver_fake"],
                "method": "rule",
            },
            "records": [],
            "recordsByClaim": {},
            "ok": False,
        }

    monkeypatch.setattr("app.worker.verify_claims", contradicted_verify)
    async with env.client() as client:
        _, report_id = await _end_with_report_task(env, client)
        await env.drain_worker(max_steps=10)
        async with env.db() as db:
            report = db.get(Report, report_id)
            task = db.execute(select(BackgroundTask).where(BackgroundTask.ref_id == report_id)).scalars().first()
            assert report is not None and task is not None
            assert report.status == "review_required"
            assert report.error_code == "VERIFICATION_CONTRADICTION"
            assert report.retryable is False
            assert task.status == "failed"
            assert db.execute(select(ReportVersion).where(ReportVersion.report_id == report_id)).scalars().first() is None


@pytest.mark.asyncio
async def test_zero_supported_claims_yields_insufficient_data_not_a_report(env, monkeypatch):
    async def insufficient_verify(db, settings, llm, rag, snapshot, report_id, claims):
        return {
            "summary": {
                "total": 1,
                "supported": 0,
                "contradicted": 0,
                "insufficient": 1,
                "failed": 0,
                "verificationIds": ["ver_fake"],
                "method": "rule",
            },
            "records": [],
            "recordsByClaim": {},
            "ok": True,
        }

    monkeypatch.setattr("app.worker.verify_claims", insufficient_verify)
    async with env.client() as client:
        _, report_id = await _end_with_report_task(env, client)
        await env.drain_worker(max_steps=10)
        async with env.db() as db:
            report = db.get(Report, report_id)
            task = db.execute(select(BackgroundTask).where(BackgroundTask.ref_id == report_id)).scalars().first()
            assert report is not None and task is not None
            assert report.status == "insufficient_data"
            assert task.status == "completed"
            assert db.execute(select(ReportVersion).where(ReportVersion.report_id == report_id)).scalars().first() is None


@pytest.mark.asyncio
async def test_server_score_and_publication_gate_reject_out_of_range_and_unverified_refs(env, monkeypatch):
    original_score = score_report

    def forged_score(rubric, claims, records_by_claim):
        scoring = original_score(rubric, claims, records_by_claim)
        scoring["calculation"]["dimensions"][0]["claimIds"] = ["claim_not_verified"]
        return scoring

    monkeypatch.setattr("app.worker.score_report", forged_score)
    async with env.client() as client:
        session_id, report_id = await _end_with_report_task(env, client)
        await env.drain_worker(max_steps=10)
        async with env.db() as db:
            report = db.get(Report, report_id)
            task = db.execute(select(BackgroundTask).where(BackgroundTask.ref_id == report_id)).scalars().first()
            assert report is not None and task is not None
            assert report.status == "review_required"
            assert report.error_code == "REPORT_ASSEMBLY_REJECTED"
            assert task.status == "failed"
            assert db.execute(select(ReportVersion).where(ReportVersion.report_id == report_id)).scalars().first() is None

            # Directly verify the builder's score-range invariant as well.
            snapshot = db.get(SessionSnapshot, report.snapshot_id)
            session = db.get(InterviewSession, session_id)
            assert snapshot is not None and session is not None
            rubric = snapshot.payload.get("rubric") or active_rubric_for_job(db, session.job_id)
            claims = list(db.execute(select(Claim).where(Claim.report_id == report_id)).scalars().all())
            records = list(db.execute(select(VerificationRecord).where(VerificationRecord.report_id == report_id)).scalars().all())
            by_claim = {r.claim_id: r for r in records}
            valid_scoring = original_score(rubric, claims, by_claim)
            forged = copy.deepcopy(valid_scoring)
            forged["calculation"]["dimensions"][0]["score"] = 101
            verification = {"recordsByClaim": by_claim, "summary": report.verification_summary or {}}
            with pytest.raises(ReportAssemblyError, match="0–100"):
                assemble_and_publish(db, report, snapshot, rubric, claims, verification, forged)
            db.rollback()
