"""合成 I1/I3、模型和独立审核样例。只检查待提交结果，不模拟服务端事务成功。"""

import json
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock

import test_context_manager as a03
from test_decision import advance, follow, knowledge

from agent.contracts import CandidateTransition, Decision, End, OrchestratorDecision, Rejected, Status
from agent.guard import ReviewReply, ReviewTrace, SemanticVerifier, Verdict, claim_digest
from agent.llm_adapter import LLMAdapter
from agent.orchestrator import (
    AgentOrchestrator, ReviewSnapshot, ReviewSource, SubmissionReviewer, _project,
)
from agent.ports import Failure, KnowledgePort, LLMPort, Origin, PortError, RawModelResponse
from agent.prompt_manager import PromptManager
from agent.question_strategy import InterviewPlan
from agent.state_machine import propose


def reviewed_example(claim):
    # 手工标注的两条完整样例，其他输入均不作确定判断。
    verdict = Verdict.INSUFFICIENT
    if claim.answer == "我没有负责上线，只参与测试":
        if claim.proposed_text == "你如何验证结果？":
            verdict = Verdict.SUPPORTED
        elif claim.proposed_text == "你如何独立上线？":
            verdict = Verdict.CONTRADICTED
    return ReviewReply(a03.DOUBLE, claim.claim_id, verdict)


class Run:
    def __init__(self, case, *, last=False, **options):
        f = self.f = a03.ContextManagerTests()
        f.setUp()
        case.addCleanup(f.tearDown)
        f.prepare(**{"text": "我没有负责上线，只参与测试", **options})
        self.task = f.task
        categories = ("项目经历深挖题",) * (f.context.main_index + 1)
        if not last:
            categories += ("场景题",)
        policy = replace(f.snapshot.policy, main_question_count=len(categories))
        self.snapshot = replace(f.snapshot, policy=policy)
        self.plan = InterviewPlan(f.entry.bank, "r3", categories, "kb-1")
        self.next = replace(f.entry, question_id="second", text="如何排查超时？", category="场景题")
        self.bank(f.entry, self.next)
        self.llm = Mock(spec_set=LLMPort, origin=a03.DOUBLE)
        self.search = Mock(spec_set=KnowledgePort, origin=a03.DOUBLE)
        self.search.search.return_value = knowledge()
        self.verifier = Mock(spec_set=SemanticVerifier, origin=a03.DOUBLE)
        self.verifier.review.side_effect = reviewed_example
        ports = replace(f.ports, llm=self.llm, knowledge=self.search)
        self.adapter = LLMAdapter(ports=ports, prompts=PromptManager(origin=a03.DOUBLE),
                                  max_response_chars=6000, max_depth=8)
        self.agent = AgentOrchestrator(adapter=self.adapter, context_budget=a03.LARGE,
                                       request_budget=a03.LARGE, timeout_ms=400, verifier=self.verifier)
        self.payload = follow(messageId=self.task.answer.message_id) if self.task.answer else None
        self.llm.generate.side_effect = lambda req: RawModelResponse(
            origin=a03.DOUBLE, call=req.call, model_id="fixture", elapsed_ms=7,
            raw_text=json.dumps(self.payload),
        )

    def bank(self, *entries):
        port = self.f.bank.read_bank
        port.return_value = replace(port.return_value, items=entries)

    def run(self, **options):
        params = dict(plan=self.plan, call_id="call", follow_up_id="dynamic")
        return self.agent.run(self.snapshot, self.task, **(params | options))


