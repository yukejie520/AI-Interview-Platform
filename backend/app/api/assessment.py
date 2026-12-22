"""Narrow authenticated pilot and self-receipt API. Never accepts grades."""
from typing import Literal

from fastapi import Depends, Header, Response
from pydantic import Field
from sqlalchemy.orm import Session

from ..config import Settings
from ..llm import LLMClient
from ..models import Guest
from ..schemas import ApiModel
from ..services import assessment_receipts as r, assessment_path, teaching_feedback
from ..services.idempotency import make_request_hash, require_idempotency_key, run_idempotent
from ..services.interview_service import create_interview, own_session
from .deps import get_db, get_guest, get_settings


class PilotRequest(ApiModel):
    jobId: Literal["java-backend", "web-frontend"]
    allowProvider: bool = False
    allowTeaching: bool = False


class PracticeRequest(PilotRequest):
    teachingPartsConsent: bool = False
    practiceScoreProtocol: Literal["axis-map-v1"] | None = None
    practiceMaterialsVersion: Literal["role-rag-v1"] | None = None
    questionTypes: list[Literal["technical","project","scenario","behavior"]] = Field(min_length=1,max_length=4)


class TeachingRetryRequest(ApiModel):
    acknowledgeModelCall: Literal[True]


class ReceiptRequest(ApiModel):
    action: Literal["acknowledge", "confirm", "revoke", "close", "path"]
    expectedVersion: int = Field(ge=1)
    reference: str = Field(min_length=1, max_length=80)
    digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    statement: str | None = Field(default=None, min_length=10, max_length=1000)


