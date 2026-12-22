"""Server-owned frozen pilot and explicit, same-visitor scoring receipts."""
from functools import lru_cache
import os
from pathlib import Path

from sqlalchemy import select

from agent.assessment.frozen_rubric import ARCHIVE_SHA256, RUBRIC_SHA256, VERSION, load_frozen_rubric
from ..errors import AppError
from ..ids import sha256_json, sha256_text
from ..models import Answer, BackgroundTask, Generation, Message, SessionEvent, SessionStep, TranscriptionConfirmation
from .frozen_scoring import PLANS

PLAN = "assessment.plan.v1"
DELIVERY = "assessment.notice_ack.v1"
CONFIRM = "assessment.answer_confirmed.v1"
REVOKE = "assessment.answer_revoked.v1"
CLOSE = "assessment.root_closed.v1"
PATH = "assessment.path_approved.v1"
SOURCE_STATEMENT = "assessment.path_statement.v1"


def reject(code, message, status=409):
    raise AppError(status, code, message, retryable=False)


@lru_cache(maxsize=1)
def _read(path, mtime, size):
    return load_frozen_rubric(path, version=VERSION)


def provider_allowed(llm):
    # Only a real, explicitly opted-in configured DeepSeek adapter is eligible.
    # The shared generic LLM client can otherwise point at local fixtures.
    from ..llm import LLMClient
    return (type(llm) is LLMClient and os.environ.get("ZHIMIAN_ASSESSMENT_PROVIDER_ENABLED") == "1"
            and llm.configured and llm.provider == "deepseek"
            and llm.api_base in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
            and llm.settings.llm_max_retries == 0)


def rulebook():
    path = os.environ.get("ZHIMIAN_FROZEN_RUBRIC_ZIP")
    if not path:
        reject("FROZEN_RUBRIC_UNAVAILABLE", "冻结评分制品尚未配置。", 503)
    try:
        p = Path(path)
        st = p.stat()
        return _read(p, st.st_mtime_ns, st.st_size)
    except (ValueError, OSError):
        reject("FROZEN_RUBRIC_UNAVAILABLE", "冻结评分制品未通过校验。", 503)


def _rows(db, table, **fields):
    stmt = select(table).filter_by(**fields)
    if table is SessionEvent:
        stmt = stmt.order_by(SessionEvent.id)
    return list(db.execute(stmt).scalars())


def events(db, sid, types):
    return [row for row in _rows(db, SessionEvent, session_id=sid) if row.event_type in types]


def latest(db, sid, kind, **match):
    return next((row for row in reversed(events(db, sid, {kind})) if all(row.payload.get(k) == v for k, v in match.items())), None)


def append(db, session, event, payload):
    # Import lazily to let existing lifecycle create/freeze the pilot.
    from .interview_service import append_event
    signed = {"sessionId": session.id, "jobId": session.job_id, "sessionVersion": session.version,
              "rubricVersion": VERSION, **payload}
    return append_event(db, session, event, {**signed, "receiptDigest": sha256_json(signed)})


def valid_receipt(row, session):
    p = dict(row.payload)
    digest = p.pop("receiptDigest", None)
    return (row.session_id == session.id and p.get("sessionId") == session.id and p.get("jobId") == session.job_id
            and p.get("rubricVersion") == VERSION and p.get("sessionVersion") == row.version and digest == sha256_json(p))


def seal_plan(db, session, *, allow_provider):
    steps = sorted(_rows(db, SessionStep, session_id=session.id), key=lambda s:s.index)
    if tuple(x.question_id for x in steps) != PLANS[session.job_id] or [x.index for x in steps] != list(range(5)):
        reject("ASSESSMENT_PLAN_MISMATCH", "正式试点计划与冻结量表不一致。")
    return append(db, session, PLAN, {"steps": [{"rootId": s.id, "questionId": s.question_id, "index": s.index} for s in steps],
                                     "bankVersion": session.question_bank_version, "knowledgeVersion": session.knowledge_version,
                                     "archiveSha256": ARCHIVE_SHA256, "memberSha256": RUBRIC_SHA256, "allowProvider": allow_provider})


def plan(db, session):
    if session.rubric_version != VERSION:
        reject("ASSESSMENT_NOT_ENABLED", "此会话未使用冻结评分。", 404)
    result = latest(db, session.id, PLAN)
    if result is None or not valid_receipt(result, session):
        reject("ASSESSMENT_PLAN_MISSING", "找不到有效的冻结计划。")
    return result


