"""Full local acceptance flow against the real FastAPI application.

The script uses an isolated SQLite database under backend/data/acceptance,
exercises all public lifecycle stages, runs the durable worker explicitly,
pulls the published report, and verifies its SHA-256 integrity envelope.

Run:
    .venv/Scripts/python backend/scripts/smoke_e2e.py
"""
from __future__ import annotations

import asyncio
import copy
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import Base  # noqa: E402
from app.ids import sha256_json  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import (  # noqa: E402
    Claim,
    ClaimEvidence,
    InterviewSession,
    Question,
    Report,
    ReportVersion,
    RetrievalRecord,
    SessionSnapshot,
    SessionStep,
    VerificationRecord,
)

ACCEPTANCE_DIR = BACKEND_DIR / "data" / "acceptance"
DB_PATH = ACCEPTANCE_DIR / "e2e.sqlite3"
AUDIO_DIR = ACCEPTANCE_DIR / "audio"
RESULT_PATH = ACCEPTANCE_DIR / "e2e_result.json"


def _prepare_acceptance_dir() -> None:
    ACCEPTANCE_DIR.mkdir(parents=True, exist_ok=True)
    acceptance_root = ACCEPTANCE_DIR.resolve()
    audio_resolved = AUDIO_DIR.resolve()
    if acceptance_root not in audio_resolved.parents and audio_resolved != acceptance_root:
        raise RuntimeError("acceptance audio directory escaped workspace")
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(DB_PATH) + suffix)
        target.unlink(missing_ok=True)
    if AUDIO_DIR.exists():
        shutil.rmtree(AUDIO_DIR)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)


def _answer_for_question(q: Question) -> str:
    """Build a deterministic, evidence-rich answer from the frozen bank row.

    It intentionally contains both sources consumed by evaluator/guard rules
    (reference_answer and scoring_points) plus structure/condition/action
    markers. This validates the full verified-report path without any LLM key.
    """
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


async def _drain_worker(app) -> int:
    count = 0
    # Bound the loop to catch accidental task loops instead of hanging forever.
    while count < 100:
        did_work = await app.state.worker.run_once()
        if not did_work:
            return count
        count += 1
    raise RuntimeError("worker did not become idle within 100 tasks")


def _read_factory(app):
    return getattr(app.state, "read_session_factory", app.state.session_factory)


async def _table_counts(app) -> dict[str, int]:
    counts: dict[str, int] = {}
    with _read_factory(app)() as db:
        for name, table in sorted(Base.metadata.tables.items()):
            counts[name] = int(db.scalar(select(func.count()).select_from(table)) or 0)
    return counts


