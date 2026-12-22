"""Bind coaching for bank practice to ordinary transaction facts, not frozen-assessment receipts."""
from ..ids import now_ms, sha256_json, sha256_text
from ..models import (Answer, BackgroundTask, Generation, Guest, Message, SessionEvent,
                      SessionStep, TranscriptionConfirmation)
from . import practice
from .assessment_receipts import REVOKE, _rows, latest
from .question_bank import get_question


def _require(condition):
    if not condition:
        raise ValueError("practice authority mismatch")


def capture(db, s, snap, report, task):
    from .teaching_feedback import empty
    plan = practice.plan(db, s)
    owner = db.get(Guest, s.guest_id)
    if (not owner or owner.revoked_at is not None or owner.expires_at <= now_ms()
        or plan.payload.get("allowTeaching") is not True or plan.payload.get("allowProvider") is not True):
        return empty("NOT_AUTHORIZED")
    if latest(db, s.id, REVOKE):
        return empty("AUTHORITY_CHANGED")
    _require(s.status == "ended" and s.report_id == report.id and report.published_at is None
             and s.snapshot_id == snap.id == report.snapshot_id and task.ref_id == report.id
             and task.kind == "report" and task.max_attempts == 1
             and report.session_id == task.session_id == snap.session_id == s.id
             and snap.rubric_version == report.rubric_version == s.rubric_version == practice.VERSION
             and snap.question_bank_version == report.question_bank_version == s.question_bank_version == plan.payload["bankVersion"]
             and snap.session_version == report.session_version == s.version and snap.through_seq == s.last_seq
             and sha256_json(snap.payload) == snap.snapshot_hash)
    closed = latest(db, s.id, "session.ended")
    _require(closed and closed.version == s.version and closed.payload["snapshotId"] == snap.id
             and closed.payload["reportId"] == report.id and closed.payload["sessionId"] == s.id)
    header = snap.payload["session"]
    _require((header["id"], header["jobId"], header["status"], header["sessionVersion"], header["throughSeq"],
              header["questionBankVersion"], header["rubricVersion"]) ==
             (s.id, s.job_id, "ended", s.version, s.last_seq, s.question_bank_version, practice.VERSION))
    steps = sorted(_rows(db, SessionStep, session_id=s.id), key=lambda step: step.index)
    _require(plan.payload["steps"] == [
        {"rootId": step.id, "index": step.index, "questionId": step.question_id, "questionType": step.question_type}
        for step in steps])
    snapshots = {a["messageId"]: a for a in snap.payload["answers"]}
    msgs = {m["messageId"]: m for m in snap.payload["messages"]}
    refs = {row["id"]: row for row in snap.payload["questions"]}
    records = _rows(db, SessionEvent, session_id=s.id, event_type=practice.CONFIRM)
    seen, questions = set(), []
    for receipt in records:
        p = receipt.payload
        mid = p["messageId"]
        _require(practice.valid(receipt, s) and plan.id == p["planId"] and plan.id < receipt.id < closed.id
                 and receipt.version < closed.version and mid not in seen)
        seen.add(mid)
        m = db.get(Message, mid)
        a = db.get(Answer, p["answerId"])
        g = db.get(Generation, p["generationId"])
        accepted = db.get(SessionEvent, p["acceptedEventId"])
        prompt = db.get(Message, p["promptMessageId"])
        step = db.get(SessionStep, p["rootId"])
        _require(all((m, a, g, accepted, prompt, step)) and step in steps
                 and accepted.event_type == "answer.accepted" and plan.id < accepted.id < receipt.id
                 and accepted.version == receipt.version == g.version_before
                 and accepted.payload["sessionId"] == m.session_id == a.session_id == g.session_id ==
                 accepted.session_id == prompt.session_id == step.session_id == s.id
                 and accepted.payload["seq"] == m.seq == prompt.seq + 1
                 and accepted.payload["messageId"] == g.trigger_message_id == a.message_id == mid
                 and accepted.payload["generationId"] == g.id and g.trigger_type == "answer"
                 and len(_rows(db, BackgroundTask, kind="generation", session_id=s.id, ref_id=g.id)) == 1
                 and m.role == "candidate" and prompt.role == "interviewer"
                 and m.question_id == p["questionId"] == a.question_id == g.question_id == prompt.question_id
                 and m.main_index == a.main_index == prompt.main_index == step.index
                 and m.follow_up == prompt.follow_up and m.parent_question_id == prompt.parent_question_id == a.parent_question_id
                 and (m.parent_question_id if m.follow_up else m.question_id) == step.question_id
                 and m.modality in ("text", "voice") and m.modality == a.modality and m.confirmation_id == a.confirmation_id
                 and isinstance(m.final_text, str) and m.final_text == a.final_text and m.final_text.strip()
                 and sha256_text(m.final_text) == m.final_text_sha256 == a.final_text_sha256 == p["answerSha256"]
                 and m.answer_revision == a.answer_revision == p["answerRevision"])
        if m.modality == "voice":
            v = db.get(TranscriptionConfirmation, m.confirmation_id) if m.confirmation_id else None
            _require(v and v.session_id == s.id and v.guest_id == s.guest_id and v.question_id == m.question_id
                     and v.consumed_message_id == mid and v.final_text_sha256 == m.final_text_sha256
                     and v.expires_at > m.at and v.revoked_at is None)
        q = get_question(db, step.question_id, s.question_bank_version)
        ref = refs[step.question_id]
        _require(q and q.job_id == s.job_id and q.question_type == step.question_type == ref["questionType"]
                 and q.question == ref["question"] and q.reference_answer == ref["referenceAnswer"]
                 and (m.follow_up or prompt.text == q.question))
        if prompt.seq != 1:
            issued = db.get(Generation, prompt.generation_id) if prompt.generation_id else None
            completed = latest(db, s.id, "reply.completed", messageId=prompt.id)
            _require(issued and completed and issued.session_id == s.id and issued.result_message_id == prompt.id
                     and issued.status == "completed" and issued.decision == ("follow_up" if m.follow_up else "next_question")
                     and completed.payload["generationId"] == issued.id and completed.payload["seq"] == prompt.seq
                     and completed.version == issued.committed_version and completed.id < accepted.id)
        else:
            _require(step.index == 0 and not prompt.follow_up and prompt.generation_id is None)
        for row, expected in [
            (msgs[prompt.id], {"role": prompt.role, "seq": prompt.seq, "text": prompt.text, "mainIndex": step.index,
                              "questionId": prompt.question_id, "followUp": prompt.follow_up, "generationId": prompt.generation_id}),
            (msgs[mid], {"role": m.role, "seq": m.seq, "text": m.final_text, "finalTextSha256": m.final_text_sha256,
                         "mainIndex": step.index, "questionId": m.question_id, "followUp": m.follow_up,
                         "modality": m.modality, "parentQuestionId": m.parent_question_id, "answerRevision": m.answer_revision}),
            (snapshots[mid], {"answerId": a.id, "finalText": a.final_text, "finalTextSha256": a.final_text_sha256,
                              "answerRevision": a.answer_revision, "questionId": a.question_id, "mainIndex": a.main_index,
                              "modality": a.modality, "parentQuestionId": a.parent_question_id})]:
            _require(all(row[key] == value for key, value in expected.items()))
        questions.append({"messageId": mid, "questionId": m.question_id, "question": prompt.text, "answer": m.final_text,
                          "referenceContext": (q.reference_answer or "")[:1800], "seq": m.seq,
                          "answerDigest": m.final_text_sha256, "confirmationId": receipt.id})
    if not questions:
        return empty("NO_CONFIRMED_ANSWERS")
    _require(len(questions) <= 15)
    return {"sessionId": s.id, "jobId": s.job_id, "taskId": task.id, "snapshotHash": snap.snapshot_hash,
            "rubricVersion": practice.VERSION, "consentId": plan.id, "questions": sorted(questions, key=lambda x: x["seq"])}
