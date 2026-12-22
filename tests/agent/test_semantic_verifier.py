"""合成会话和脚本化模型响应，只验证程序控制，不测语义准确率。"""

import json
import unittest
from dataclasses import replace
from pathlib import Path

from agent.contracts import Decision
from agent.guard import Verdict
from agent.ports import Failure, PortError, RawModelResponse, Origin
from agent.semantic_verifier import CHECKS, IndependentVerifier
from test_orchestrator import Run, knowledge, a03

CASES = json.loads((Path(__file__).parent / "fixtures/a07.json").read_text(encoding="utf8"))


def scenario(test, item):
    earlier = (item["earlier"],) if "earlier" in item else ()
    r = Run(test, job=item["job"], text=item["answer"], earlier=earlier)
    f = r.f
    state = r.snapshot.state
    q = replace(state.current, text=item["question"])
    r.snapshot = replace(r.snapshot, state=replace(state, current=q))
    messages = tuple(replace(m, text=q.text) if m.role == "interviewer" and m.question_id == "q"
                     else m for m in f.history)
    f.change(history=messages, remaining_ms=item.get("remaining", 7000))
    r.plan = replace(r.plan, categories=("行为题",) * len(earlier) + (item["category"], "场景题"))
    old = [replace(f.entry, text="旧问题0", question_id="old0", category="行为题")] if earlier else []
    r.bank(*old, replace(f.entry, text=q.text, category=item["category"]), r.next)
    r.payload.update(triggerKeywords=[item["trigger"]], proposedText=item["proposal"],
                     suggestedAction=item.get("action", "follow_up"),
                     followUpPurpose="生成端私有目的", coverage=["生成端自评"], gaps=["生成端理由"])
    r.options = {}
    sources = []
    if "knowledgeId" in item:
        r.payload["knowledgeRefs"] = [item["knowledgeId"]]
    if "excerpt" in item or "fault" in item:
        hit = knowledge()
        query = replace(hit.request, job_id=item["job"])
        r.options["search"] = query
        if item.get("fault") == "retrieval":
            r.search.search.side_effect = PortError(Failure.RETRIEVAL_UNAVAILABLE)
        else:
            doc = replace(hit.items[0], job_id=item["job"], excerpt=item["excerpt"])
            r.search.search.return_value = replace(hit, request=query, items=(doc,))
            sources.append(dict(id="e1", quote=doc.excerpt, support=item["support"]))
    checks = dict.fromkeys(CHECKS, "pass")
    if item.get("check"):
        checks[item["check"]] = "conflict" if item["expected"] == "contradicted" else "unknown"
    r.review = dict(messageId=r.task.answer.message_id, quote=item["answer"], checks=checks,
                    requiresKnowledge=item.get("technical", False), sources=sources)
    r.agent = replace(r.agent, verifier=IndependentVerifier(r.adapter, a03.LARGE, 350))
    r.raw = lambda: json.dumps(r.review)
    r.respond = r.llm.generate.side_effect

    def generate(req):
        if req.purpose == "decision":
            return r.respond(req)
        return RawModelResponse(origin=a03.DOUBLE, call=req.call, model_id="fixture",
                                raw_text=r.raw(), elapsed_ms=4)

    r.llm.generate.side_effect = generate
    return r


