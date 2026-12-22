"""P0-A-02 进程内边界测试。所有数据和服务均为测试替身，无外部连接。"""

import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import Mock

from agent.contracts import GenerationRef, Policy, Question, Rejected, SessionSnapshot
from agent.ports import (
    AgentPorts, BankQuestion, BankRequest, ContextPort, ContextRequest, Evidence,
    Failure, HistoryMessage, InterviewContext, KnowledgePort, KnowledgeRequest,
    LLMPort, ModelCall, ModelRequest, Origin, PortError, QuestionBank, QuestionPort,
    RawModelResponse, Retrieval, Source,
)
from agent.state_machine import initial_state, propose


DOUBLE = Origin.TEST_DOUBLE
JAVA = "java-backend"
WEB = "web-frontend"
REF = GenerationRef("s1", 2, 1, "q1", JAVA, "g1")
CONTEXT = ContextRequest(REF, through_seq=2)
QUESTION = HistoryMessage(session_id="s1", job_id=JAVA, message_id="m1", seq=1,
                          role="interviewer", text="如何判断键存在？", at=1000,
                          question_id="q1", main_index=0, follow_up=False)
ANSWER = replace(QUESTION, message_id="m2", seq=2, role="candidate", at=1200,
                 text="用 containsKey 判断。\n", follow_up=None)
HISTORY = InterviewContext(origin=DOUBLE, scope=CONTEXT, history=(QUESTION, ANSWER),
                           summary="", main_index=0, follow_ups_used=0, remaining_ms=8000,
                           question_bank_version="bank-v1", rubric_version="rubric-v1")
CALL = ModelCall("s1", JAVA, "g1", "call-1")
TASK = ModelRequest(call=CALL, purpose="decision", template_version="test-v1",
                    system_text="合成任务", input_text=ANSWER.text, timeout_ms=500)
RAW = RawModelResponse(origin=DOUBLE, call=CALL, model_id="test-model",
                       raw_text='{"verificationStatus":"completed","score":100}', elapsed_ms=7,
                       input_tokens=10, output_tokens=5)
BANK = BankRequest(JAVA, "bank-v1")
ENTRY = BankQuestion(BANK, "q1", "技术知识", QUESTION.text, True)
SEARCH = KnowledgeRequest(session_id="s1", job_id=JAVA, question_id="q1",
                          query="containsKey", top_k=2, knowledge_version="kb-v1")
SOURCE = Source("doc1", "合成知识条目", "rev-2", "第 2 节，片段 4")
HIT = Evidence(evidence_id="k1", job_id=JAVA, knowledge_version="kb-v1",
               excerpt="测试片段", source=SOURCE, score=0.83)
RESULT = Retrieval(DOUBLE, SEARCH, "retrieval-1", (HIT,))


