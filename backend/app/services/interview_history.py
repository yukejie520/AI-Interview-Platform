"""Metadata-only history: the actor is the authenticated cookie owner, never a query parameter."""
import json
from sqlalchemy import text

# Do not select answer, message, snapshot payload, evidence, or model result bodies.
# Aggregate only per-part states/counts; report content is served by its own owner-only route.
_HISTORY = text("""
WITH page AS (
 SELECT id,guest_id,job_id,ended_at,end_reason,answered,report_id,report_status,
        snapshot_id,version,rubric_version
 FROM interview_sessions
 WHERE guest_id=:owner AND status='ended'
 ORDER BY ended_at DESC,id DESC LIMIT :take OFFSET :offset
)
SELECT p.id,p.job_id,p.ended_at,p.end_reason,p.answered,p.report_status,p.rubric_version,
 (SELECT json_extract(e.payload,'$.selectedTypes') FROM session_events e
   WHERE e.session_id=p.id AND e.event_type='practice.plan.v1' ORDER BY e.id DESC LIMIT 1) AS selected,
 (SELECT group_concat(DISTINCT s.question_type) FROM session_steps s
   WHERE s.session_id=p.id) AS planned,
 EXISTS(SELECT 1 FROM session_events e WHERE e.session_id=p.id AND
  ((e.event_type='practice.plan.v1' AND json_extract(e.payload,'$.allowTeaching')=1)
   OR e.event_type='assessment.teaching_consent.v1')) AS authorized,
 EXISTS(SELECT 1 FROM session_events e WHERE e.session_id=p.id AND
  e.event_type='assessment.answer_revoked.v1') AS revoked,
 r.id AS has_report,
 EXISTS(SELECT 1 FROM report_versions v WHERE v.report_id=r.id AND v.snapshot_id=p.snapshot_id
  AND v.version=r.report_version AND v.status='published') AS published,
 EXISTS(SELECT 1 FROM background_tasks t WHERE t.session_id=p.id AND t.ref_id=r.id
  AND t.kind IN ('report','practice_teaching_retry','teaching_retry') AND t.status IN ('pending','running')) AS active,
 json_extract(r.verification_summary,'$.practiceTeachingParts.version') AS part_version,
 CASE WHEN json_extract(r.verification_summary,'$.practiceTeachingParts.version')='r14-axis-map-v1'
  THEN json_extract(r.verification_summary,'$.practiceTeachingParts.slots.dimensions.history') END AS axes_receipts,
 json_extract(r.verification_summary,'$.practiceTeachingParts.packet') AS packet_binding,
 json_extract(r.verification_summary,'$.practiceTeachingParts.done') AS done,
 (SELECT count(*) FROM json_each(r.verification_summary,'$.practiceTeachingParts.slots') d
  WHERE d.key!='dimensions') AS n_questions,
 (SELECT count(*) FROM json_each(r.verification_summary,'$.practiceTeachingParts.slots') d
  WHERE d.key!='dimensions' AND json_extract(d.value,'$.state')='ready') AS n_ready,
 CASE WHEN json_extract(r.verification_summary,'$.practiceTeachingParts.slots.dimensions.state')='ready'
  THEN json_array_length(r.verification_summary,'$.practiceTeachingParts.slots.dimensions.value.dimensions') ELSE 0 END AS n_axes,
 json_extract(r.verification_summary,'$.teachingFeedback.status') AS old_status,
 json_array_length(r.verification_summary,'$.teachingFeedback.result.questions') AS old_q,
 json_array_length(r.verification_summary,'$.teachingFeedback.result.dimensions') AS old_axes
FROM page p LEFT JOIN reports r ON r.id=p.report_id AND r.session_id=p.id
 AND r.snapshot_id=p.snapshot_id AND r.session_version=p.version
ORDER BY p.ended_at DESC,p.id DESC
""")

def _teaching(r):
    if not r.authorized:
        return "not_requested"
    if not r.answered or r.revoked or not r.has_report:
        return "unavailable"
    from .practice_score_map import STORAGE_VERSION, read_history
    if r.part_version in ("r12-parts-v1", STORAGE_VERSION):
        n_axes = r.n_axes
        if r.part_version == STORAGE_VERSION:
            # R14 stores only scores and bound issue receipts in the axis history.
            try:
                receipts = json.loads(r.axes_receipts) if r.axes_receipts else []
                accepted = read_history({"history": receipts}, r.packet_binding)
                n_axes = len(accepted) if accepted is not None else 0
            except (ValueError,TypeError):
                n_axes = 0
        if r.done and r.n_questions and r.n_ready == r.n_questions and n_axes == 5:
            return "ready"
        if r.n_ready or n_axes:
            return "partial"
    elif r.old_status == "ready" and r.old_q:
        return "ready" if r.old_q >= r.answered and r.old_axes == 5 else "partial"
    return "pending" if r.active else "unavailable"


def list_finished(db, owner, limit, offset):
    rows = db.execute(_HISTORY, {"owner": owner, "take": limit + 1, "offset": offset}).all()
    more = len(rows) > limit
    items = []
    for r in rows[:limit]:
        try:
            selected = json.loads(r.selected) if r.selected else []
        except (TypeError, ValueError):
            selected = []
        raw = selected if isinstance(selected,list) and selected else (r.planned or "").split(",")
        types = [t for t in ("technical","project","scenario","behavior") if t in raw]
        formal = r.report_status
        if r.revoked or (formal == "ready" and not r.published):
            formal = "insufficient_data"
        elif formal in ("verifying","generating"):
            formal = "pending"
        if formal not in ("ready","pending","failed","review_required","insufficient_data"):
            formal = None
        # General practice never publishes a formal frozen score, including while
        # its teaching job temporarily reuses the report task's pending state.
        if r.rubric_version == "practice-model-v1":
            formal = None
        items.append({"sessionId":r.id, "jobId":r.job_id, "questionTypes":types,
                      "endedAt":r.ended_at, "endedEarly":{"user":True,"completed":False}.get(r.end_reason),
                      "teachingStatus":_teaching(r), "formalReportStatus":formal})
    return {"items":items, "hasMore":more, "nextOffset":offset+limit if more else None}