class SemanticTests(unittest.TestCase):
    def test_independent_requests(self):
        r = scenario(self, CASES[17])
        out = r.run()
        first, second = [a.args[0] for a in r.llm.generate.call_args_list]
        self.assertNotEqual(first.system_text, second.system_text)
        self.assertNotEqual(first.call.call_id, second.call.call_id)
        self.assertEqual(second.call.call_id, out.verification.trace.call_id)
        self.assertEqual(second.template_version, out.verification.trace.method_version)
        self.assertNotIn("生成端", second.input_text)
        self.assertEqual(json.loads(second.input_text)["history"][1]["text"], CASES[17]["earlier"])
        self.assertEqual(out.fallback, "contradicted")

    def test_same_question_two_answers(self):
        outputs = [scenario(self, item).run() for item in CASES[6:8]]
        self.assertEqual(CASES[6]["question"], CASES[7]["question"])
        self.assertEqual([o.action.next_question.text for o in outputs],
                         [item["proposal"] for item in CASES[6:8]])

    def test_invalid_outputs(self):
        for bad in ('{}', '[]', '{"checks":{},"checks":{}}', 'NaN', 'x' * 6001,
                    '{"verificationVerdict":"supported"}', '[] trailing'):
            with self.subTest(raw=bad[:30]):
                r = scenario(self, CASES[0])
                r.raw = lambda: bad
                out = r.run()
                self.assertEqual(out.verification.status, "failed")
                self.assertIsNone(out.verification.verdict)
                self.assertEqual(out.fallback, "verification_invalid_response")
                self.assertEqual(out.decision, Decision.NEXT_QUESTION)

    def test_malformed_or_wrong_evidence(self):
        for change in [dict(checks={}), dict(quote="伪造"), dict(messageId="old"),
                       dict(requiresKnowledge=1), dict(verificationStatus="completed"),
                       dict(sources=[]), dict(sources=[dict(id="x", quote="随机", support="pass")]),
                       dict(sources=[dict(id="e1", quote="伪造", support="pass")])]:
            with self.subTest(change=change):
                r = scenario(self, CASES[20])
                r.review.update(change)
                self.assertEqual(r.run(**r.options).fallback, "verification_invalid_response")

    def test_timeout_and_stale_reply(self):
        r = scenario(self, CASES[0])
        r.llm.generate.side_effect = lambda req: r.respond(req) if req.purpose == "decision" else (
            r.respond(r.llm.generate.call_args_list[0].args[0]))
        self.assertEqual(r.run().fallback, "verification_scope_mismatch")
        r = scenario(self, CASES[0])
        def timeout():
            raise TimeoutError
        r.raw = timeout
        self.assertEqual(r.run().fallback, "verification_model_timeout")

    def test_no_truncation(self):
        r = scenario(self, CASES[0])
        r.agent = replace(r.agent, verifier=replace(r.agent.verifier, budget=a03.CharacterBudget(1)))
        self.assertEqual(r.run().fallback, "verification_invalid_request")
        self.assertEqual(r.llm.generate.call_count, 1)

    def test_recheck_citations(self):
        r = scenario(self, CASES[20])
        out = r.run(**r.options)
        self.assertEqual(r.search.search.call_count, 2)
        self.assertEqual(out.verification.verdict, Verdict.SUPPORTED)
        body = json.loads(r.llm.generate.call_args.args[0].input_text)
        self.assertEqual(body["knowledge"][0]["excerpt"], CASES[20]["excerpt"])
        self.assertNotIn("score", body["knowledge"][0])

    def test_simulated_service_positive_is_quarantined(self):
        r = scenario(self, CASES[0])
        r.agent = replace(r.agent, verifier=r.verifier)
        r.run()
        claim = r.verifier.review.call_args.args[0]
        record = replace(claim.evidence.record, origin=Origin.SERVICE)
        bundle = replace(claim.evidence, record=record)
        from agent.guard import claim_digest
        claim = replace(claim, evidence=bundle, claim_id=claim_digest(
            bundle, claim.question, claim.proposed_text, claim.purpose))
        r.llm.origin = Origin.SERVICE
        r.llm.generate.side_effect = lambda req: RawModelResponse(
            origin=Origin.SERVICE, call=req.call, model_id="simulation", raw_text=r.raw(), elapsed_ms=1)
        adapter = replace(r.adapter, ports=replace(r.adapter.ports, origin=Origin.SERVICE),
                          prompts=replace(r.adapter.prompts, origin=Origin.SERVICE))
        self.assertEqual(IndependentVerifier(adapter, a03.LARGE, 350).review(claim).verdict,
                         Verdict.INSUFFICIENT)


def check_case(item):
    def test(self):
        r = scenario(self, item)
        out = r.run(**r.options)
        if item["expected"] is None:
            self.assertIn(item["reject"], (out.reason, out.fallback))
            self.assertIsNone(out.verification)
            self.assertEqual(r.llm.generate.call_count, 0 if "fault" in item else 1)
            self.assertNotIn(out.decision, (Decision.FOLLOW_UP, Decision.READY_TO_END))
        else:
            self.assertEqual(out.verification.status, "completed")
            self.assertEqual(out.verification.verdict.value, item["expected"])
            supported = item["expected"] == "supported"
            self.assertEqual(out.decision, Decision.FOLLOW_UP if supported else Decision.NEXT_QUESTION)
            self.assertEqual(out.action.next_question.text,
                             item["proposal"] if supported else r.next.text)
    return test


for case in CASES:
    setattr(SemanticTests, "test_" + case["id"].replace("-", "_"), check_case(case))