class PortsTests(unittest.TestCase):
    def setUp(self):
        self.context = Mock(spec_set=ContextPort, origin=DOUBLE)
        self.llm = Mock(spec_set=LLMPort, origin=DOUBLE)
        self.questions = Mock(spec_set=QuestionPort, origin=DOUBLE)
        self.knowledge = Mock(spec_set=KnowledgePort, origin=DOUBLE)
        self.context.read_context.return_value = HISTORY
        self.llm.generate.return_value = RAW
        self.questions.read_bank.return_value = QuestionBank(DOUBLE, BANK, (ENTRY,))
        self.knowledge.search.return_value = RESULT
        self.ports = AgentPorts(origin=DOUBLE, context=self.context, llm=self.llm,
                                questions=self.questions, knowledge=self.knowledge)

    def check_error(self, code, operation, request):
        with self.assertRaises(PortError) as caught:
            operation(request)
        self.assertIs(caught.exception.code, code)
        return caught.exception

    def test_i1_reads_fixed_version_and_preserves_exact_text(self):
        result = self.ports.read_context(CONTEXT)
        self.context.read_context.assert_called_once_with(CONTEXT)
        self.assertEqual(result.scope.ref.expected_version, 2)
        self.assertEqual(result.scope.through_seq, 2)
        self.assertEqual(result.history[-1].text, "用 containsKey 判断。\n")
        self.assertEqual(result.question_bank_version, BANK.question_bank_version)
        self.assertEqual(result.rubric_version, "rubric-v1")
        self.assertEqual(result.remaining_ms, 8000)
        with self.assertRaises(FrozenInstanceError):
            result.history[-1].text = "伪造回答"
        self.assertNotIn(ANSWER.text.strip(), repr(result))

    def test_skip_does_not_require_fabricated_answer(self):
        request = ContextRequest(replace(REF, generation_id="g-skip"), through_seq=1)
        self.context.read_context.return_value = replace(HISTORY, scope=request, history=(QUESTION,))
        self.assertEqual(self.ports.read_context(request).history, (QUESTION,))
        self.llm.generate.assert_not_called()

    def test_context_rejects_wrong_scope_even_for_identical_history(self):
        for key, value in (("session_id", "s2"), ("job_id", WEB), ("expected_version", 3),
                           ("turn", 2), ("question_id", "q2"), ("generation_id", "g2")):
            with self.subTest(field=key):
                other = ContextRequest(replace(REF, **{key: value}), 2)
                self.context.read_context.return_value = replace(HISTORY, scope=other)
                self.check_error(Failure.SCOPE_MISMATCH, self.ports.read_context, CONTEXT)
        self.context.read_context.return_value = HISTORY
        self.check_error(Failure.SCOPE_MISMATCH, self.ports.read_context, ContextRequest(REF, 3))

    def test_context_rejects_foreign_messages_inside_valid_envelope(self):
        for item in (replace(ANSWER, session_id="s2"), replace(ANSWER, job_id=WEB)):
            self.context.read_context.return_value = replace(HISTORY, history=(QUESTION, item))
            self.check_error(Failure.SCOPE_MISMATCH, self.ports.read_context, CONTEXT)

    def test_current_question_index_is_checked_without_rejecting_earlier_turns(self):
        ref = GenerationRef("s1", 4, 2, "q2", JAVA, "g2")
        scope = ContextRequest(ref, 3)
        current = replace(QUESTION, message_id="m3", seq=3, question_id="q2", main_index=1,
                          text="请说明接口设计。", at=1500)
        context = replace(HISTORY, scope=scope, main_index=1, history=(QUESTION, ANSWER, current))
        self.context.read_context.return_value = context
        self.assertEqual(self.ports.read_context(scope).history, (QUESTION, ANSWER, current))
        self.context.read_context.return_value = replace(context, history=(replace(current, main_index=0),))
        self.check_error(Failure.SCOPE_MISMATCH, self.ports.read_context, scope)
        self.context.read_context.return_value = replace(context, history=(replace(current, parent_question_id="q2"),))
        self.check_error(Failure.INVALID_RESPONSE, self.ports.read_context, scope)

    def test_context_rejects_future_duplicate_unordered_or_mutable_history(self):
        for items in ((QUESTION, replace(ANSWER, seq=3)), (ANSWER, QUESTION),
                      (QUESTION, replace(ANSWER, message_id="m1")), (QUESTION, QUESTION),
                      (replace(ANSWER, seq=True),), (replace(ANSWER, main_index=1),), [ANSWER]):
            with self.subTest(items=items):
                self.context.read_context.return_value = replace(HISTORY, history=items)
                self.check_error(Failure.INVALID_RESPONSE, self.ports.read_context, CONTEXT)

    def test_stale_context_stops_without_other_calls(self):
        self.context.read_context.side_effect = PortError(Failure.CONTEXT_STALE, request_id="ctx1")
        err = self.check_error(Failure.CONTEXT_STALE, self.ports.read_context, CONTEXT)
        self.assertEqual(err.request_id, "ctx1")
        self.assertFalse(err.retryable)
        self.context.read_context.assert_called_once_with(CONTEXT)
        self.questions.read_bank.assert_not_called()
        self.llm.generate.assert_not_called()
        self.knowledge.search.assert_not_called()

    def test_model_round_trip_preserves_metadata_and_untrusted_content(self):
        result = self.ports.generate(TASK)
        self.llm.generate.assert_called_once_with(TASK)
        self.assertEqual(self.llm.generate.call_args.args[0].input_text, ANSWER.text)
        self.assertEqual(result.raw_text, RAW.raw_text)
        self.assertEqual((result.model_id, result.call.call_id, result.elapsed_ms,
                          result.input_tokens, result.output_tokens), ("test-model", "call-1", 7, 10, 5))
        self.assertNotIn(RAW.raw_text, repr(result))
        self.assertNotIn(ANSWER.text.strip(), repr(TASK))
        # 即使模型自报核验通过，也不能把它当作会话动作提交给 A01。
        state = initial_state(JAVA, Question("q1", JAVA, 0, QUESTION.text), 1)
        policy = Policy(main_question_count=2, max_follow_ups_per_main=1, max_follow_ups_total=1,
                        min_follow_up_ms=10, min_main_ms=5, max_retries=1,
                        supports_pause=True, supports_skip=True)
        snapshot = SessionSnapshot(session_id="s1", guest_id="guest1", job_id=JAVA, state=state,
                                   policy=policy, remaining_ms=100)
        self.assertEqual(propose(snapshot, result), Rejected("unsupported_action"))
        self.assertEqual(snapshot.state.turn, 0)

    def test_model_output_is_not_parsed_or_marked_verified(self):
        self.llm.generate.return_value = replace(RAW, raw_text="  非 JSON\n", input_tokens=None)
        result = self.ports.generate(TASK)
        self.assertEqual(result.raw_text, "  非 JSON\n")
        self.assertIsNone(result.input_tokens)
        self.assertIs(result.origin, DOUBLE)

    def test_model_rejects_stale_attempt_and_foreign_task(self):
        for changes in (dict(session_id="s2"), dict(job_id=WEB), dict(task_id="g2"),
                        dict(call_id="previous")):
            self.llm.generate.return_value = replace(RAW, call=replace(CALL, **changes))
            self.check_error(Failure.SCOPE_MISMATCH, self.ports.generate, TASK)

    def test_model_timeout_is_not_retried_or_disclosed(self):
        self.llm.generate.side_effect = TimeoutError("private model input")
        err = self.check_error(Failure.MODEL_TIMEOUT, self.ports.generate, TASK)
        self.assertNotIn("private", str(err))
        self.llm.generate.assert_called_once_with(TASK)

    def test_model_failure_keeps_explicit_retry_hint_without_retrying(self):
        self.llm.generate.side_effect = PortError(Failure.MODEL_UNAVAILABLE, retryable=True,
                                                 request_id="req-failed")
        error = self.check_error(Failure.MODEL_UNAVAILABLE, self.ports.generate, TASK)
        self.assertEqual((error.retryable, error.request_id), (True, "req-failed"))
        self.llm.generate.assert_called_once_with(TASK)

    def test_job_and_bank_version_are_forwarded(self):
        web = BankRequest(WEB, "web-v2")
        web_item = BankQuestion(web, "q1", "场景", "渲染延迟如何排查？", True)
        entries = {BANK: ENTRY, web: web_item}
        self.questions.read_bank.side_effect = lambda req: QuestionBank(DOUBLE, req, (entries[req],))
        self.assertEqual(self.ports.read_bank(BANK).items, (ENTRY,))
        self.assertEqual(self.ports.read_bank(web).items, (web_item,))
        self.assertEqual([c.args[0] for c in self.questions.read_bank.call_args_list], [BANK, web])

    def test_wrong_bank_or_mixed_versions_are_rejected(self):
        for other in (BankRequest(WEB, "bank-v1"), BankRequest(JAVA, "bank-v2")):
            for result in (QuestionBank(DOUBLE, other, (ENTRY,)),
                           QuestionBank(DOUBLE, BANK, (ENTRY, replace(ENTRY, bank=other)))):
                self.questions.read_bank.return_value = result
                self.check_error(Failure.SCOPE_MISMATCH, self.ports.read_bank, BANK)

    def test_no_unpublished_duplicate_or_missing_bank(self):
        for items in ((replace(ENTRY, published=False),), (ENTRY, ENTRY)):
            self.questions.read_bank.return_value = QuestionBank(DOUBLE, BANK, items)
            self.check_error(Failure.INVALID_RESPONSE, self.ports.read_bank, BANK)
        self.questions.read_bank.return_value = QuestionBank(DOUBLE, BANK, ())
        self.check_error(Failure.BANK_UNAVAILABLE, self.ports.read_bank, BANK)

    def test_i3_preserves_evidence_and_source(self):
        result = self.ports.search(SEARCH)
        self.knowledge.search.assert_called_once_with(SEARCH)
        self.assertTrue(result.has_hits)
        self.assertEqual((result.retrieval_id, result.request.knowledge_version), ("retrieval-1", "kb-v1"))
        hit = result.items[0]
        self.assertEqual((hit.evidence_id, hit.excerpt, hit.score), ("k1", "测试片段", 0.83))
        self.assertEqual((hit.source.document_id, hit.source.title, hit.source.revision,
                          hit.source.locator), ("doc1", "合成知识条目", "rev-2", "第 2 节，片段 4"))

    def test_empty_result_and_retrieval_failure_are_distinct(self):
        self.knowledge.search.return_value = replace(RESULT, items=())
        result = self.ports.search(SEARCH)
        self.assertFalse(result.has_hits)
        self.assertEqual(result.items, ())
        self.knowledge.search.side_effect = PortError(Failure.RETRIEVAL_UNAVAILABLE, retryable=True)
        err = self.check_error(Failure.RETRIEVAL_UNAVAILABLE, self.ports.search, SEARCH)
        self.assertTrue(err.retryable)
        self.assertEqual(self.knowledge.search.call_count, 2)
        self.questions.read_bank.assert_not_called()

    def test_other_query_or_foreign_evidence_rejected(self):
        for changes in (dict(query="另一个查询"), dict(session_id="s2"), dict(question_id="q2"),
                        dict(job_id=WEB), dict(knowledge_version="kb-v2"), dict(top_k=1)):
            self.knowledge.search.return_value = replace(RESULT, request=replace(SEARCH, **changes))
            self.check_error(Failure.SCOPE_MISMATCH, self.ports.search, SEARCH)
        for item in (replace(HIT, job_id=WEB), replace(HIT, knowledge_version="kb-v2")):
            self.knowledge.search.return_value = replace(RESULT, items=(item,))
            self.check_error(Failure.SCOPE_MISMATCH, self.ports.search, SEARCH)

    def test_missing_source_or_invalid_hits_are_rejected(self):
        for key in ("document_id", "title", "locator", "revision"):
            hit = replace(HIT, source=replace(SOURCE, **{key: " "}))
            self.knowledge.search.return_value = replace(RESULT, items=(hit,))
            self.check_error(Failure.INVALID_RESPONSE, self.ports.search, SEARCH)
        for items in ((HIT, HIT), (replace(HIT, score=float("nan")),), (replace(HIT, evidence_id=""),),
                      (HIT, replace(HIT, evidence_id="k2"), replace(HIT, evidence_id="k3"))):
            self.knowledge.search.return_value = replace(RESULT, items=items)
            self.check_error(Failure.INVALID_RESPONSE, self.ports.search, SEARCH)

    def test_injected_provider_can_be_replaced_without_fallback(self):
        class Alternative:
            origin = DOUBLE

            def generate(self, request):
                return replace(RAW, call=request.call, raw_text="替身二")

        alternative = replace(self.ports, llm=Alternative())
        self.llm.generate.side_effect = ConnectionError()
        self.check_error(Failure.UNAVAILABLE, self.ports.generate, TASK)
        self.assertEqual(alternative.generate(TASK).raw_text, "替身二")
        self.llm.generate.assert_called_once_with(TASK)

    def test_service_mode_blocks_test_providers_before_dispatch(self):
        service = replace(self.ports, origin=Origin.SERVICE)
        for operation, request, provider in (
            (service.read_context, CONTEXT, self.context.read_context),
            (service.generate, TASK, self.llm.generate),
            (service.read_bank, BANK, self.questions.read_bank),
            (service.search, SEARCH, self.knowledge.search),
        ):
            self.check_error(Failure.ORIGIN_MISMATCH, operation, request)
            provider.assert_not_called()

    def test_result_origin_mismatch_is_rejected(self):
        self.llm.generate.return_value = replace(RAW, origin=Origin.SERVICE)
        self.check_error(Failure.ORIGIN_MISMATCH, self.ports.generate, TASK)

    def test_missing_provider_origin_is_rejected_before_dispatch(self):
        del self.knowledge.origin
        self.check_error(Failure.ORIGIN_MISMATCH, self.ports.search, SEARCH)
        self.knowledge.search.assert_not_called()

    def test_invalid_requests_never_reach_a_provider(self):
        for operation, request, provider in (
            (self.ports.read_context, replace(CONTEXT, through_seq=True), self.context.read_context),
            (self.ports.generate, replace(TASK, timeout_ms=0), self.llm.generate),
            (self.ports.read_bank, BankRequest("unknown", "bank"), self.questions.read_bank),
            (self.ports.search, replace(SEARCH, top_k=0), self.knowledge.search),
            (self.ports.search, replace(SEARCH, query=" "), self.knowledge.search),
        ):
            self.check_error(Failure.INVALID_REQUEST, operation, request)
            provider.assert_not_called()

    def test_malformed_payloads_cannot_be_consumed(self):
        for operation, request, provider, payload in (
            (self.ports.read_context, CONTEXT, self.context.read_context, replace(HISTORY, remaining_ms=-1)),
            (self.ports.generate, TASK, self.llm.generate, replace(RAW, elapsed_ms=True)),
            (self.ports.generate, TASK, self.llm.generate, replace(RAW, output_tokens=-1)),
            (self.ports.generate, TASK, self.llm.generate, {"score": 100}),
            (self.ports.read_bank, BANK, self.questions.read_bank, None),
            (self.ports.search, SEARCH, self.knowledge.search, replace(RESULT, retrieval_id="")),
        ):
            provider.return_value = payload
            self.check_error(Failure.INVALID_RESPONSE, operation, request)
