"""从真实 A03/A04 构建本轮范围，验证模型草稿能做什么、不能做什么。"""

import json
import unittest
from dataclasses import FrozenInstanceError, replace

import test_context_manager as a03
from agent.contracts import Decision, ModelSuggestion, Rejected
from agent.decision import DecisionError, InterviewDecision
from agent.ports import Evidence, KnowledgeRequest, Retrieval, Source
from agent.prompt_manager import PromptManager
from agent.state_machine import propose


def follow(**changes):
    return {"messageId": "m2", "suggestedAction": "follow_up", "coverage": ["参与测试"],
            "gaps": ["验证方式"], "triggerKeywords": ["测试"], "followUpPurpose": "澄清职责",
            "proposedText": "你如何验证结果？", "knowledgeRefs": [], **changes}


def advance(**changes):
    return follow(suggestedAction="next_question", triggerKeywords=[], followUpPurpose="",
                  proposedText="", **changes)


def knowledge():
    request = KnowledgeRequest(session_id="s", job_id=a03.JAVA, question_id="q",
                               query="验证", top_k=2, knowledge_version="kb-1")
    evidence = Evidence(evidence_id="e1", job_id=a03.JAVA, knowledge_version="kb-1",
                        excerpt="合成片段", source=Source("doc", "标题", "r1", "段落1"), score=0.8)
    return Retrieval(a03.DOUBLE, request, "read-1", (evidence,))


