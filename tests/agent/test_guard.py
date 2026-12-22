"""A06 独立核验门槛。手工样例只用于证明控制流，不测模型真实性。"""

import unittest
from dataclasses import replace
from datetime import datetime, timezone

from agent.contracts import Decision
from agent.guard import ReviewReply, ReviewTrace, Verdict
from agent.ports import Origin
from test_orchestrator import Run


class GuardTests(unittest.TestCase):
    def test_trace_is_supplied_by_reviewer_or_absent(self):
        r = Run(self)
        self.assertIsNone(r.run().verification.trace)
        trace = ReviewTrace("fixture", "v1", "review-fixture", datetime(2026, 1, 1, tzinfo=timezone.utc))
        r.verifier.review.side_effect = lambda c: ReviewReply(
            Origin.TEST_DOUBLE, c.claim_id, Verdict.SUPPORTED, trace)
        self.assertEqual(r.run().verification.trace, trace)
        for changes in (dict(method=""), dict(method_version=" "), dict(call_id=""),
                        dict(checked_at=datetime(2026, 1, 1))):
            with self.assertRaises(ValueError):
                replace(trace, **changes)

    def test_only_five_status_verdict_pairs_can_be_constructed(self):
        check = Run(self).run().verification
        accepted = 0
        for status in ("pending", "completed", "failed"):
            for verdict in (None, *Verdict):
                with self.subTest(status=status, verdict=verdict):
                    if (status == "completed") != (verdict is not None):
                        with self.assertRaises(ValueError):
                            replace(check, status=status, verdict=verdict)
                    else:
                        actual = replace(check, status=status, verdict=verdict)
                        self.assertEqual(actual.supported, verdict is Verdict.SUPPORTED)
                        accepted += 1
        self.assertEqual(accepted, 5)
        for changes in (dict(status="unknown"), dict(verdict="supported"), dict(claim_id=" "),
                        dict(reason=""), dict(remaining_ms=True)):
            with self.assertRaises(ValueError):
                replace(check, **changes)

    def assert_fallback(self, out, reason):
        self.assertEqual(out.fallback, reason)
        self.assertIs(out.decision, Decision.NEXT_QUESTION)
        self.assertFalse(out.verification.supported)
        self.assertEqual(out.transition.projected.current.question_id, "second")
        self.assertEqual(out.transition.projected.follow_ups_used, 0)

    def test_literal_match_but_negative_experience_is_contradicted(self):
        r = Run(self)
        r.payload.update(triggerKeywords=["上线"], proposedText="你如何独立上线？")
        out = r.run()
        self.assertEqual(out.evidence.triggers[0].word, "上线")
        self.assertEqual(out.verification.status, "completed")
        self.assertIs(out.verification.verdict, Verdict.CONTRADICTED)
        self.assert_fallback(out, "contradicted")

    def test_positive_keyword_does_not_establish_achievement(self):
        r = Run(self, text="我负责测试")
        r.payload.update(proposedText="你如何将测试速度提高十倍？")
        out = r.run()
        self.assert_fallback(out, "insufficient")
        self.assertIs(out.verification.verdict, Verdict.INSUFFICIENT)

    def test_no_verifier_never_approves_even_a_plausible_question(self):
        r = Run(self)
        r.agent = replace(r.agent, verifier=None)
        self.assert_fallback(r.run(), "no_independent_support")

    def test_verifier_outage_is_not_a_contradiction(self):
        r = Run(self)
        r.verifier.review.side_effect = TimeoutError("private information")
        out = r.run()
        self.assert_fallback(out, "verification_failed")
        self.assertEqual(out.verification.status, "failed")
        self.assertIsNone(out.verification.verdict)
        self.assertNotIn("private information", repr(out))
        r.verifier.review.assert_called_once()

    def test_wrong_claim_wrong_origin_or_model_text_is_not_approval(self):
        for reply in (lambda c: ReviewReply(Origin.TEST_DOUBLE, "old", Verdict.SUPPORTED),
                      lambda c: ReviewReply(Origin.SERVICE, c.claim_id, Verdict.SUPPORTED),
                      lambda c: {"verificationVerdict": "supported"}):
            r = Run(self)
            r.verifier.review.side_effect = reply
            self.assert_fallback(r.run(), "invalid_verification")

    def test_no_service_verifier_for_simulated_model(self):
        r = Run(self)
        r.verifier.origin = Origin.SERVICE
        out = r.run()
        self.assertIsNone(out.transition)
        self.assertEqual(out.reason, "origin_mismatch")
        r.verifier.review.assert_not_called()

    def test_replaced_original_answer_cannot_reach_verifier(self):
        r = Run(self)
        question, answer = r.f.history
        altered = replace(r.f.context, history=(question, replace(answer, text="我独立上线")))
        r.f.source.read_context.side_effect = [r.f.context, altered]
        out = r.run()
        self.assertIsNone(out.transition)
        self.assertEqual(out.reason, "context_stale")
        r.verifier.review.assert_not_called()

    def test_replay_previous_support_for_other_question_blocked(self):
        r = Run(self)
        first = r.run()
        r.verifier.review.side_effect = lambda c: ReviewReply(
            Origin.TEST_DOUBLE, first.verification.claim_id, Verdict.SUPPORTED)
        r.payload.update(proposedText="你如何独立上线？")
        second = r.run()
        self.assertNotEqual(first.verification.claim_id, second.verification.claim_id)
        self.assert_fallback(second, "invalid_verification")