def install(router):
    @router.post("/assessment/practice", include_in_schema=False)
    def create_practice(body: PracticeRequest,response: Response,key: str | None=Header(default=None,alias="Idempotency-Key"),
                        owner:Guest=Depends(get_guest),db:Session=Depends(get_db),cfg:Settings=Depends(get_settings)):
        from ..services import practice
        if body.practiceMaterialsVersion and (not body.teachingPartsConsent or body.practiceScoreProtocol != "axis-map-v1"):
            r.reject("PRACTICE_MATERIALS_CONSENT_REQUIRED","岗位资料辅助点评需要本场明确同意分项模型反馈。",422)
        if body.practiceScoreProtocol is not None and not body.teachingPartsConsent:
            r.reject("PRACTICE_SCORE_CONSENT_REQUIRED","新版练习分项反馈需要本场明确同意。",422)
        if not (body.allowProvider and body.allowTeaching):
            r.reject("INTERVIEW_CONSENT_REQUIRED","同意本场模型用途后才能开始面试。",422)
        if cfg.env != "test" and (not cfg.worker_enabled or not cfg.llm_model.strip() or not cfg.llm_api_key.strip()
                or cfg.report_max_attempts!=1 or not r.provider_allowed(LLMClient(cfg))):
            r.reject("INTERVIEW_MODEL_NOT_READY","面试模型尚未配置就绪，请联系管理员后重试。",503)
        def create():
            result=create_interview(db,cfg,guest_id=owner.id,job_id=body.jobId,practice_types=body.questionTypes)
            session=own_session(db,owner.id,result["id"])
            practice.seal(db,session,body.questionTypes,teaching_parts=body.teachingPartsConsent,
                          score_protocol=body.practiceScoreProtocol,materials_version=body.practiceMaterialsVersion)
            return 201,result
        status,data=run_idempotent(db,cfg,owner_id=owner.id,scope="practice.start.v1",
            key=require_idempotency_key(key,cfg),request_hash=make_request_hash(body=body.model_dump(exclude={"teachingPartsConsent","practiceScoreProtocol","practiceMaterialsVersion"})
                | ({"teachingPartsConsent": True} if body.teachingPartsConsent else {})
                | ({"practiceScoreProtocol":body.practiceScoreProtocol} if body.practiceScoreProtocol else {})
                | ({"practiceMaterialsVersion":body.practiceMaterialsVersion} if body.practiceMaterialsVersion else {})),fn=create)
        response.status_code=status
        return data

    @router.post("/assessment/pilot", include_in_schema=False)
    def create_pilot(body: PilotRequest, response: Response,
                     key: str | None = Header(default=None, alias="Idempotency-Key"),
                     owner: Guest = Depends(get_guest), db: Session = Depends(get_db),
                     cfg: Settings = Depends(get_settings)):
        if cfg.env != "test":
            if not (body.allowProvider and body.allowTeaching):
                r.reject("INTERVIEW_CONSENT_REQUIRED", "同意本场模型用途后才能开始面试。", 422)
            if (not cfg.worker_enabled or not cfg.llm_model.strip() or not cfg.llm_api_key.strip()
                or cfg.report_max_attempts != 1 or not r.provider_allowed(LLMClient(cfg))):
                r.reject("INTERVIEW_MODEL_NOT_READY", "面试模型尚未配置就绪，请联系管理员后重试。", 503)
        r.rulebook()
        if body.allowTeaching and not body.allowProvider:
            r.reject("TEACHING_CONSENT_INVALID", "Teaching feedback requires explicit provider consent.", 422)

        def create():
            body2 = create_interview(db, cfg, guest_id=owner.id, job_id=body.jobId, frozen_pilot=True)
            s = own_session(db, owner.id, body2["id"])
            sealed = r.seal_plan(db, s, allow_provider=body.allowProvider)
            if body.allowTeaching:
                teaching_feedback.consent(db, s, sealed)
            return 201, body2

        status, data = run_idempotent(db, cfg, owner_id=owner.id, scope="assessment.pilot.v1",
                                      key=require_idempotency_key(key, cfg), request_hash=make_request_hash(body=body.model_dump(exclude_none=True, exclude={"allowTeaching"})
                                            | ({"allowTeaching": True} if body.allowTeaching else {})),
                                      fn=create)
        response.status_code = status
        return data

    @router.get("/interviews/{session_id}/assessment/receipts", include_in_schema=False)
    def read_receipts(session_id: str, owner: Guest = Depends(get_guest), db: Session = Depends(get_db)):
        s = own_session(db, owner.id, session_id)
        return {"sessionVersion": s.version, **r.inspect_workbench(db, s)}

    @router.get("/interviews/{session_id}/assessment/feedback", include_in_schema=False)
    def read_feedback(session_id: str, owner: Guest = Depends(get_guest), db: Session = Depends(get_db)):
        from ..errors import AppError
        from ..services.frozen_report import read_partial_feedback
        s = own_session(db, owner.id, session_id)
        try:
            output = read_partial_feedback(db, s)
        except AppError:
            # Never show stale or insufficiently bound evidence.
            output = {"items": []}
        return {**output, "teaching": teaching_feedback.read(db, s)}

    @router.post("/interviews/{session_id}/assessment/teaching/retry", include_in_schema=False)
    def retry_teaching(session_id: str, body: TeachingRetryRequest, response: Response,
                       key: str | None = Header(default=None, alias="Idempotency-Key"),
                       owner: Guest = Depends(get_guest), db: Session = Depends(get_db),
                       cfg: Settings = Depends(get_settings)):
        s = own_session(db, owner.id, session_id)
        status, data = run_idempotent(db, cfg, owner_id=owner.id, scope="assessment.teaching_retry.v1",
            key=require_idempotency_key(key, cfg),
            request_hash=make_request_hash(path_params={"sessionId": session_id}, body=body.model_dump()),
            fn=lambda: (202, teaching_feedback.enqueue_retry(db, s, LLMClient(cfg))))
        response.status_code = status
        return data

    @router.post("/interviews/{session_id}/assessment/receipts", include_in_schema=False)
    def write_receipt(session_id: str, body: ReceiptRequest, response: Response,
                      key: str | None = Header(default=None, alias="Idempotency-Key"),
                      owner: Guest = Depends(get_guest), db: Session = Depends(get_db),
                      cfg: Settings = Depends(get_settings)):
        session = own_session(db, owner.id, session_id)

        def apply():
            from ..services import practice
            if session.rubric_version==practice.VERSION:
                if body.action!="revoke" or not body.digest or session.version!=body.expectedVersion:
                    r.reject("PRACTICE_RECEIPT_NOT_AVAILABLE","常规面试不登记正式考察回执。")
                row=practice.revoke(db,session,body.reference,body.digest)
                return 200,{"receiptId":row.id,"receiptDigest":row.payload["receiptDigest"]}
            r.plan(db, session)
            if session.version != body.expectedVersion or (session.status == "ended" and body.action != "revoke"):
                r.reject("ASSESSMENT_CONTEXT_STALE", "会话事实已更新，请刷新；已结束会话不接受新确认。")
            if body.action == "path" and body.statement and body.digest is None:
                row = assessment_path.create_request(db, session, body.reference, body.statement)
            elif body.action == "acknowledge" and body.digest == body.reference and body.statement is None:
                row = r.acknowledge(db, session, body.digest)
            elif body.action == "confirm" and body.digest:
                row = r.confirm(db, session, body.reference, body.digest)
            elif body.action == "revoke" and body.digest:
                row = r.revoke(db, session, body.reference, body.digest)
            elif body.action == "close" and body.digest is None:
                row = r.close_root(db, session, body.reference)
            else:
                r.reject("ASSESSMENT_BAD_RECEIPT", "确认内容无效。", 422)
            return 200, {"receiptId": row.id, "receiptDigest": row.payload["receiptDigest"]}

        status, data = run_idempotent(db, cfg, owner_id=owner.id, scope="assessment.receipts.v1",
                                      key=require_idempotency_key(key, cfg),
                                      request_hash=make_request_hash(path_params={"sessionId": session_id}, body=body.model_dump()),
                                      fn=apply)
        response.status_code = status
        return data