class OrchestratorTests(unittest.TestCase):
    def test_old_review_cannot_project_new_text_or_keep_old_transition(self):
        r = Run(self)
        issued = r.run()
        changed = replace(issued.transition.projected.current, text="你如何独立上线？")
        action = OrchestratorDecision(r.task.scope.ref, Decision.FOLLOW_UP, changed, ("测试",))
        rejected = _project(r.snapshot, issued, action)
        self.assertIsNone(rejected.transition)
        self.assertIsNone(rejected.decision)
        self.assertEqual(rejected.reason, "verification_binding_mismatch")

    def test_both_jobs_from_accepted_answer_to_pending_follow_up(self):
        for job in (a03.JAVA, a03.WEB):
            with self.subTest(job=job):
                r = Run(self, job=job, voice=job == a03.WEB)
                out = r.run()
                self.assertIs(out.origin, Origin.TEST_DOUBLE)
                self.assertIs(out.decision, Decision.FOLLOW_UP)
                self.assertIsInstance(out.transition, CandidateTransition)
                self.assertTrue(out.verification.supported)
                self.assertIsNone(out.fallback)
                state = out.transition.projected
                self.assertEqual(state.current, a03.Question("dynamic", job, 0, "你如何验证结果？", "q"))
                self.assertEqual((state.status, state.follow_ups_used), (Status.AWAITING_ANSWER, 1))
                self.assertEqual(r.snapshot.state.status, Status.GENERATING)
                self.assertEqual(r.snapshot.state.follow_ups_used, 0)
                r.llm.generate.assert_called_once()
                r.verifier.review.assert_called_once()
                self.assertEqual(out.record.call.job_id, job)

    def test_skip_ignores_search_and_never_analyzes(self):
        r = Run(self, skip=True)
        out = r.run(search=knowledge().request, call_id=None)
        self.assertIs(out.decision, Decision.NEXT_QUESTION)
        self.assertEqual(out.transition.projected.current.text, r.next.text)
        self.assertEqual(out.transition.projected.answered, 0)
        self.assertIsNone(out.evidence)
        r.llm.generate.assert_not_called()
        r.search.search.assert_not_called()
        r.verifier.review.assert_not_called()

    def test_exhausted_task_budget_takes_approved_next_question(self):
        r = Run(self)
        r.task = replace(r.task, max_follow_ups=0)
        r.payload = advance()
        out = r.run()
        self.assertIs(out.decision, Decision.NEXT_QUESTION)
        self.assertEqual(out.transition.projected.current.question_id, "second")
        self.assertIsNone(out.fallback)
        r.verifier.review.assert_not_called()

    def test_nested_follow_up_refused_even_if_verifier_would_support(self):
        r = Run(self, follow=True)
        out = r.run()
        self.assertEqual(out.reason, "action_not_allowed")
        self.assertIs(out.transition.projected.status, Status.GENERATION_FAILED)
        r.verifier.review.assert_not_called()

    def test_last_main_is_ready_not_ended(self):
        r = Run(self, last=True)
        r.payload = advance()
        r.bank(r.f.entry)
        out = r.run()
        self.assertIs(out.decision, Decision.READY_TO_END)
        self.assertIs(out.transition.projected.status, Status.READY_TO_END)
        self.assertIsNone(out.transition.projected.current)

    def test_time_rechecked_after_independent_review(self):
        for ms, expected in ((100, Decision.FOLLOW_UP), (99, Decision.NEXT_QUESTION),
                             (49, Decision.READY_TO_END)):
            with self.subTest(ms=ms):
                r = Run(self)
                def review(claim):
                    r.f.change(remaining_ms=ms)
                    return reviewed_example(claim)
                r.verifier.review.side_effect = review
                out = r.run()
                self.assertIs(out.decision, expected)
                if ms < 100:
                    self.assertEqual(out.fallback, "follow_up_no_longer_allowed")
                    self.assertEqual(out.transition.projected.follow_ups_used, 0)

    def test_model_timeout_or_unavailability_no_retry_or_mock(self):
        for failure in (TimeoutError(), ConnectionError(), PortError(Failure.MODEL_UNAVAILABLE)):
            r = Run(self)
            r.llm.generate.side_effect = failure
            out = r.run()
            self.assertIn(out.reason, ("model_timeout", "unavailable", "model_unavailable"))
            self.assertIs(out.transition.projected.status, Status.GENERATION_FAILED)
            self.assertIsNone(out.decision)
            r.llm.generate.assert_called_once()
            r.verifier.review.assert_not_called()
            r.snapshot = replace(r.snapshot, state=out.transition.projected)
            self.assertIsNone(r.run().transition)
            r.llm.generate.assert_called_once()

    def test_larger_final_clock_read_does_not_restore_eligibility(self):
        r = Run(self)
        ctx = r.f.context
        r.f.source.read_context.side_effect = [ctx, replace(ctx, remaining_ms=1), ctx]
        out = r.run()
        self.assertIs(out.decision, Decision.READY_TO_END)
        self.assertEqual(out.fallback, "follow_up_no_longer_allowed")

    def test_error_from_late_model_does_not_fail_an_expired_task(self):
        r = Run(self)
        r.llm.generate.side_effect = TimeoutError()
        r.f.source.read_context.side_effect = [r.f.context, PortError(Failure.CONTEXT_STALE)]
        out = r.run()
        self.assertIsNone(out.transition)
        self.assertEqual(out.reason, "context_stale")

    def test_invalid_model_content_cannot_self_verify(self):
        r = Run(self)
        r.payload.update(verificationVerdict="supported")
        out = r.run()
        self.assertEqual(out.reason, "unexpected_field")
        self.assertEqual(out.record.call.call_id, "call")
        self.assertIsNone(out.decision)
        self.assertIs(out.transition.projected.status, Status.GENERATION_FAILED)
        r.verifier.review.assert_not_called()

    def test_old_generation_or_version_does_not_call_services(self):
        for changes in (dict(generation_id="old"), dict(expected_version=0)):
            r = Run(self)
            scope = r.task.scope
            r.task = replace(r.task, scope=replace(scope, ref=replace(scope.ref, **changes)))
            self.assertIsNone(r.run().transition)
            r.f.source.read_context.assert_not_called()
            r.llm.generate.assert_not_called()

    def test_ended_cannot_restart(self):
        r = Run(self)
        ended = propose(r.snapshot, End("s", r.snapshot.state.version, "user"))
        r.snapshot = replace(r.snapshot, state=ended.projected)
        out = r.run()
        self.assertEqual(out.reason, "ended")
        self.assertIsNone(out.transition)
        r.llm.generate.assert_not_called()

    def test_context_stale_after_model_returns_no_transition(self):
        r = Run(self)
        r.payload = advance()
        r.f.source.read_context.side_effect = [r.f.context, PortError(Failure.CONTEXT_STALE)]
        out = r.run()
        self.assertEqual(out.reason, "context_stale")
        self.assertIsNone(out.transition)

    def test_no_test_double_under_service_origin(self):
        r = Run(self)
        r.llm.origin = Origin.SERVICE
        out = r.run()
        self.assertEqual(out.reason, "origin_mismatch")
        self.assertIsNone(out.transition)
        r.llm.generate.assert_not_called()