def current_notice(db, session):
    sealed = plan(db, session)
    if session.status != "awaiting_answer":
        return None
    selected = next((s for s in sealed.payload["steps"] if s["index"] == session.current_main_index), None)
    if selected is None:
        reject("ASSESSMENT_PLAN_MISMATCH", "当前轮次不属于已冻结计划。")
    messages = _rows(db, Message, session_id=session.id, role="interviewer", main_index=selected["index"], question_id=session.current_question_id)
    if len(messages) != 1 or messages[0].follow_up != session.current_is_follow_up:
        reject("ASSESSMENT_PROMPT_MISSING", "当前题面无法从已提交消息重取。")
    m = messages[0]
    qid = selected["questionId"]
    q = rulebook().questions[qid]
    path = latest(db, session.id, PATH, rootId=selected["rootId"])
    branch = None
    if path is not None:
        if not valid_receipt(path, session) or path.payload.get("confirmedPath") not in ("LOCK", "NONLOCK"):
            reject("ASSESSMENT_PATH_INVALID", "评分路径记录无效。")
        branch = path.payload["confirmedPath"]
    # Only solicit frozen full notice at root, with a separately reviewed JAVA_025 path.
    if m.follow_up:
        notice = m.text
        atoms = []
    elif qid == "JAVA_025":
        if branch:
            notice = q["activation"]["branches"][branch]["prompt"]
            atoms = [*q["activation"]["common"], *q["activation"]["branches"][branch]["ids"]]
        else:
            from agent.assessment.opportunity_index import COMMON_C_PROMPT
            notice = COMMON_C_PROMPT
            atoms = ["JAVA_025-06"]
    else:
        notice = q["supplement"]
        atoms = [a["id"] for a in q["atoms"] if a["required"]]
    binding = {**selected, "messageId": m.id, "turn": session.turn, "questionId": m.question_id,
               "rootQuestionId": qid, "question": m.text, "additionalPrompt": notice,
               "atoms": atoms, "branch": branch, "noticeVersion": session.version}
    path_statement = latest(db, session.id, SOURCE_STATEMENT, rootId=selected["rootId"])
    path_task = (next(iter(_rows(db, BackgroundTask, session_id=session.id, kind="assessment_path", ref_id=str(path_statement.id))), None)
                 if path_statement else None)
    return {**binding, "noticeDigest": sha256_json(binding),
            "pathStatus": ("approved" if path else path_task.status if path_task else None),
            "acknowledged": bool(latest(db, session.id, DELIVERY, noticeDigest=sha256_json(binding)))}


def acknowledge(db, session, digest):
    n = current_notice(db, session)
    if not n or n["noticeDigest"] != digest:
        reject("ASSESSMENT_NOTICE_STALE", "题面已变化，请刷新后确认。")
    existing = latest(db, session.id, DELIVERY, noticeDigest=digest)
    if existing is not None:
        return existing
    return append(db, session, DELIVERY, {k:v for k,v in n.items() if k not in {"question", "acknowledged", "pathStatus"}})


def answer_link(db, session, message_id):
    m = db.get(Message, message_id)
    if m is None or m.session_id != session.id or m.role != "candidate":
        reject("ASSESSMENT_ANSWER_NOT_FOUND", "没有可用的本人回答。", 404)
    a = next(iter(_rows(db, Answer, session_id=session.id, message_id=m.id)), None)
    ev = latest(db, session.id, "answer.accepted", messageId=m.id)
    g = db.get(Generation, ev.payload["generationId"]) if ev else None
    rows = _rows(db, BackgroundTask, session_id=session.id, kind="generation", ref_id=g.id) if g else []
    if (a is None or ev is None or g is None or g.trigger_type != "answer" or g.trigger_message_id != m.id
        or g.question_id != m.question_id or g.session_id != session.id or len(rows) != 1
        or ev.payload.get("seq") != m.seq or ev.version != g.version_before
        or m.final_text is None or a.final_text != m.final_text or sha256_text(m.final_text) != m.final_text_sha256
        or a.final_text_sha256 != m.final_text_sha256 or a.question_id != m.question_id or a.main_index != m.main_index
        or a.parent_question_id != m.parent_question_id or a.answer_revision != m.answer_revision
        or a.modality != m.modality or a.confirmation_id != m.confirmation_id):
        reject("ASSESSMENT_ANSWER_AUTHORITY_FAILED", "回答与权威任务或版本不一致。")
    if m.modality == "voice":
        v4 = db.get(TranscriptionConfirmation, m.confirmation_id) if m.confirmation_id else None
        if (not v4 or v4.session_id != session.id or v4.guest_id != session.guest_id
            or v4.question_id != m.question_id or v4.consumed_message_id != m.id
            or v4.final_text_sha256 != m.final_text_sha256 or v4.expires_at <= m.at
            or v4.revoked_at is not None):
            reject("ASSESSMENT_VOICE_CONFIRMATION_FAILED", "语音答复缺少有效的已消费转写确认。")
    sealed = plan(db, session)
    root = next((s for s in sealed.payload["steps"] if s["index"] == m.main_index), None)
    if root is None or (m.parent_question_id if m.follow_up else m.question_id) != root["questionId"]:
        reject("ASSESSMENT_ROOT_MISMATCH", "回答不属于冻结的主问题。")
    d = latest(db, session.id, DELIVERY, rootId=root["rootId"], questionId=m.question_id, turn=ev.payload.get("turn", 0)-1)
    if d is not None and (not valid_receipt(d, session) or d.id >= ev.id or d.version > ev.version-1):
        reject("ASSESSMENT_NOTICE_INVALID", "提示确认与答复的时序或版本不一致。")
    if d is not None and d.version < ev.version-1:
        d = None
    return m, a, g, ev, root, d


