"""A07-A 独立审查反例。只注入合成调用，不能作为真实模型效果证据。"""
import json
import unittest
from dataclasses import replace
from pathlib import Path

import integration_probe as probe
from agent.contracts import Decision
from agent.ports import Origin
from test_llm_integration import capture
from test_semantic_verifier import CASES, scenario


def unanimous(run):
    run.review["checks"] = dict.fromkeys(run.review["checks"], "pass")
    run.review["requiresKnowledge"] = False


class ReviewBoundaries(unittest.TestCase):
    def test_fact_cannot_waive_evidence(self):
        r = scenario(self, CASES[21])
        unanimous(r)
        self.assertEqual(r.run().decision, Decision.NEXT_QUESTION)

    def test_quote_cannot_erase_denial(self):
        r = scenario(self, CASES[1])
        unanimous(r)
        r.review["quote"] = "Redis"
        self.assertEqual(r.run().decision, Decision.NEXT_QUESTION)

    def test_all_occurrences_and_context(self):
        for answer in ("我没有使用队列", "队列是同事负责的", "我只了解队列",
                       "如果有需求才会使用队列", "之前用过队列，但现在没有用队列"):
            with self.subTest(answer=answer):
                item = dict(CASES[0], answer=answer, trigger="队列", proposal="你如何配置队列？")
                r = scenario(self, item)
                r.review["quote"] = "队列"
                out = r.run()
                self.assertEqual(out.decision, Decision.NEXT_QUESTION)
                body = json.loads(r.llm.generate.call_args.args[0].input_text)
                self.assertEqual(body["answer"], answer)
                self.assertEqual(len(body["triggers"]), answer.count("队列"))
                self.assertEqual([t["start"] for t in body["triggers"]],
                                 [i for i in range(len(answer)) if answer.startswith("队列", i)])
                for t in body["triggers"]:
                    self.assertEqual(answer[t["start"]:t["end"]], "队列")

    def test_unrecognized_premise(self):
        for text in ("该组件必然不会丢数据，对吗？", "你如何证明重试总是安全的？",
                     "请解释为什么这个方案天然一致。", "What makes this always safe?"):
            with self.subTest(text=text):
                r = scenario(self, dict(CASES[0], proposal=text))
                self.assertEqual(r.run().fallback, "insufficient")

    def test_neutral_and_explicit_policy(self):
        item = dict(CASES[0], answer="我没用过组件甲，但我实现了队列", trigger="队列",
                    proposal="你如何验证队列的行为？", category="技术知识题")
        r = scenario(self, item)
        self.assertEqual(r.run().decision, Decision.FOLLOW_UP)
        r.agent = replace(r.agent, verifier=replace(r.agent.verifier, require_knowledge=True))
        self.assertEqual(r.run().fallback, "insufficient")


class ProbeBoundaries(unittest.TestCase):
    def test_two_normal_cases(self):
        a = capture(scenario(self, CASES[0]), CASES[0])
        b = capture(scenario(self, CASES[1]), CASES[1])
        # 两条人工 normal 标签和一条模拟隔离记录，仅用于重放分母问题。
        a.update(quarantined=True, action="next_question", verdict="insufficient",
                 fallback="insufficient")
        labels = {r["id"]: {"normal": True} for r in (a, b)}
        report = probe.metrics([a, b], labels)
        self.assertEqual(report["normalBlocked"], (1, 2, .5))
        self.assertEqual(report["businessNormalBlocked"], (2, 2, 1))
        self.assertEqual(report["counts"]["quarantined"], 1)

    def test_next_is_not_a_closed_loop(self):
        item = CASES[0]
        r = scenario(self, item)
        r.payload.update(suggestedAction="next_question", proposedText="", followUpPurpose="",
                         triggerKeywords=[])
        record = capture(r, item)
        self.assertEqual(len(record["calls"]), 1)
        self.assertEqual(record.get("loop"), "not_covered_next_question")
        report = probe.metrics([record], {item["id"]: {"normal": True}})
        self.assertEqual(report["normalBlocked"], (None, 0, None))
        self.assertEqual(report["normalFollowUpPerRun"], (0, 1, 0))

    def test_error_counts(self):
        runs = []
        def timeout():
            raise TimeoutError
        for item, fn in zip(CASES, [timeout, lambda: "not json"]):
            r = scenario(self, item)
            r.raw = fn
            runs.append(capture(r, item))
        runs.append(capture(scenario(self, CASES[5]), CASES[5]))
        report = probe.metrics(runs, {})
        self.assertEqual(report["counts"]["verificationFailed"], 2)
        self.assertEqual(report["counts"]["timeouts"], 1)
        self.assertEqual(report["counts"]["parseFailures"], 1)
        self.assertEqual(report["counts"]["insufficient"], 1)
        self.assertEqual(report["accuracy"], (None, 0, None))


EXTRA = json.loads((Path(__file__).parent / "fixtures/a07_boundaries.json").read_text("utf8"))


def isolated_record(test, case):
    """仅在内存构造服务形状的日志检查联调门槛。没有向端口注入正式来源。"""
    record = capture(scenario(test, case), case)
    test.assertEqual(record["observedVerdict"], "supported")
    record.update(origin=Origin.SERVICE.value, quarantined=True, verdict="insufficient",
                  fallback="insufficient", action="next_question", differences=["action_mismatch"])
    for c in record["calls"]:
        c.update(origin=Origin.SERVICE.value, version="synthetic-v1")
    return record