class SubmissionReviewTests(unittest.TestCase):
    """受信读取由 Mock 模拟。SERVICE 分支只检验来源检查和事务前复算，不发起写入。"""

    def setUp(self):
        self.r = Run(self)
        self.out = self.r.run()
        self.scope = self.r.task.scope
        self.source = Mock(spec_set=ReviewSource, origin=Origin.TEST_DOUBLE)
        self.reviewer = SubmissionReviewer(self.source)
        self.saved = ReviewSnapshot(self.r.snapshot, self.r.task, self.out,
                                    self.out.evidence, self.out.verification)
        self.source.read_for_review.return_value = self.saved

    def test_recheck_is_fresh_and_test_source_cannot_request_commit(self):
        self.assertEqual(self.reviewer.recheck(self.scope, self.out), self.out)
        self.source.read_for_review.assert_called_once_with(self.scope)
        self.source.read_for_review.return_value = None
        self.assertIsInstance(self.reviewer.recheck(self.scope, self.out), Rejected)
        self.assertEqual(self.source.read_for_review.call_count, 2)
        self.assertEqual(self.reviewer.for_commit(self.scope, self.out).reason, "service_source_required")

    def service_fixture(self):
        # 合成服务格式的记录，刻意重算摘要，验证摘要本身不能代替独立留档。
        self.source.origin = Origin.SERVICE
        record = replace(self.out.record, origin=Origin.SERVICE)
        evidence = replace(self.out.evidence, record=record)
        trace = ReviewTrace("fixture", "test-v1", "test-review", datetime(2026, 1, 1, tzinfo=timezone.utc))
        claim = claim_digest(evidence, self.r.snapshot.state.current.text,
                             self.out.action.next_question.text, self.out.follow_up_purpose)
        check = replace(self.out.verification, claim_id=claim, trace=trace)
        issued = replace(self.out, origin=Origin.SERVICE, record=record,
                         evidence=evidence, verification=check)
        self.saved = replace(self.saved, issued=issued, verification=check, evidence=evidence)
        self.source.read_for_review.return_value = self.saved
        return issued

    def test_commit_reconstructs_exact_follow_up_only(self):
        issued = self.service_fixture()
        result = self.reviewer.for_commit(self.scope, issued)
        self.assertEqual(result, issued)
        self.assertIsNot(result.transition, issued.transition)
        self.assertIsInstance(result.transition, CandidateTransition)
        self.assertEqual(self.r.snapshot.state.status, Status.GENERATING)
        self.assertIsInstance(self.reviewer.for_commit(self.scope, self.out), Rejected)

    def test_replaced_final_text_rejected_even_if_archived_projection_corrupt(self):
        issued = self.service_fixture()
        state = issued.transition.projected
        changed = replace(state.current, text="你如何独立上线？")
        forged = replace(issued, transition=replace(issued.transition,
                         projected=replace(state, current=changed)))
        self.assertEqual(self.reviewer.for_commit(self.scope, forged).reason, "issued_outcome_mismatch")
        self.source.read_for_review.return_value = replace(self.saved, issued=forged)
        self.assertEqual(self.reviewer.for_commit(self.scope, forged).reason, "projection_mismatch")
        forged = replace(forged, action=replace(issued.action, next_question=changed))
        self.source.read_for_review.return_value = replace(self.saved, issued=forged)
        self.assertEqual(self.reviewer.for_commit(self.scope, forged).reason, "verification_binding_mismatch")
        new_id = claim_digest(forged.evidence, self.r.snapshot.state.current.text,
                              changed.text, forged.follow_up_purpose)
        forged = replace(forged, verification=replace(forged.verification, claim_id=new_id))
        self.source.read_for_review.return_value = replace(self.saved, issued=forged)
        self.assertEqual(self.reviewer.for_commit(self.scope, forged).reason, "review_record_mismatch")

    def test_low_level_candidate_and_fabricated_supported_cannot_authorize(self):
        issued = self.service_fixture()
        low = propose(self.r.snapshot, issued.action)
        self.assertIsInstance(low, CandidateTransition)
        self.assertIsInstance(self.reviewer.for_commit(self.scope, low), Rejected)
        for check in (None, Mock(supported=True), replace(issued.verification, trace=None),
                      replace(issued.verification, status="pending", verdict=None),
                      replace(issued.verification, verdict=Verdict.INSUFFICIENT)):
            altered = replace(issued, verification=check)
            self.source.read_for_review.return_value = replace(self.saved, issued=altered, verification=check)
            self.assertIsInstance(self.reviewer.for_commit(self.scope, altered), Rejected)

    def test_cross_task_version_message_and_evidence_replay(self):
        issued = self.service_fixture()
        for changes in (dict(generation_id="new"), dict(expected_version=9), dict(turn=10)):
            scope = replace(self.scope, ref=replace(self.scope.ref, **changes))
            record = replace(issued.record, scope=scope)
            altered = replace(issued, scope=scope, record=record,
                              evidence=replace(issued.evidence, record=record))
            action = replace(issued.action, ref=scope.ref)
            self.assertEqual(_project(self.r.snapshot, altered, action).reason, "verification_binding_mismatch")
            self.assertIsInstance(self.reviewer.for_commit(scope, altered), Rejected)
        for evidence in (replace(issued.evidence, message_id="foreign"),
                         replace(issued.evidence, answer_sha256="0" * 64),
                         replace(issued.evidence, record=replace(issued.record, template_version="old"))):
            changed = replace(issued, evidence=evidence, record=evidence.record)
            self.assertIsNone(_project(self.r.snapshot, changed, issued.action).transition)
            self.source.read_for_review.return_value = replace(self.saved, evidence=evidence)
            self.assertEqual(self.reviewer.for_commit(self.scope, issued).reason, "review_record_mismatch")

    def test_modified_citation_and_purpose_rejected_before_projection(self):
        self.r.payload.update(knowledgeRefs=["e1"])
        issued = self.r.run(search=knowledge().request)
        citation, = issued.evidence.citations
        altered = replace(issued.evidence, citations=(replace(citation, excerpt_sha256="0" * 64),))
        for out in (replace(issued, evidence=altered), replace(issued, follow_up_purpose="不同目的")):
            result = _project(self.r.snapshot, out, issued.action)
            self.assertIsNone(result.transition)
            self.assertEqual(result.reason, "verification_binding_mismatch")

    def test_rechecks_latest_time_task_budget_and_version(self):
        issued = self.service_fixture()
        snap = self.r.snapshot
        for update in (dict(snapshot=replace(snap, remaining_ms=1)),
                       dict(snapshot=replace(snap, state=replace(snap.state, version=9))),
                       dict(task=replace(self.r.task, max_follow_ups=0)),
                       dict(verification=None), dict(evidence=None)):
            self.source.read_for_review.return_value = replace(self.saved, **update)
            self.assertIsInstance(self.reviewer.for_commit(self.scope, issued), Rejected)
        self.source.read_for_review.side_effect = TimeoutError()
        self.assertEqual(self.reviewer.for_commit(self.scope, issued).reason, "review_unavailable")

    def test_missing_authoritative_task_is_a_rejection_not_an_exception(self):
        issued = self.service_fixture()
        for update in (dict(task=None), dict(snapshot=None), dict(issued=None)):
            with self.subTest(field=next(iter(update))):
                self.source.read_for_review.return_value = replace(self.saved, **update)
                self.assertIsInstance(self.reviewer.for_commit(self.scope, issued), Rejected)

    def test_repeat_review_is_not_persistence_and_never_calls_model(self):
        issued = self.service_fixture()
        for _ in range(2):
            self.assertEqual(self.reviewer.for_commit(self.scope, issued), issued)
        self.assertEqual(self.source.read_for_review.call_count, 2)
        self.r.llm.generate.assert_called_once()
        self.r.verifier.review.assert_called_once()

    def test_recheck_preserves_other_decisions_and_rejects_relabeling(self):
        for options in (dict(skip=True), dict(last=True), dict()):
            r = Run(self, **options)
            if not options:
                r.llm.generate.side_effect = TimeoutError()
            else:
                r.payload = advance()
            out = r.run()
            self.source.read_for_review.return_value = ReviewSnapshot(
                r.snapshot, r.task, out, out.evidence, out.verification)
            self.assertEqual(self.reviewer.recheck(r.task.scope, out), out)
            self.assertIsInstance(self.reviewer.recheck(r.task.scope,
                                  replace(out, decision=Decision.FOLLOW_UP)), Rejected)