class Example:
    """仅在测试中组合已审核的合成会话与提示模板。"""

    def __init__(self, case, *, retrieval=None, limit=1, remaining=8000, **options):
        f = a03.ContextManagerTests()
        f.setUp()
        case.addCleanup(f.tearDown)
        f.prepare(**{"text": "我没有负责上线，只参与测试。", **options})
        f.task = replace(f.task, max_follow_ups=limit)
        self.snapshot = f.snapshot = replace(f.snapshot, remaining_ms=remaining)
        self.window = f.build()
        self.ports = f.ports
        self.prompts = PromptManager(origin=a03.DOUBLE)
        self.request = self.prompts.build(self.window, call_id="call-1", timeout_ms=400,
                                          budget=a03.LARGE, retrieval=retrieval)
        self.retrieval = retrieval

    def bind(self, **changes):
        args = dict(request=self.request, window=self.window, prompts=self.prompts,
                    retrieval=self.retrieval)
        return InterviewDecision(**{**args, **changes})


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.example = Example(self)
        self.bound = self.example.bind()

    def rejected(self, reason, data, bound=None):
        with self.assertRaises(DecisionError) as caught:
            (bound or self.bound).candidate(data)
        self.assertEqual(str(caught.exception), reason)

    def test_both_jobs_project_only_an_untrusted_suggestion(self):
        for job in (a03.JAVA, a03.WEB):
            ex = Example(self, job=job)
            advice = ex.bind().candidate(follow())
            self.assertEqual(advice.suggestion, ModelSuggestion(
                "m2", Decision.FOLLOW_UP, "你如何验证结果？", ("测试",)))
            self.assertEqual((advice.coverage, advice.gaps, advice.follow_up_purpose),
                             (("参与测试",), ("验证方式",), "澄清职责"))
            for action in (advice, advice.suggestion):
                self.assertEqual(propose(ex.snapshot, action), Rejected("unsupported_action"))

    def test_next_has_no_generated_question(self):
        candidate = self.bound.candidate(advance())
        self.assertEqual(candidate.suggestion, ModelSuggestion("m2", Decision.NEXT_QUESTION, "", ()))
        self.assertEqual(candidate.follow_up_purpose, "")

    def test_next_cannot_smuggle_follow_up_fields(self):
        for key, value in (("followUpPurpose", "目的"), ("proposedText", "下一主问题"),
                           ("proposedText", "  "), ("triggerKeywords", ["测试"])):
            with self.subTest(field=key, value=value):
                reason = "invalid_keyword_count" if key == "triggerKeywords" else "unexpected_follow_up_content"
                self.rejected(reason, {**advance(), key: value})

    def test_reject_blank_or_missing_follow_up_parts(self):
        self.rejected("invalid_keyword_count", follow(triggerKeywords=[]))
        for value in ("", " \n", "\u200b"):
            self.rejected("blank_text", follow(proposedText=value))
            self.rejected("blank_text", follow(followUpPurpose=value))
            self.rejected("blank_text", follow(messageId=value))
            self.rejected("invalid_string_array", follow(triggerKeywords=[value]))

    def test_only_current_message_can_support_keywords(self):
        bound = Example(self, earlier=("我使用了 Redis",)).bind()
        self.rejected("answer_id_mismatch", follow(messageId="m2"), bound)
        self.rejected("answer_id_mismatch", follow(messageId="m3"), bound)
        self.rejected("unsupported_trigger", follow(messageId="m4", triggerKeywords=["Redis"]), bound)
        self.rejected("unsupported_trigger", follow(messageId="m4", triggerKeywords=["测试", "缓存"]), bound)
        self.assertEqual(bound.candidate(follow(messageId="m4")).suggestion.message_id, "m4")

    def test_keyword_does_not_prove_positive_experience(self):
        # “上线”确实存在，却不能证明独立负责上线。此候选仍须独立语义核验。
        draft = self.bound.candidate(follow(triggerKeywords=["上线"], proposedText="你如何独立上线？"))
        self.assertIn("没有负责上线", self.example.window.current.answer.text)
        self.assertEqual(draft.suggestion.trigger_keywords, ("上线",))
        self.assertEqual(propose(self.example.snapshot, draft.suggestion), Rejected("unsupported_action"))
        self.rejected("unsupported_trigger", follow(triggerKeywords=["独立上线"]))

    def test_voice_uses_exact_confirmed_text(self):
        bound = Example(self, voice=True, text="没有\n用过 Redis。").bind()
        words = ["没有\n用过 Redis"]
        self.assertEqual(bound.candidate(follow(triggerKeywords=words)).suggestion.trigger_keywords,
                         tuple(words))
        self.rejected("unsupported_trigger", follow(triggerKeywords=["没有用过 Redis"]), bound)

    def test_budget_time_and_nested_follow_up_prohibited(self):
        for options in (dict(limit=0), dict(remaining=0), dict(follow=True),
                        dict(follow=True, earlier=("早先回答",))):
            with self.subTest(options=options):
                ex = Example(self, **options)
                message_id = ex.window.current.answer.message_id
                bound = ex.bind()
                self.rejected("action_not_allowed", follow(messageId=message_id), bound)
                self.assertEqual(bound.candidate(advance(messageId=message_id)).suggestion.suggested_action,
                                 Decision.NEXT_QUESTION)

    def test_skip_has_no_decision(self):
        skipped = Example(self, skip=True)
        self.assertIsNone(skipped.request)
        with self.assertRaisesRegex(DecisionError, "answer_required"):
            skipped.bind(request=self.example.request)

    def test_authoritative_time_threshold_in_prompt_and_decision(self):
        for ms in (0, 1, 99, 100, 101):
            with self.subTest(ms=ms):
                ex = Example(self, remaining=ms)
                actions = json.loads(ex.request.input_text)["task"]["allowedActions"]
                self.assertEqual("follow_up" in actions, ms >= ex.snapshot.policy.min_follow_up_ms)
                if ms < 100:
                    self.rejected("action_not_allowed", follow(), ex.bind())
                else:
                    self.assertEqual(ex.bind().candidate(follow()).suggestion.suggested_action,
                                     Decision.FOLLOW_UP)

    def test_refuse_ready_to_end_and_non_actions(self):
        for action in ("ready_to_end", "end", "pause", "FOLLOW_UP", True, None, {}, []):
            self.rejected("action_not_allowed", follow(suggestedAction=action))

    def test_every_field_required_and_unapproved_fields_blocked(self):
        payload = follow()
        for key in payload:
            self.rejected("missing_field", {k: v for k, v in payload.items() if k != key})
        for key in ("score", "verificationStatus", "verificationVerdict", "generationId",
                    "expectedVersion", "sessionId", "questionId", "published", "report", "nextQuestion"):
            self.rejected("unexpected_field", {**payload, key: "越权"})

    def test_invalid_collections_and_scalar_types(self):
        for name in ("coverage", "gaps", "triggerKeywords", "knowledgeRefs"):
            for value in ("字符串", None, {}, [True], [1], [None], [[]], [{"score": 1}], [" "]):
                self.rejected("invalid_string_array", follow(**{name: value}))
            self.rejected("duplicate_item", follow(**{name: ["测试", "测试"]}))
        for name in ("messageId", "followUpPurpose", "proposedText"):
            for value in (1, True, ["测试"], {}, None):
                self.rejected("invalid_string", follow(**{name: value}))

    def test_knowledge_must_be_in_actual_request(self):
        evidence = knowledge()
        bound = Example(self, retrieval=evidence).bind()
        self.assertEqual(bound.candidate(follow(knowledgeRefs=["e1"])).knowledge_refs, ("e1",))
        self.rejected("unknown_knowledge_ref", follow(knowledgeRefs=["e1", "e2"]), bound)
        self.rejected("unknown_knowledge_ref", follow(knowledgeRefs=["e1"]))
        empty = Example(self, retrieval=replace(evidence, items=())).bind()
        self.rejected("unknown_knowledge_ref", advance(knowledgeRefs=["e1"]), empty)

    def test_reject_foreign_and_substituted_retrieval_even_with_same_id(self):
        evidence = knowledge()
        ex = Example(self, retrieval=evidence)
        hit = evidence.items[0]
        for change in (dict(job_id=a03.WEB), dict(knowledge_version="kb-2"), dict(excerpt="换文")):
            with self.assertRaisesRegex(DecisionError, "request_mismatch"):
                ex.bind(retrieval=replace(evidence, items=(replace(hit, **change),)))
        another = replace(evidence, request=replace(evidence.request, knowledge_version="kb-2"),
                          items=(replace(hit, knowledge_version="kb-2"),))
        for result in (another, None, replace(evidence, retrieval_id="read-2"),
                       replace(evidence, request=replace(evidence.request, session_id="foreign"))):
            with self.assertRaisesRegex(DecisionError, "request_mismatch"):
                ex.bind(retrieval=result)

    def test_advice_not_aliased_or_logged(self):
        data = follow()
        result = self.bound.candidate(data)
        data["coverage"].clear()
        data["triggerKeywords"].append("杜撰")
        self.assertEqual(result.coverage, ("参与测试",))
        self.assertEqual(result.suggestion.trigger_keywords, ("测试",))
        with self.assertRaises(FrozenInstanceError):
            result.follow_up_purpose = "其他"
        self.assertNotIn("测试", repr(result))
        self.assertNotIn("上线", repr(self.bound))