class SupplementalCases(unittest.TestCase):
    def test_development_examples(self):
        for case in EXTRA:
            with self.subTest(case=case["id"]):
                if case.get("mode") == "quarantine":
                    result = isolated_record(self, case)
                    self.assertEqual(probe.classify_loop(result), "completed")
                    self.assertTrue(result["quarantined"])
                else:
                    r = scenario(self, case)
                    if case.get("mode") == "generation_only":
                        r.payload.update(followUpPurpose="", triggerKeywords=[])
                    result = capture(r, case)
                    self.assertEqual(result["verdict"], case["expected"])
                    if case["expected"] is None:
                        self.assertEqual(result["loop"], "not_covered_next_question")
                    else:
                        self.assertEqual(result["loop"], "completed")
                expected = "follow_up" if case["expected"] == "supported" else "next_question"
                self.assertEqual(result["action"], case.get("business", expected))

    def test_service_loop_requires_independent_trace(self):
        item = EXTRA[6]
        for change in (dict(callId="synthetic"), dict(origin="test_double"), dict(version=None),
                       dict(purpose="decision"), dict(template=" "), dict(valid=False), dict(model="")):
            with self.subTest(change=change):
                result = isolated_record(self, item)
                result["calls"][1].update(change)
                self.assertNotEqual(probe.classify_loop(result), "completed")
        for change in (dict(reviewCallId="stale"), dict(observedVerdict=None), dict(quarantined=False),
                       dict(action="follow_up"), dict(differences=None), dict(status="failed")):
            result = isolated_record(self, item)
            result.update(change)
            self.assertEqual(probe.classify_loop(result), "failed")

    def test_group_and_failure_denominators(self):
        runs = []
        for item in [CASES[i] for i in (0, 1, 2, 3, 4, 5)]:
            runs.append(capture(scenario(self, item), item))
        for r, key in zip(runs[1:4], ("model", "version", "template")):
            r["calls"][1][key] = "different"
        runs[-1] = isolated_record(self, EXTRA[6])
        self.assertEqual(len(probe.grouped_metrics(runs, {})), 6)
        item = CASES[0]
        r = scenario(self, item)
        r.raw = lambda: "not json"
        summary = probe.metrics([capture(r, item)], {item["id"]: {"normal": True}})
        self.assertEqual(summary["counts"]["normalNoVerdict"], 1)
        self.assertEqual(summary["businessNormalBlocked"], (1, 1, 1))
        self.assertEqual(summary["normalBlocked"], (None, 0, None))

    def test_complete_quote_and_policy_preserved_by_probe(self):
        item = dict(EXTRA[5], answer="  🌱资源\n资源  ")
        r = scenario(self, item)
        r.agent = replace(r.agent, verifier=replace(r.agent.verifier, require_knowledge=True))
        record = capture(r, item)
        self.assertEqual(record["observedVerdict"], "supported")
        self.assertEqual(record["policyVerdict"], "insufficient")
        self.assertFalse(record["quarantined"])
        data = json.loads(r.llm.generate.call_args.args[0].input_text)
        self.assertTrue(data["knowledgeRequired"])
        self.assertEqual(data["answerRange"], [0, len(item["answer"])])
        self.assertEqual([t["start"] for t in data["triggers"]], [3, 6])
        for call in r.llm.generate.call_args_list:
            body = call.args[0].input_text
            self.assertNotIn(item["reason"], body)
            self.assertNotIn('"expected"', body)
        r.review["quote"] = item["answer"].strip()
        self.assertEqual(capture(r, item)["status"], "failed")

    def test_failures_are_not_successful_blocks(self):
        item = CASES[1]
        r = scenario(self, item)
        r.raw = lambda: "invalid"
        result = capture(r, item)
        skipped = dict(id="not-run", origin="test_double", job=item["job"], calls=[], skipped=True)
        labels = {item["id"]: dict(falsePremise=True, verdict="contradicted")}
        report = probe.metrics([result, skipped], labels)
        self.assertEqual(report["falsePremiseBlocked"], (0, 1, 0))
        self.assertEqual(report["accuracyPerAttempt"], (0, 1, 0))
        self.assertEqual(report["counts"]["skipped"], 1)
        self.assertEqual(report["counts"]["noVerdict"], 1)
        self.assertFalse(result["gatewayConnected"])

    def test_live_entry_distinguishes_uncovered_and_broken(self):
        from unittest.mock import Mock, patch
        import test_llm_integration as integration

        item = EXTRA[7]
        r = scenario(self, item)
        r.payload.update(followUpPurpose="", triggerKeywords=[])
        single = capture(r, item)
        single.update(origin="service", gatewayConnected=True)
        single["calls"][0].update(origin="service", version="synthetic-v1")
        single["loop"] = probe.classify_loop(single)
        for result, status in ((single, "skipped"), (dict(single, loop="failed"), "failures"),
                               (isolated_record(self, EXTRA[6]), "completed")):
            entry = integration.AuthorizedRun("test_real_model")
            stub = Mock()
            stub.adapter.ports.origin = Origin.SERVICE
            entry.prepare_case = Mock(return_value={"agent": stub})
            entry.record_result = Mock()
            with patch.object(integration, "run_case", return_value=dict(result, gatewayConnected=True)):
                outcome = entry.run()
            self.assertFalse(outcome.errors)
            self.assertEqual(len(outcome.skipped), int(status == "skipped"))
            self.assertEqual(len(outcome.failures), int(status == "failures"))
            self.assertNotIn("proposal", entry.prepare_case.call_args.args[0])
            entry.record_result.assert_called_once()
