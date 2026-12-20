"""Offline A2 acceptance. All people, messages and receipts here are synthetic."""
import os
import unittest
from dataclasses import replace
from hashlib import sha256
from unittest.mock import Mock

from agent.assessment.frozen_rubric import VERSION, load_frozen_rubric
from agent.assessment.opportunity_index import (
    Task, Turn as PlannedTurn, Route, PathStatement, Delivery as Receipt, Window, Revision, Confirmation, Fixture,
    Event, replay_fixture, inspect_current_port, GAPS,
)
from agent.contracts import GenerationRef
from agent.ports import (
    AgentPorts, ContextRequest, ContextPort, HistoryMessage, InterviewContext, Origin,
    PortError, Failure,
)


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


T = Task("session-a", "assessment-task", "java-backend", "sealed-snapshot", VERSION)
R = "main-instance"
Q = "JAVA_001"
A = "JAVA_001-01"
TEXT = "不等于总是成立🙂\r\n同一句，同一句。"


P = "请解释你在这一题中的具体判断依据。"  # Synthetic notice, not an official test-bank edit.
C = "不论用了哪种机制，请说明可以复查的验证步骤。"


def Delivery(ids, status, prompt=None):
    return Receipt(ids, status, (C if ids == ("JAVA_025-06",) else P) if prompt is None else prompt)


def Turn(root, turn, q, ref, prompt=None, ids=None):
    if ids is None:
        ids = ("JAVA_025-06",) if q == "JAVA_025" else (() if q == "JAVA_099" else (q + "-01",))
    return PlannedTurn(root, turn, q, ref, (C if q == "JAVA_025" else P) if prompt is None else prompt, ids)


def submit(d="ev1", aid="answer1", v=1, text=TEXT, prev=None):
    return Revision(d, aid, v, text, digest(text), prev)


def confirm(r, cid="c1", status="CONFIRMED"):
    return Confirmation(r.delivery_id, r.answer_id, r.version, r.text_hash, cid, status)


def event(i, payload, root=R, turn=R, task=T):
    return Event(task, root, turn, i, i * 100, "ev" + str(i), payload)


def sample(events, q=Q, task=T, turns=None, through=None):
    return Fixture(task, "plan/header", (Turn(R, R, q, "plan/main"),) if turns is None else turns,
                   max((e.seq for e in events), default=0) if through is None else through,
                   tuple(events))


def normal(q=Q, atom=A, task=T):
    r = submit()
    records = [Delivery((atom,), "DELIVERED"), r, confirm(r), Window("ev1", "FAIR_CLOSED")]
    return sample([event(i, x, task=task) for i, x in enumerate(records, 1)], q, task)


class FixtureReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rubric = load_frozen_rubric(os.environ["ZHIMIAN_FROZEN_RUBRIC_ZIP"], version=VERSION)

    def index(self, f):
        return replay_fixture(self.rubric, f)

    def row(self, f, atom=A, root=R):
        result = self.index(f)
        self.assertEqual(result.status, "FIXTURE_ONLY", result.reason)
        self.assertTrue(result.fixture_only)
        return result.rows[root, atom]

    def fails(self, f, why):
        result = self.index(f)
        self.assertEqual((result.status, result.reason), ("FAILED", why))
        self.assertFalse(result.rows)
        self.assertFalse(result.receipts)

    def test_normal_two_roles_complete_binding(self):
        for q, atom, job in ((Q, A, "java-backend"), ("WEB_001", "WEB_001-01", "web-frontend")):
            with self.subTest(job=job):
                f = normal(q, atom, replace(T, job_id=job))
                row = self.row(f, atom)
                self.assertEqual(row.status, "OPPORTUNITY")
                self.assertEqual(len(row.active_answers), 1)
                b = row.active_answers[0]
                self.assertEqual((b.delivery_id, b.answer_id, b.answer_version, b.answer_text_hash,
                                  b.confirmation_id), ("ev1", "answer1", 1, digest(TEXT), "c1"))
                self.assertEqual(set(row.references), {"plan/header", "plan/main", "ev1", "ev2", "ev3", "ev4"})
                ix = self.index(f)
                self.assertEqual(ix.receipts[1].event_timestamp, 200)
                self.assertNotIn(TEXT, repr(ix))
                with self.assertRaises(TypeError):
                    ix.rows[R, atom] = None

    def test_never_asked_generated_or_send_failed(self):
        for events in ([], [event(1, Delivery((A,), "GENERATED"))],
                       [event(1, Delivery((A,), "FAILED"))]):
            with self.subTest(events=events):
                self.assertEqual(self.row(sample(events)).status, "NOT_OBSERVED")

    def test_submit_without_confirmation_not_observed(self):
        f = sample([event(1, Delivery((A,), "DELIVERED")), event(2, submit()),
                    event(3, Window("ev1", "FAIR_CLOSED"))])
        self.assertEqual(self.row(f).status, "NOT_OBSERVED")
        self.assertFalse(self.row(f).active_answers)

    def test_window_not_granted_unresolved_and_missing(self):
        f = normal()
        for state, expected in (("NOT_GRANTED", "NOT_OBSERVED"), ("UNRESOLVED", "INSUFFICIENT")):
            with self.subTest(state=state):
                other = replace(f, events=(*f.events[:3], event(4, Window("ev1", state))))
                self.assertEqual(self.row(other).status, expected)
        self.fails(sample(f.events[:3]), "missing_window_disposition")

    def test_delivered_window_status_precedes_missing_or_invalid_confirmation(self):
        r = submit()
        answers = (
            ("no_answer", ()),
            ("accepted_unconfirmed", (r,)),
            ("confirmed", (r, confirm(r))),
            ("revoked", (r, confirm(r), confirm(r, status="REVOKED"))),
        )
        for label, replies in answers:
            for status in ("UNRESOLVED", "NOT_GRANTED", "FAIR_CLOSED"):
                with self.subTest(answer=label, window=status):
                    records = (Delivery((A,), "DELIVERED"), *replies, Window("ev1", status))
                    f = sample([event(i, x) for i, x in enumerate(records, 1)])
                    row = self.row(f)
                    expected = "INSUFFICIENT" if status == "UNRESOLVED" else (
                        "OPPORTUNITY" if status == "FAIR_CLOSED" and label == "confirmed"
                        else "NOT_OBSERVED"
                    )
                    self.assertEqual(row.status, expected)
                    self.assertEqual(len(row.active_answers), int(expected == "OPPORTUNITY"))
                    self.assertIn("ev" + str(len(records)), row.references)
                    if status == "UNRESOLVED":
                        self.assertEqual(row.reason, "window_disposition_unverified")

    def test_unresolved_followup_without_answer_keeps_shared_indicator_insufficient(self):
        f = normal()
        turns = (*f.turns, Turn(R, "follow", Q, "plan/f"))
        records = (*f.events, event(5, Delivery((A,), "DELIVERED"), turn="follow"),
                   event(6, Window("ev5", "UNRESOLVED"), turn="follow"))
        row = self.row(sample(records, turns=turns))
        self.assertEqual((row.status, row.reason, row.active_answers),
                         ("INSUFFICIENT", "window_disposition_unverified", ()))

    def test_newer_accepted_revision_supersedes_old_confirmation(self):
        old, new = submit(), submit(v=2, prev=1, text="更正后的回答")
        evs = [event(1, Delivery((A,), "DELIVERED")), event(2, old), event(3, confirm(old)),
               event(4, new), event(5, confirm(new, "c2")), event(6, Window("ev1", "FAIR_CLOSED"))]
        result = self.index(sample(evs))
        self.assertEqual(result.superseded_by[("ev1", "answer1", 1)], 2)
        b, = self.row(sample(evs)).active_answers
        self.assertEqual((b.answer_version, b.answer_text_hash, b.confirmation_id), (2, digest(new.text), "c2"))
        self.assertEqual(self.row(sample([*evs[:4], event(5, Window("ev1", "FAIR_CLOSED"))])).status,
                         "NOT_OBSERVED")

    def test_unaccepted_draft_does_not_supersede_confirmed_revision(self):
        f = normal()
        # An authored edit is not an accepted replacement or evidence.
        draft = replace(submit(v=2, prev=1, text="草稿"), status="DRAFT")
        other = sample([*f.events[:3], event(4, draft), event(5, Window("ev1", "FAIR_CLOSED"))])
        self.assertEqual(self.row(other).active_answers[0].answer_version, 1)
        self.assertFalse(self.index(other).superseded_by)

    def test_followup_does_not_create_a_root_delivery(self):
        f = normal()
        both = (*f.turns, Turn(R, "follow", Q, "plan/f"))
        self.fails(sample([event(1, Delivery((A,), "DELIVERED"), turn="follow")], turns=both),
                   "followup_before_main_delivery")
        self.fails(sample([event(1, Delivery((A,), "FAILED")), event(2, submit())]),
                   "missing_or_wrong_delivery")

    def test_old_arrivals_never_restore_old_head(self):
        old, new = submit(), submit(v=2, prev=1, text="新")
        xs = [Delivery((A,), "DELIVERED"), old, new, confirm(new), Window("ev1", "FAIR_CLOSED"),
              replace(old, status="LATE_REJECTED"), old]
        f = sample([event(i, x) for i, x in enumerate(xs, 1)])
        self.assertEqual(self.row(f).active_answers[0].answer_version, 2)
        self.fails(sample([*f.events, event(8, confirm(old, "old-confirm"))]), "stale_or_conflicting_confirmation")
        # Transport arrival order is not canonical sequence.
        self.assertEqual(self.index(f), self.index(replace(f, events=tuple(reversed(f.events)))))

    def test_repeated_submissions_and_conflicting_duplicates(self):
        f = normal()
        same = replace(f, events=f.events + (f.events[1], f.events[2]))
        self.assertEqual(self.index(same), self.index(f))
        equivalent = sample([*f.events, event(5, submit())])
        self.assertEqual(len(self.row(equivalent).active_answers), 1)
        self.fails(replace(f, events=f.events + (replace(f.events[0], event_timestamp=123),)),
                   "conflicting_duplicate")
        self.fails(sample([*f.events, event(5, submit(text="不同"))]), "contradictory_revision")

    def test_revocation_invalidates_previously_confirmed_answer(self):
        f = normal()
        rev = event(5, confirm(submit(), status="REVOKED"))
        self.assertFalse(self.row(sample([*f.events, rev])).active_answers)
        self.assertEqual(self.row(sample([*f.events, rev])).reason, "confirmation_missing_or_revoked")
        self.fails(sample([*f.events, rev, event(6, confirm(submit()))]), "stale_or_conflicting_confirmation")

    def test_main_followup_share_one_root_atom_not_two_slots(self):
        f = normal()
        turns = (*f.turns, Turn(R, "follow", Q, "plan/f"))
        rr = submit("ev5", "answer2", text="补充")
        extra = (Delivery((A,), "DELIVERED"), rr, confirm(rr, "c2"), Window("ev5", "FAIR_CLOSED"))
        s = sample([*f.events, *(event(i, x, turn="follow") for i, x in enumerate(extra, 5))], turns=turns)
        self.assertEqual([b.answer_id for b in self.row(s).active_answers], ["answer1", "answer2"])
        self.assertEqual(sum(key == (R, A) for key in self.index(s).rows), 1)

    def test_distinct_roots_are_not_pooled_even_for_identical_bank_question(self):
        f = normal()
        turns = (*f.turns, Turn("other", "other", Q, "plan/other"))
        s = replace(f, turns=turns)
        self.assertEqual(self.row(s, root="other").status, "NOT_OBSERVED")
        self.assertEqual(self.row(s).status, "OPPORTUNITY")
        foreign = event(5, confirm(submit()), root="other", turn="other")
        self.fails(sample([*f.events, foreign], turns=turns), "missing_or_wrong_delivery")
        self.fails(sample([*f.events, event(5, Delivery((A,), "DELIVERED"), "other", "other"),
                           event(6, submit("ev5", text="伪重复"), "other", "other")], turns=turns),
                   "answer_identity_conflict")

    def test_cross_scope_and_wrong_question(self):
        f = normal()
        for edited in (replace(T, interview_id="another"), replace(T, task_id="another"),
                       replace(T, snapshot="another"), replace(T, job_id="web-frontend")):
            self.fails(replace(f, events=(replace(f.events[0], task=edited), *f.events[1:])),
                       "cross_scope_or_wrong_question")
        self.fails(replace(f, events=(replace(f.events[0], turn="past-question"), *f.events[1:])),
                   "cross_scope_or_wrong_question")
        self.fails(sample([event(1, Delivery(("WEB_001-01",), "GENERATED"))]), "unexpected_or_retired_indicator")
        self.fails(replace(f, task=replace(T, rubric_version="v1.2")), "invalid_task_or_version")

    def test_bad_hash_and_absent_or_broken_records(self):
        f = normal()
        self.fails(replace(f, events=(f.events[0], *f.events[2:])), "missing_authority_record")
        self.fails(sample([event(1, submit())]), "missing_or_wrong_delivery")
        self.fails(sample([f.events[0], event(2, replace(submit(), text=TEXT.strip("。")))]),
                   "answer_hash_mismatch")
        self.fails(sample([f.events[0], event(2, submit(v=3, prev=2))]), "unknown_first_revision")
        self.fails(sample([*f.events[:2], event(3, replace(confirm(submit()), text_hash="bogus"))]),
                   "confirmation_not_bound_to_revision")
        self.fails(sample([*f.events, event(5, submit(v=2, prev=1, text="太迟"))]), "accepted_after_window_closed")

    def test_pending_branch_only_independently_delivered_communication(self):
        f = normal("JAVA_025", "JAVA_025-06")
        self.assertEqual(self.row(f, "JAVA_025-06").status, "OPPORTUNITY")
        self.assertEqual(self.row(f, "JAVA_025-07").reason, "branch_not_confirmed")
        self.assertEqual(self.row(f, "JAVA_025-01").status, "NOT_OBSERVED")
        self.assertEqual(len(dict(self.index(f).reserved_by_root)[R]), 4)

    def test_confirmed_branches_are_disjoint_and_traceable(self):
        menu = self.rubric.questions["JAVA_025"]["activation"]
        for path, other in (("LOCK", "NONLOCK"), ("NONLOCK", "LOCK")):
            with self.subTest(path=path):
                branch = menu["branches"][path]
                d = Delivery(menu["common"] + branch["ids"], "DELIVERED", branch["prompt"])
                r = submit("ev3")
                xs = (PathStatement("混合方案，本人已说明主保护边界", path), Route("ev1", path, "APPROVED"),
                      d, r, confirm(r), Window("ev3", "FAIR_CLOSED"))
                f = sample([event(i, x) for i, x in enumerate(xs, 1)], q="JAVA_025",
                           turns=(Turn(R, R, "JAVA_025", "plan/main", branch["prompt"], d.indicator_ids),))
                row = self.row(f, branch["ids"][0])
                self.assertEqual(row.status, "OPPORTUNITY")
                self.assertTrue({"ev1", "ev2", "ev3"} <= set(row.references))
                self.assertEqual(self.row(f, menu["branches"][other]["ids"][0]).status, "NOT_APPLICABLE")
                self.assertEqual(self.row(f, "JAVA_025-04").reason, "retired_alias")

    def test_branch_conflict_order_and_incomplete_prompt(self):
        first = event(1, PathStatement("选择已确认", "LOCK"))
        freeze = event(2, Route("ev1", "LOCK", "APPROVED"))
        def route_fail(events, reason):
            planned = Turn(R, R, "JAVA_025", "plan/main", P, ("JAVA_025-07",))
            self.fails(sample(events, q="JAVA_025", turns=(planned,)), reason)
        route_fail([first, event(2, Route("ev1", "NONLOCK", "APPROVED"))], "invalid_or_conflicting_route")
        route_fail([first, freeze, event(3, Route("ev1", "LOCK", "APPROVED"))], "invalid_or_conflicting_route")
        route_fail([event(1, Delivery(("JAVA_025-07",), "DELIVERED"))], "branch_delivery_before_or_against_lock")
        route_fail([first, freeze, event(3, Delivery(("JAVA_025-11",), "DELIVERED"))],
                   "branch_delivery_before_or_against_lock")
        route_fail([first, freeze, event(3, Delivery(("JAVA_025-07",), "DELIVERED"))], "missing_full_branch_notice")

    def test_no_independent_common_notice_no_pending_communication_slot(self):
        f = normal("JAVA_025", "JAVA_025-06")
        wrong = "先说一下你用了什么技术。"
        receipt = replace(f.events[0], payload=Delivery(("JAVA_025-06",), "DELIVERED", wrong))
        self.fails(replace(f, events=(receipt, *f.events[1:])), "delivery_does_not_match_frozen_notice")
        # Even a matching but unrelated plan+delivery may not stand in for EX17's separate C notice.
        self.fails(replace(f, turns=(Turn(R, R, "JAVA_025", "plan/main", wrong),),
                           events=(receipt, *f.events[1:])), "missing_separate_common_notice")
        self.fails(replace(f, turns=(Turn(R, R, "JAVA_025", "plan/main", C, ("JAVA_025-01",)),)),
                   "delivery_does_not_match_frozen_notice")

    def test_no_opportunity_ever_becomes_omitted_or_score(self):
        for f in (normal(), sample([]), normal("JAVA_025", "JAVA_025-06")):
            ix = self.index(f)
            self.assertFalse(any(v.status in {"MET", "PARTIAL", "INCORRECT", "OMITTED"} for v in ix.rows.values()))
            self.assertFalse(hasattr(ix, "score"))
            self.assertFalse(hasattr(ix, "publish"))

    def test_unsupported_root_produces_no_atoms(self):
        ix = self.index(sample([], q="JAVA_099"))
        self.assertEqual(ix.unsupported_roots, (R,))
        self.assertFalse(ix.rows)