def confirm(db, session, message_id, text_hash):
    m, a, g, ev, root, d = answer_link(db, session, message_id)
    if text_hash != m.final_text_sha256:
        reject("ASSESSMENT_ANSWER_CHANGED", "已接受回答的文本版本已改变。")
    if d is None:
        reject("ASSESSMENT_NOTICE_ACK_REQUIRED", "作答前没有确认完整的题目提示。")
    if latest(db, session.id, REVOKE, messageId=m.id):
        reject("ASSESSMENT_ANSWER_REVOKED", "此答复已撤回，不可恢复为正式证据。")
    old = latest(db, session.id, CONFIRM, messageId=m.id)
    if old is not None:
        return old
    return append(db, session, CONFIRM, {**root, "messageId": m.id, "answerId": a.id,
                   "answerRevision": a.answer_revision, "answerSha256": text_hash, "generationId": g.id,
                   "acceptedEventId": ev.id, "deliveryEventId": d.id})


def revoke(db, session, message_id, text_hash):
    m, *_ = answer_link(db, session, message_id)
    if text_hash != m.final_text_sha256 or latest(db, session.id, CONFIRM, messageId=m.id) is None:
        reject("ASSESSMENT_ANSWER_NOT_CONFIRMED", "该回答未有相符的确认。")
    prior = latest(db, session.id, REVOKE, messageId=m.id)
    return prior if prior is not None else append(db, session, REVOKE, {"messageId": m.id, "answerSha256": text_hash})


def close_root(db, session, root_id):
    src = next((s for s in plan(db, session).payload["steps"] if s["rootId"] == root_id), None)
    if src is None or (src["index"] >= session.current_main_index and session.status != "ready_to_end"):
        reject("ASSESSMENT_ROOT_OPEN", "服务端尚未完成这道主问题。")
    step = db.get(SessionStep, root_id)
    if step is None or step.session_id != session.id or step.outcome != "answered":
        reject("ASSESSMENT_ROOT_NOT_ANSWERED", "未回答的题不能标记为完成。")
    ms = _rows(db, Message, session_id=session.id, role="candidate", main_index=src["index"])
    sent = _rows(db, Message, session_id=session.id, role="interviewer", main_index=src["index"])
    if len(ms) != len(sent) or not ms:
        reject("ASSESSMENT_ROOT_GAP", "该题或追问没有完整作答，不能标记为完成。")
    receipt_ids = []
    for m in sorted(ms, key=lambda x:x.seq):
        answer_link(db, session, m.id)
        c = latest(db, session.id, CONFIRM, messageId=m.id)
        if not c or not valid_receipt(c, session) or latest(db, session.id, REVOKE, messageId=m.id):
            reject("ASSESSMENT_ROOT_UNCONFIRMED", "请先确认这道题的全部最终回答。")
        receipt_ids.append(c.id)
    prior = latest(db, session.id, CLOSE, rootId=root_id)
    if prior:
        return prior
    # Explicit own-guest declaration that the disclosed scope was fairly available
    # and that main question and follow-ups are complete. Server also checks the full chain.
    return append(db, session, CLOSE, {**src, "disposition": "CONFIRMED_COMPLETE",
                                       "window": "FAIR_CLOSED", "confirmations": receipt_ids})


def inspect_workbench(db, session):
    p = plan(db, session)
    marks = events(db, session.id, {CONFIRM, REVOKE, CLOSE})
    confirmed = {e.payload["messageId"] for e in marks if e.event_type == CONFIRM}
    revoked = {e.payload["messageId"] for e in marks if e.event_type == REVOKE}
    closed = {e.payload["rootId"] for e in marks if e.event_type == CLOSE}
    answers = _rows(db, Message, session_id=session.id, role="candidate")
    closed_idx = session.current_main_index + int(session.status == "ready_to_end")
    # Read-only navigation hints. Only the explicit POST handlers write evidence.
    # Unanswered/skipped follow-ups cannot be attested as fully answered.
    asked = _rows(db, Message, session_id=session.id, role="interviewer")
    def closeable(root):
        idx = root["index"]
        final_answers = [m for m in answers if m.main_index == idx]
        return (idx < closed_idx and bool(final_answers)
                and sum(m.main_index == idx for m in asked) == len(final_answers)
                and not any(m.id in revoked for m in final_answers))

    return {"allowProvider": p.payload.get("allowProvider") is True,
            "notice": current_notice(db, session), "ended": session.status == "ended",
            "roots": [{**r, "closed": r["rootId"] in closed, "canClose": closeable(r)}
                      for r in p.payload["steps"]],
            "answers": [{"messageId": a.id, "text": a.final_text, "sha256": a.final_text_sha256,
                         "rootIndex": a.main_index, "revoked": a.id in revoked, "confirmed": a.id in confirmed - revoked}
                         for a in sorted(answers, key=lambda x:x.seq)]}

