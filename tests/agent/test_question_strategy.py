"""在线选题只使用合成题库，题型覆盖由调用方明确指定。"""

import unittest
from dataclasses import replace

from agent.contracts import Decision, Status
from agent.ports import BankRequest
from test_orchestrator import Run


class QuestionStrategyTests(unittest.TestCase):
    def test_selection_is_independent_of_delivery_order_and_respects_category(self):
        r = Run(self, skip=True)
        first = replace(r.next, question_id="a", text="如何验证修复？")
        wrong = replace(first, question_id="0", category="行为题")
        for items in ((first, wrong, r.next), (r.next, wrong, first)):
            r.bank(r.f.entry, *items)
            question = r.run().transition.projected.current
            self.assertEqual((question.question_id, question.main_index), ("a", 1))
            self.assertIsNone(question.parent_question_id)

    def test_excludes_asked_ids_and_reworded_punctuation(self):
        r = Run(self, skip=True, earlier=("先前回答",))
        r.plan = replace(r.plan, categories=("场景题", "项目经历深挖题", "场景题"))
        old = replace(r.next, question_id="old0", text="旧问题0")
        duplicate = replace(r.next, question_id="a", text=" 旧问题０ ？")
        r.bank(old, duplicate, r.f.entry, r.next)
        self.assertEqual(r.run().transition.projected.current.question_id, "second")
        r.bank(old, duplicate, r.f.entry)
        self.assertEqual(r.run().reason, "no_eligible_main")

    def test_known_history_must_match_the_plan(self):
        r = Run(self, skip=True, earlier=("先前回答",))
        r.bank(replace(r.next, question_id="old0", text="旧问题0"), r.f.entry, r.next)
        out = r.run()
        self.assertEqual(out.reason, "question_plan_conflict")
        self.assertIsNone(out.decision)

    def test_unfinished_plan_without_eligible_item_is_not_completion(self):
        r = Run(self, skip=True)
        r.bank(r.f.entry)
        out = r.run()
        self.assertEqual(out.reason, "no_eligible_main")
        self.assertIsNone(out.decision)
        self.assertIs(out.transition.projected.status, Status.GENERATION_FAILED)
        self.assertFalse(out.transition.projected.generation.retryable)

    def test_wrong_job_version_unpublished_unknown_type_never_selected(self):
        for change in (dict(bank=BankRequest("web-frontend", "b2")),
                       dict(bank=BankRequest("java-backend", "old")),
                       dict(published=False), dict(category="未批准题型")):
            with self.subTest(change=change):
                r = Run(self, skip=True)
                r.bank(r.f.entry, replace(r.next, **change))
                out = r.run()
                self.assertIsNone(out.decision)
                self.assertIn(out.reason, ("scope_mismatch", "invalid_response", "unknown_category"))
                r.llm.generate.assert_not_called()

    def test_plan_mismatch_detected_before_model(self):
        for change in (dict(categories=("行为题", "场景题")), dict(categories=("项目经历深挖题",)),
                       dict(rubric_version="r4"), dict(bank=BankRequest("java-backend", "b1"))):
            r = Run(self)
            out = r.run(plan=replace(r.plan, **change))
            self.assertEqual(out.reason, "plan_mismatch")
            self.assertIsNone(out.decision)
            r.llm.generate.assert_not_called()

    def test_dynamic_question_cannot_reuse_current_or_official_id(self):
        for qid in ("q", "second", None, " "):
            r = Run(self)
            out = r.run(follow_up_id=qid)
            self.assertTrue(out.verification.supported)
            self.assertEqual(out.reason, "invalid_dynamic_id")
            self.assertIsNone(out.decision)

    def test_same_bank_version_cannot_drop_or_reclassify_current_main(self):
        for entries in (lambda r: (r.next,), lambda r: (replace(r.f.entry, category="行为题"), r.next)):
            r = Run(self, skip=True)
            original = r.f.bank.read_bank.return_value
            r.f.bank.read_bank.side_effect = [original, replace(original, items=entries(r))]
            out = r.run()
            self.assertEqual(out.reason, "bank_main_mismatch")
            self.assertIsNone(out.decision)

    def test_supported_question_cannot_copy_official_main(self):
        r = Run(self)
        r.bank(r.f.entry, replace(r.next, text="你如何验证结果?"))
        out = r.run()
        self.assertEqual(out.reason, "repeated_or_bank_question")
        self.assertTrue(out.verification.supported)
        self.assertIsNot(out.decision, Decision.FOLLOW_UP)