class ExistingPortBoundary(unittest.TestCase):
    def setUp(self):
        self.origin = Origin.TEST_DOUBLE
        self.read = Mock(spec_set=ContextPort, origin=self.origin)
        self.unused = Mock()
        self.ports = AgentPorts(origin=self.origin, context=self.read, llm=self.unused,
                                knowledge=self.unused, questions=self.unused)
        self.req = ContextRequest(GenerationRef("session", 1, 1, "turn1", "java-backend", "generation"), 1)
        self.msg = HistoryMessage(session_id="session", job_id="java-backend", message_id="m1",
                                  seq=1, role="candidate", text="私密测试语句", at=412, question_id="turn1")
        self.ctx = InterviewContext(origin=self.origin, scope=self.req, history=(self.msg,), summary="",
                                    main_index=0, follow_ups_used=0, remaining_ms=100,
                                    question_bank_version="bank-1", rubric_version=VERSION)
        self.read.read_context.return_value = self.ctx

    def test_context_records_are_only_locators_even_with_service_label(self):
        for origin in (self.origin, Origin.SERVICE):
            self.read.origin = origin  # Still a synthetic provider, not real service evidence.
            self.read.read_context.return_value = replace(self.ctx, origin=origin)
            result = inspect_current_port(replace(self.ports, origin=origin), self.req)
            self.assertEqual((result.status, result.reason, result.origin), ("BLOCKED", GAPS, origin))
            self.assertEqual((result.source_scope, result.bank_version, result.rubric_version),
                             (self.req, "bank-1", VERSION))
            self.assertEqual(result.messages[0].message_id, self.msg.message_id)
            self.assertNotIn(self.msg.text, repr(result))
            self.assertFalse(hasattr(result, "rows"))
            self.assertFalse(self.unused.mock_calls)

    def test_timeout_access_denied_and_unavailable_do_not_become_omission(self):
        for exc, why in ((TimeoutError(), "timeout"), (PortError(Failure.ACCESS_DENIED), "access_denied"),
                         (RuntimeError("sensitive text"), "source_unavailable")):
            self.read.read_context.side_effect = exc
            out = inspect_current_port(self.ports, self.req)
            self.assertEqual((out.status, out.reason, out.messages), ("FAILED", (why,), ()))

    def test_wrong_session_or_unconfirmed_version_fails(self):
        self.read.read_context.return_value = replace(self.ctx, history=(replace(self.msg, session_id="other"),))
        self.assertEqual(inspect_current_port(self.ports, self.req).reason, ("scope_mismatch",))
        self.read.read_context.return_value = replace(self.ctx, rubric_version="legacy")
        self.assertEqual(inspect_current_port(self.ports, self.req).reason, ("unconfirmed_rubric_version",))