async def run_smoke() -> dict[str, Any]:
    started = time.perf_counter()
    _prepare_acceptance_dir()
    settings = Settings(
        env="test",
        debug=False,
        database_url=f"sqlite:///{DB_PATH.as_posix()}",
        data_dir=ACCEPTANCE_DIR,
        worker_enabled=False,
        guest_rate_limit_per_minute=1000,
        report_max_attempts=2,
        transcription_max_attempts=2,
    )
    app = create_app(settings)
    protocol_headers = {"X-Request-Id": "smoke-e2e-001"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # G1: guest identity + cookie
            guest_resp = await client.post(
                "/api/v1/guests",
                json={},
                headers={"Idempotency-Key": "smoke-guest-1"},
            )
            assert guest_resp.status_code == 200, guest_resp.text
            guest_id = guest_resp.json()["guestId"]

            # S1: create Java interview
            create_resp = await client.post(
                "/api/v1/interviews",
                json={"jobId": "java-backend"},
                headers={"Idempotency-Key": "smoke-create-java-1"},
            )
            assert create_resp.status_code == 201, create_resp.text
            created = create_resp.json()
            session_id = created["id"]

            # I1: verify internal context endpoint and service token enforcement
            context_resp = await client.get(
                f"/internal/v1/interviews/{session_id}/context",
                params={"version": created["version"], "throughSeq": 1},
                headers={"X-Internal-Token": settings.internal_token},
            )
            assert context_resp.status_code == 200, context_resp.text
            assert context_resp.json()["sessionId"] == session_id

            # I3: verify RAG retrieval and white-listed projection
            rag_resp = await client.post(
                "/internal/v1/knowledge/search",
                json={
                    "sessionId": session_id,
                    "jobId": "java-backend",
                    "query": "HashMap 线程安全 并发 集合",
                    "topK": 3,
                },
                headers={"X-Internal-Token": settings.internal_token},
            )
            assert rag_resp.status_code == 200, rag_resp.text
            rag_body = rag_resp.json()
            assert rag_body["items"], "expected RAG hits from imported question bank"
            assert "chunkId" not in rag_body["items"][0]

            decisions: list[dict[str, Any]] = []
            max_turns = 12
            for turn_no in range(1, max_turns + 1):
                snap_resp = await client.get(f"/api/v1/interviews/{session_id}")
                assert snap_resp.status_code == 200, snap_resp.text
                snap = snap_resp.json()
                if snap["status"] == "ready_to_end":
                    break
                assert snap["status"] == "awaiting_answer", (
                    f"unexpected session status before answer: {snap['status']}"
                )
                current_qid = snap["currentQuestionId"]
                assert current_qid

                with _read_factory(app)() as db:
                    sq = db.execute(
                        select(Question)
                        .join(SessionStep, SessionStep.question_id == Question.id)
                        .where(
                            SessionStep.session_id == session_id,
                            SessionStep.index == snap["current"],
                            Question.bank_version == snap["questionBankVersion"],
                        )
                    ).scalars().first()
                    assert sq is not None, f"question row not found for step {snap['current']}"
                    answer_text = _answer_for_question(sq)

                answer_resp = await client.post(
                    f"/api/v1/interviews/{session_id}/answers",
                    json={
                        "questionId": current_qid,
                        "turn": snap["turn"],
                        "expectedVersion": snap["version"],
                        "modality": "text",
                        "originalText": answer_text,
                        "finalText": answer_text,
                    },
                    headers={"Idempotency-Key": f"smoke-answer-{turn_no}-{current_qid}"},
                )
                assert answer_resp.status_code == 202, answer_resp.text
                accepted = answer_resp.json()
                assert accepted["status"] == "generating"

                await _drain_worker(app)
                gen_resp = await client.get(
                    f"/api/v1/interviews/{session_id}/generations/{accepted['generationId']}"
                )
                assert gen_resp.status_code == 200, gen_resp.text
                gen = gen_resp.json()
                assert gen["status"] == "completed", gen
                decision = gen.get("decision")
                decisions.append(
                    {
                        "turn": turn_no,
                        "questionId": current_qid,
                        "isFollowUp": bool(snap["currentIsFollowUp"]),
                        "generationId": accepted["generationId"],
                        "decision": decision,
                        "status": gen["status"],
                        "version": gen["version"],
                    }
                )

            # S2 after the final decision must be ready_to_end.
            final_snap_resp = await client.get(f"/api/v1/interviews/{session_id}")
            assert final_snap_resp.status_code == 200, final_snap_resp.text
            final_snap = final_snap_resp.json()
            assert final_snap["status"] == "ready_to_end", final_snap
            assert 5 <= final_snap["answered"] <= 6, final_snap

            # C3 messages pagination check
            messages_resp = await client.get(f"/api/v1/interviews/{session_id}/messages")
            assert messages_resp.status_code == 200, messages_resp.text
            messages_body = messages_resp.json()
            assert messages_body["items"] and messages_body["hasMore"] is False

            # S5: end + report task
            end_resp = await client.post(
                f"/api/v1/interviews/{session_id}/end",
                json={"expectedVersion": final_snap["version"], "reason": "completed"},
                headers={"Idempotency-Key": "smoke-end-java-1"},
            )
            assert end_resp.status_code == 200, end_resp.text
            ended = end_resp.json()
            assert ended["status"] == "ended" and ended["reportId"]

            drained_for_report = await _drain_worker(app)
            task_drained_counts = {"afterEndDrainTasks": drained_for_report, **await _table_counts(app)}

            status_resp = await client.get(f"/api/v1/interviews/{session_id}/report/status")
            assert status_resp.status_code == 200, status_resp.text
            report_status_body = status_resp.json()
            assert report_status_body["status"] == "ready", report_status_body
            report_id = report_status_body["reportId"]

            # R2: published report + projected public shape
            report_resp = await client.get(
                f"/api/v1/interviews/{session_id}/reports/{report_id}",
                headers=protocol_headers,
            )
            assert report_resp.status_code == 200, report_resp.text
            assert report_resp.headers.get("x-request-id") == "smoke-e2e-001"
            report = report_resp.json()
            assert report["reportId"] == report_id
            assert report["sessionId"] == session_id
            assert len(report["dimensions"]) == 5
            assert report["overallScore"] is not None, report
            assert report["suggestions"] is not None
            assert "claims" not in report and "verificationSummary" not in report

            # Verify the stored ReportVersion hash independently.
            with _read_factory(app)() as db:
                rv = db.execute(
                    select(ReportVersion).where(ReportVersion.report_id == report_id).order_by(ReportVersion.version.desc())
                ).scalars().first()
                assert rv is not None
                content_without_integrity = copy.deepcopy(rv.content)
                integrity = content_without_integrity.pop("integrity", None)
                recomputed = sha256_json(content_without_integrity)
                assert integrity == {"algorithm": "sha256", "contentHash": recomputed}
                assert recomputed == rv.content_hash
                claim_rows = int(
                    db.scalar(select(func.count()).select_from(Claim).where(Claim.report_id == report_id)) or 0
                )
                verification_rows = int(
                    db.scalar(
                        select(func.count()).select_from(VerificationRecord).where(
                            VerificationRecord.report_id == report_id
                        )
                    )
                    or 0
                )
                evidence_rows = int(
                    db.scalar(
                        select(func.count())
                        .select_from(ClaimEvidence)
                        .join(Claim, Claim.id == ClaimEvidence.claim_id)
                        .where(Claim.report_id == report_id)
                    )
                    or 0
                )
                retrieval_rows = int(db.scalar(select(func.count()).select_from(RetrievalRecord)) or 0)
                snapshot = db.get(SessionSnapshot, ended["snapshotId"])
                assert snapshot is not None
                stored_session = db.get(InterviewSession, session_id)
                assert stored_session is not None and stored_session.report_status == "ready"

            # Second job path + no-answer report path (web-frontend).
            web_create = await client.post(
                "/api/v1/interviews",
                json={"jobId": "web-frontend"},
                headers={"Idempotency-Key": "smoke-create-web-1"},
            )
            assert web_create.status_code == 201, web_create.text
            web_created = web_create.json()
            web_end = await client.post(
                f"/api/v1/interviews/{web_created['id']}/end",
                json={"expectedVersion": web_created["version"], "reason": "user"},
                headers={"Idempotency-Key": "smoke-end-web-1"},
            )
            assert web_end.status_code == 200, web_end.text
            assert web_end.json()["reportStatus"] == "insufficient_data"
            web_status = await client.get(f"/api/v1/interviews/{web_created['id']}/report/status")
            assert web_status.status_code == 200 and web_status.json()["status"] == "insufficient_data"

            # E1 replay probe against ended session: full history closes cleanly.
            event_text = ""
            async with client.stream(
                "GET",
                f"/api/v1/interviews/{session_id}/events",
                headers={"Last-Event-ID": "0"},
            ) as stream_resp:
                assert stream_resp.status_code == 200
                assert stream_resp.headers["content-type"].startswith("text/event-stream")
                async for chunk in stream_resp.aiter_text():
                    event_text += chunk
                    if "event: session.ended" in event_text:
                        break

            counts = await _table_counts(app)
            duration_ms = int((time.perf_counter() - started) * 1000)
            result = {
                "ok": True,
                "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "durationMs": duration_ms,
                "databasePath": str(DB_PATH),
                "guestId": guest_id,
                "sessionId": session_id,
                "jobId": "java-backend",
                "webFrontendSessionId": web_created["id"],
                "knowledgeVersion": rag_body["knowledgeVersion"],
                "ragSample": {
                    "retrieval": rag_body["retrieval"],
                    "itemCount": len(rag_body["items"]),
                    "firstEvidenceId": rag_body["items"][0]["evidenceId"],
                    "firstTitle": rag_body["items"][0]["source"]["title"],
                    "firstScore": rag_body["items"][0]["score"],
                },
                "answered": final_snap["answered"],
                "followUpsUsed": final_snap["followUpsUsed"],
                "decisions": decisions,
                "insufficientDataVerified": True,
                "sseEndedEventReplayed": "event: session.ended" in event_text,
                "report": {
                    "reportId": report_id,
                    "status": report_status_body["status"],
                    "overallScore": report["overallScore"],
                    "dimensionScores": [
                        {"key": d["key"], "label": d["label"], "score": d["score"]}
                        for d in report["dimensions"]
                    ],
                    "strengthCount": len(report["strengths"]),
                    "weaknessCount": len(report["weaknesses"]),
                    "suggestionCount": len(report["suggestions"]),
                    "contentHash": rv.content_hash,
                    "integrityVerified": True,
                },
                "audit": {
                    "claims": claim_rows,
                    "claimEvidence": evidence_rows,
                    "verificationRecords": verification_rows,
                    "retrievalRecords": retrieval_rows,
                    "snapshotId": ended["snapshotId"],
                },
                "tableCounts": counts,
                "workerDrain": task_drained_counts,
            }
            RESULT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            return result


def main() -> int:
    try:
        result = asyncio.run(run_smoke())
    except Exception as exc:  # write machine-readable failure for acceptance diagnosis
        ACCEPTANCE_DIR.mkdir(parents=True, exist_ok=True)
        failure = {"ok": False, "errorType": type(exc).__name__, "error": str(exc)}
        RESULT_PATH.write_text(json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(failure, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
