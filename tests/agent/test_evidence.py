"""验证从授权查询到独立重取的证据追踪，包括空结果、替换与来源错配。"""

import unittest
from dataclasses import replace

from agent.contracts import Decision, Status
from agent.evidence import digest
from agent.ports import Failure, PortError
from test_decision import knowledge
from test_orchestrator import Run


class EvidenceTests(unittest.TestCase):
    def test_trace_scope_source_call_and_reread_ignore_rank(self):
        r = Run(self)
        hit = knowledge()
        item = hit.items[0]
        r.payload.update(knowledgeRefs=["e1"])
        r.search.search.side_effect = [hit, replace(hit, retrieval_id="read-2",
                                                  items=(replace(item, score=0.1),))]
        out = r.run(search=hit.request)
        self.assertIs(out.decision, Decision.FOLLOW_UP)
        self.assertEqual((out.retrieval_status, out.retrieval_id, out.verification.recheck_id),
                         ("ok", "read-1", "read-2"))
        self.assertEqual(r.search.search.call_count, 2)
        evidence = out.evidence
        self.assertEqual(evidence.record.scope, r.task.scope)
        self.assertEqual(evidence.record.call.call_id, "call")
        self.assertEqual(evidence.record.template_version, r.llm.generate.call_args.args[0].template_version)
        self.assertEqual(evidence.message_id, r.task.answer.message_id)
        self.assertEqual(evidence.answer_sha256, digest(r.task.answer.final_text))
        citation, = evidence.citations
        self.assertEqual((citation.evidence_id, citation.knowledge_version), ("e1", "kb-1"))
        self.assertEqual(citation.source, item.source)
        self.assertEqual(citation.excerpt_sha256, digest(item.excerpt))
        self.assertEqual(r.verifier.review.call_args.args[0].excerpts, (item.excerpt,))

    def test_all_occurrences_in_unmodified_unicode_answer(self):
        text = "🙂测试\n没有测试上线"
        r = Run(self, text=text)
        out = r.run()
        self.assertEqual([(t.start, t.end) for t in out.evidence.triggers], [(1, 3), (6, 8)])
        self.assertEqual(r.verifier.review.call_args.args[0].answer, text)

    def test_retrieval_object_cannot_be_injected_as_query(self):
        r = Run(self)
        out = r.run(search=knowledge())
        self.assertIsNone(out.transition)
        r.search.search.assert_not_called()
        r.llm.generate.assert_not_called()

    def test_wrong_query_scope_or_version_blocked_before_search(self):
        for changes in (dict(session_id="foreign"), dict(job_id="web-frontend"),
                        dict(question_id="other"), dict(knowledge_version="expired")):
            r = Run(self)
            out = r.run(search=replace(knowledge().request, **changes))
            self.assertIsNone(out.transition)
            self.assertEqual(out.reason, "scope_mismatch")
            r.search.search.assert_not_called()

    def test_model_forged_reference_fails_generation(self):
        r = Run(self)
        r.payload.update(knowledgeRefs=["invented"])
        out = r.run(search=knowledge().request)
        self.assertEqual(out.reason, "unknown_knowledge_ref")
        self.assertIs(out.transition.projected.status, Status.GENERATION_FAILED)
        r.verifier.review.assert_not_called()

    def test_successful_search_is_still_traceable_if_model_times_out(self):
        r = Run(self)
        r.llm.generate.side_effect = TimeoutError()
        out = r.run(search=knowledge().request)
        self.assertEqual(out.reason, "model_timeout")
        self.assertEqual((out.retrieval_status, out.retrieval_id), ("ok", "read-1"))
        self.assertIs(out.transition.projected.status, Status.GENERATION_FAILED)

    def test_different_knowledge_version_on_recheck_blocks_action(self):
        r = Run(self)
        hit = knowledge()
        r.payload.update(knowledgeRefs=["e1"])
        old = replace(hit.items[0], knowledge_version="expired")
        r.search.search.side_effect = [hit, replace(hit, items=(old,))]
        out = r.run(search=hit.request)
        self.assertEqual(out.reason, "scope_mismatch")
        self.assertIsNone(out.transition)
        self.assertEqual(out.record.retrieval_id, hit.retrieval_id)
        r.verifier.review.assert_not_called()

    def test_same_id_changed_excerpt_revision_or_missing_on_reread(self):
        hit = knowledge()
        item = hit.items[0]
        for items in ((), (replace(item, excerpt="替换原文"),),
                      (replace(item, source=replace(item.source, revision="r0")),)):
            r = Run(self)
            r.payload.update(knowledgeRefs=["e1"])
            r.search.search.side_effect = [hit, replace(hit, items=items)]
            out = r.run(search=hit.request)
            self.assertEqual(out.fallback, "knowledge_changed_or_missing")
            self.assertEqual(out.retrieval_status, "degraded")
            self.assertIs(out.decision, Decision.NEXT_QUESTION)
            r.verifier.review.assert_not_called()

    def test_no_hits_and_outage_have_distinct_reasons_without_model(self):
        hit = knowledge()
        for result, reason in ((replace(hit, items=()), "no_knowledge_hits"),
                               (PortError(Failure.RETRIEVAL_UNAVAILABLE), "retrieval_unavailable")):
            r = Run(self)
            r.search.search.side_effect = [result]
            out = r.run(search=hit.request)
            self.assertEqual((out.retrieval_status, out.fallback), ("degraded", reason))
            self.assertIs(out.decision, Decision.NEXT_QUESTION)
            r.llm.generate.assert_not_called()

    def test_recheck_outage_never_reuses_unverified_hit(self):
        r = Run(self)
        r.payload.update(knowledgeRefs=["e1"])
        r.search.search.side_effect = [knowledge(), TimeoutError()]
        out = r.run(search=knowledge().request)
        self.assertEqual(out.fallback, "knowledge_recheck_failed")
        self.assertEqual(out.verification.status, "failed")
        self.assertIsNone(out.verification.verdict)
        self.assertIs(out.decision, Decision.NEXT_QUESTION)
        r.verifier.review.assert_not_called()
