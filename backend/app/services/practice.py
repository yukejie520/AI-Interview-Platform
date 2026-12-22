"""General bank-backed practice. Not a frozen assessment or a fairness receipt."""
from random import SystemRandom
from sqlalchemy import select
from ..errors import AppError
from ..ids import sha256_json
from ..models import Answer, InterviewSession, Message, SessionEvent, SessionStep
from .question_bank import PLAN_LAYOUT, list_questions

VERSION = "practice-model-v1"
PLAN = "practice.plan.v1"
CONFIRM = "practice.answer_confirmed.v1"
TYPES = ("technical","project","scenario","behavior")
STAGE = dict(technical="技术知识",project="项目深挖",scenario="场景分析",behavior="行为沟通")


def reject(code, msg, status=409):
    raise AppError(status,code,msg,retryable=False)


def select_plan(db, job_id, bank_id, guest_id, types):
    if not types or len(set(types))!=len(types) or set(types)-set(TYPES):
        reject("INVALID_PRACTICE_TYPES","请选择不重复的有效题型。",422)
    types=[k for k in TYPES if k in types]
    choices=list_questions(db,job_id,bank_version=bank_id)
    previous=db.scalar(select(InterviewSession.id).where(InterviewSession.guest_id==guest_id,
        InterviewSession.job_id==job_id,InterviewSession.rubric_version==VERSION,
        InterviewSession.question_bank_version==bank_id).order_by(InterviewSession.started_at.desc(),InterviewSession.id.desc()).limit(1))
    last=set(db.scalars(select(SessionStep.question_id).where(SessionStep.session_id==previous))) if previous else set()
    slots=[k for k,_ in PLAN_LAYOUT if k in types] if len(types)==4 else (types*5)[:5]
    rng=SystemRandom();used=set();rows=[]
    for i,k in enumerate(slots):
        pool=[q for q in choices if q.question_type==k and q.id not in used]
        if not pool:reject("PRACTICE_POOL_INSUFFICIENT","所选岗位和题型没有足够的不重复真题。",503)
        q=rng.choice([q for q in pool if q.id not in last] or pool);used.add(q.id)
        rows.append({"index":i,"stage":STAGE[k],"question":q})
    return rows


def append(db,session,kind,values):
    from .interview_service import append_event
    body={**values,"sessionId":session.id,"jobId":session.job_id,"sessionVersion":session.version,"rubricVersion":VERSION}
    return append_event(db,session,kind,{**body,"receiptDigest":sha256_json(body)})


def valid(row,session):
    if not row:return False
    body=dict(row.payload);digest=body.pop("receiptDigest",None)
    return (row.session_id==session.id and body.get("sessionId")==session.id and body.get("jobId")==session.job_id
        and body.get("sessionVersion")==row.version and body.get("rubricVersion")==session.rubric_version==VERSION
        and digest==sha256_json(body))


def plan(db,session):
    rows=list(db.scalars(select(SessionEvent).where(SessionEvent.session_id==session.id,SessionEvent.event_type==PLAN)))
    if len(rows)!=1 or not valid(rows[0],session):reject("PRACTICE_PLAN_MISMATCH","本场面试计划不可核对。")
    return rows[0]


def seal(db,session,types,*,teaching_parts=False,score_protocol=None,materials_version=None):
    from .practice_score_map import PROTOCOL
    if score_protocol is not None and (score_protocol!=PROTOCOL or teaching_parts is not True):
        reject("PRACTICE_SCORE_CONSENT_REQUIRED","练习分项反馈协议与授权不一致。",422)
    if materials_version is not None and (materials_version != "role-rag-v1" or score_protocol != PROTOCOL or not teaching_parts):
        reject("PRACTICE_MATERIALS_CONSENT_REQUIRED","岗位资料与本场练习授权不一致。",422)
    steps=list(db.scalars(select(SessionStep).where(SessionStep.session_id==session.id).order_by(SessionStep.index)))
    if len(steps)!=5 or len({s.question_id for s in steps})!=5:reject("PRACTICE_PLAN_MISMATCH","面试计划不完整。")
    return append(db, session,PLAN,{**({"teachingPartsVersion":"r12-parts-v1"} if teaching_parts else {}),
        **({"practiceMaterialsVersion":materials_version} if materials_version else {}),
        **({"practiceScoreProtocol":score_protocol} if score_protocol else {}),
        "selectedTypes":list(types),"allowProvider":True,"allowTeaching":True,
        "bankVersion":session.question_bank_version,"steps":[{"index":x.index,"rootId":x.id,"questionId":x.question_id,"questionType":x.question_type} for x in steps]})


def confirmed_submit(db,session,message,accepted,generation,step):
    saved=plan(db,session)
    if not step or not any(x["rootId"]==step.id and x["index"]==message.main_index and
        x["questionId"]==(message.parent_question_id if message.follow_up else message.question_id) for x in saved.payload["steps"]):
        reject("PRACTICE_ANSWER_MISMATCH","回答与本场既定题目不一致。")
    # Reference the actual server-authored prompt preceding this reply. This is NOT a
    # claim that the client read the full question or received a fair answer window.
    prompt=db.scalar(select(Message).where(Message.session_id==session.id,Message.role=="interviewer",
        Message.seq==message.seq-1,Message.main_index==message.main_index,Message.question_id==message.question_id))
    a=db.scalar(select(Answer).where(Answer.session_id==session.id,Answer.message_id==message.id))
    if not prompt or not a or generation.trigger_message_id!=message.id or accepted.payload["generationId"]!=generation.id:
        reject("PRACTICE_ANSWER_MISMATCH","无法核对已受理回答及对应题目。")
    return append(db,session,CONFIRM,{"planId":saved.id,"rootId":step.id,"messageId":message.id,"answerId":a.id,
        "questionId":message.question_id,"answerRevision":message.answer_revision,"answerSha256":message.final_text_sha256,
        "promptMessageId":prompt.id,"acceptedEventId":accepted.id,"generationId":generation.id})


def revoke(db,session,mid,digest):
    from . import assessment_receipts as r
    act=r.latest(db,session.id,CONFIRM,messageId=mid)
    if not valid(act,session) or act.payload.get("answerSha256")!=digest:
        reject("PRACTICE_ANSWER_UNCONFIRMED","没有相符的已提交回答。")
    return r.latest(db,session.id,r.REVOKE,messageId=mid) or append(db,session,r.REVOKE,{"messageId":mid,"answerSha256":digest})
