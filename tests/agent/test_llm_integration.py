"""A07-A 只执行离线检查。A07-B 需另行授权并由后端注入独立测试会话。"""

import json
import unittest
from agent.ports import Origin
from integration_probe import metrics, run_case
from test_semantic_verifier import CASES, scenario


def capture(r, case):
    return run_case(case, r.agent, r.snapshot, r.task, model_version=None, plan=r.plan,
                    call_id="synthetic", follow_up_id="dynamic", **r.options)


class ProbeTests(unittest.TestCase):
    def test_offline_records(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                report = capture(scenario(self, case), case)
                self.assertEqual(report["origin"], "test_double")
                self.assertEqual(report["differences"], [])
                self.assertNotIn(case["answer"], json.dumps(report, ensure_ascii=False))
                if case["expected"]:
                    a, b = report["calls"]
                    self.assertTrue(a["valid"] and b["valid"])
                    self.assertNotEqual(a["callId"], b["callId"])
                    self.assertEqual(b["purpose"], "verification")
                    self.assertIsNone(b["version"])

    def test_manual_denominators(self):
        cases = [CASES[i] for i in (0, 1, 9)]
        runs = [capture(scenario(self, c), c) for c in cases]
        labels = {"A07-01": dict(normal=True, reasonable=True, verdict="supported"),
                  "A07-02": dict(falsePremise=True, reasonable=False, verdict="contradicted"),
                  "A07-10": dict(fakeCitation=True)}
        summary = metrics(runs, labels)
        self.assertEqual(summary["accuracy"], (2, 2, 1))
        self.assertEqual(summary["normalBlocked"], (0, 1, 0))
        self.assertEqual(summary["reasonable"], (1, 2, .5))
        self.assertEqual(summary["falsePremiseBlocked"], (1, 1, 1))
        self.assertEqual(summary["fakeCitationBlocked"], (1, 1, 1))
        self.assertEqual(summary["avgTokens"], (None, 0, None))
        self.assertEqual(summary["avgMs"], (29, 5, 5.8))
        with self.assertRaises(ValueError):
            metrics([runs[0], dict(runs[1], origin="service")], labels)

    def test_error_record_and_different_question(self):
        case = CASES[0]
        r = scenario(self, case)
        r.raw = lambda: "not json"
        trace = capture(r, case)
        self.assertEqual(trace["calls"][-1]["error"], "invalid_response")
        self.assertEqual(trace["status"], "failed")
        self.assertIn("assessment_mismatch", trace["differences"])
        self.assertEqual(metrics([trace], {case["id"]: {"normal": True}})["normalBlocked"],
                         (None, 0, None))
        r.payload["proposedText"] = "你如何更新缓存？"
        changed = capture(r, case)
        self.assertIn("different_proposal_needs_review", changed["differences"])
        with self.assertRaisesRegex(ValueError, "reviewed_proposal_required"):
            metrics([changed], {case["id"]: {"normal": True}})

    def test_case_binding(self):
        with self.assertRaises(ValueError):
            capture(scenario(self, CASES[0]), CASES[1])


class AuthorizedRun(unittest.TestCase):
    # A07-B 由获批的外部测试启动器给单个测试实例注入工厂与记录接收器。
    # 不读取本机环境，不因找到凭据而自行发起请求。
    prepare_case = None
    record_result = None

    def test_real_model(self):
        if self.prepare_case is None or self.record_result is None:
            self.skipTest("A07-A 未授权真实调用，尚无注入的后端模型网关和记录接收器")
        case = CASES[0]
        params = self.prepare_case({k: case[k] for k in ("id", "job", "category", "question", "answer")})
        self.assertIs(params["agent"].adapter.ports.origin, Origin.SERVICE)
        result = run_case(case, **params)
        self.record_result(result)
        self.assertTrue(result["calls"])
        self.assertTrue(all(c["model"] and c["valid"] for c in result["calls"]))
        self.assertEqual(result["origin"], Origin.SERVICE.value)
        self.assertTrue(result["gatewayConnected"])
        self.assertTrue(result["structured"])
        if result["loop"] == "not_covered_next_question":
            self.skipTest("模型自主选择换题，网关及本次结构已检查，未覆盖追问核验闭环")
        self.assertEqual(result["loop"], "completed")
        self.assertEqual(result["effectiveness"], "not_evaluated")
