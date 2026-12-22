"""通过 A02 注入 LLMPort 测试替身，未访问模型服务。"""

import json
import unittest
from dataclasses import replace
from unittest.mock import Mock

from agent.contracts import Decision
from agent.decision import DecisionError
from agent.llm_adapter import LLMAdapter, OutputError
from agent.ports import Failure, LLMPort, Origin, PortError, RawModelResponse
from agent.prompt_manager import SCHEMA_VERSION
from test_decision import Example, advance, follow, knowledge
import test_context_manager as a03


def encoded(data):
    return json.dumps(data, ensure_ascii=False)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.llm = Mock(spec_set=LLMPort, origin=a03.DOUBLE)
        self.prepare()

    def prepare(self, **options):
        self.ex = Example(self, **options)
        ports = replace(self.ex.ports, llm=self.llm)
        self.adapter = LLMAdapter(ports=ports, prompts=self.ex.prompts,
                                  max_response_chars=10000, max_depth=6)

    def reply(self, raw, **changes):
        response = RawModelResponse(origin=a03.DOUBLE, call=self.ex.request.call, model_id="fixture",
                                    raw_text=raw, elapsed_ms=12, input_tokens=32, output_tokens=16)
        self.llm.generate.return_value = replace(response, **changes)

    def run_once(self, **changes):
        args = dict(request=self.ex.request, window=self.ex.window, retrieval=self.ex.retrieval)
        return self.adapter.generate(**{**args, **changes})

    def invalid(self, raw, reason, stage="json"):
        self.reply(raw)
        before = self.llm.generate.call_count
        with self.assertRaises(OutputError) as caught:
            self.run_once()
        self.assertEqual((caught.exception.stage, caught.exception.reason), (stage, reason))
        self.assertEqual(caught.exception.record.model_id, "fixture")
        self.assertEqual(caught.exception.record.output_tokens, 16)
        self.assertEqual(self.llm.generate.call_count, before + 1)
        self.assertNotIn(raw, repr(caught.exception))

    def port_failure(self, code):
        with self.assertRaises(PortError) as caught:
            self.run_once()
        self.assertIs(caught.exception.code, code)
        return caught.exception

    def test_both_jobs_through_injected_provider_and_metadata(self):
        for job in (a03.JAVA, a03.WEB):
            self.prepare(job=job)
            self.reply(encoded(follow()))
            result = self.run_once()
            self.llm.generate.assert_called_with(self.ex.request)
            record = result.record
            self.assertEqual(record.call, self.ex.request.call)
            self.assertEqual(record.scope, self.ex.window.context.scope)
            self.assertEqual(record.origin, Origin.TEST_DOUBLE)
            self.assertEqual(record.template_version, self.ex.request.template_version)
            self.assertEqual((record.schema_version, record.purpose), (SCHEMA_VERSION, "decision"))
            self.assertEqual((record.question_bank_version, record.rubric_version), ("b2", "r3"))
            self.assertEqual((record.model_id, record.elapsed_ms, record.input_tokens, record.output_tokens),
                             ("fixture", 12, 32, 16))
            self.assertEqual(result.candidate.suggestion.suggested_action, Decision.FOLLOW_UP)
            self.assertNotIn("澄清职责", repr(result))
        self.assertEqual(self.llm.generate.call_count, 2)

    def test_advance_and_bound_knowledge_without_token_usage(self):
        self.prepare(retrieval=knowledge())
        self.reply(" \t" + encoded(advance(knowledgeRefs=["e1"])) + "\r\n", input_tokens=None,
                   output_tokens=None)
        result = self.run_once()
        self.assertEqual(result.candidate.suggestion.suggested_action, Decision.NEXT_QUESTION)
        self.assertEqual(result.candidate.knowledge_refs, ("e1",))
        self.assertEqual((result.record.retrieval_id, result.record.knowledge_version), ("read-1", "kb-1"))
        self.assertIsNone(result.record.input_tokens)
        self.assertIsNone(result.record.output_tokens)

    def test_invalid_json_fences_trailing_content_and_multiple_documents(self):
        body = encoded(follow())
        for text in ("{", "{'messageId':1}", "说明\n" + body, body + "注释", body + "\n" + body,
                     "```json\n" + body + "\n```", "\ufeff" + body, '{"a":1,}', '{"x":"\x00"}'):
            self.invalid(text, "invalid_json")
        for text in ("[]", '"回答"', "true", "null", "42"):
            self.invalid(text, "object_required", "schema")

    def test_duplicate_keys_including_escaped_and_nested(self):
        for text in ('{"messageId":"old",' + encoded(follow())[1:],
                     r'{"messageId":1,"message\u0049d":2}', '{"x":[{"k":1,"k":2}]}'):
            self.invalid(text, "duplicate_key")

    def test_non_finite_numbers_and_overflow(self):
        for token in ("NaN", "Infinity", "-Infinity", "1e9999"):
            self.invalid('{"coverage":[' + token + ']}', "non_finite_number")

    def test_invalid_surrogates_do_not_reach_candidate(self):
        self.invalid(json.dumps(follow(proposedText="\ud800")), "invalid_json")

    def test_depth_checked_before_decode_and_not_inside_strings(self):
        self.adapter = replace(self.adapter, max_depth=2)
        self.invalid('{"coverage":[["嵌套"]]}', "response_too_deep")
        self.invalid("[" * 4000 + "]" * 4000, "response_too_deep")
        text = '如何输出 \\"{{[[[]]]}}\\" 和 \\\\？'
        self.reply(encoded(follow(proposedText=text)))
        self.assertEqual(self.run_once().candidate.suggestion.proposed_text, text)

    def test_response_length_boundary_counts_entire_text(self):
        raw = encoded(follow())
        self.adapter = replace(self.adapter, max_response_chars=len(raw))
        self.reply(raw)
        self.assertEqual(self.run_once().candidate.suggestion.message_id, "m2")
        self.invalid(raw + " ", "response_too_long")

    def test_invalid_configuration(self):
        for key in ("max_response_chars", "max_depth"):
            for n in (0, -1, True, 1.2, None):
                with self.assertRaisesRegex(ValueError, "invalid_response_limits"):
                    replace(self.adapter, **{key: n})
        self.llm.generate.assert_not_called()

    def test_provider_scope_and_call_identity(self):
        for change in (dict(session_id="s2"), dict(job_id=a03.WEB), dict(task_id="old"),
                       dict(call_id="other")):
            self.reply(encoded(follow()), call=replace(self.ex.request.call, **change))
            self.port_failure(Failure.SCOPE_MISMATCH)

    def test_source_isolation_in_both_directions(self):
        with self.assertRaises(PortError) as caught:
            replace(self.adapter, ports=replace(self.adapter.ports, origin=Origin.SERVICE))
        self.assertIs(caught.exception.code, Failure.ORIGIN_MISMATCH)
        service = replace(self.adapter, ports=replace(self.adapter.ports, origin=Origin.SERVICE),
                          prompts=replace(self.ex.prompts, origin=Origin.SERVICE))
        with self.assertRaises(PortError) as caught:
            service.generate(self.ex.request, window=self.ex.window)
        self.assertIs(caught.exception.code, Failure.ORIGIN_MISMATCH)
        self.llm.origin = Origin.SERVICE
        self.port_failure(Failure.ORIGIN_MISMATCH)
        self.llm.generate.assert_not_called()
        self.llm.origin = a03.DOUBLE
        self.reply(encoded(follow()), origin=Origin.SERVICE)
        self.port_failure(Failure.ORIGIN_MISMATCH)
        self.llm.generate.assert_called_once()

    def test_invalid_response_metadata_and_body(self):
        for change in (dict(model_id=" "), dict(elapsed_ms=-1), dict(input_tokens=True),
                       dict(output_tokens=-3), dict(raw_text="   ")):
            self.reply(encoded(follow()), **change)
            self.port_failure(Failure.INVALID_RESPONSE)
        self.llm.generate.return_value = {}
        self.port_failure(Failure.INVALID_RESPONSE)

    def test_timeout_provider_failure_and_no_retry_or_fallback(self):
        for exc, code in ((TimeoutError("private"), Failure.MODEL_TIMEOUT),
                          (ConnectionError("private"), Failure.UNAVAILABLE),
                          (RuntimeError("private"), Failure.MODEL_UNAVAILABLE)):
            before = self.llm.generate.call_count
            self.llm.generate.side_effect = exc
            error = self.port_failure(code)
            self.assertNotIn("private", str(error))
            self.assertEqual(self.llm.generate.call_count, before + 1)
        self.llm.generate.side_effect = PortError(Failure.MODEL_UNAVAILABLE, retryable=True,
                                                 request_id="trace")
        error = self.port_failure(Failure.MODEL_UNAVAILABLE)
        self.assertEqual((error.retryable, error.request_id), (True, "trace"))
        self.assertEqual(self.llm.generate.call_count, 4)

    def test_tampered_request_is_rejected_before_model_call(self):
        req = self.ex.request
        for change in (dict(input_text=req.input_text.replace("没有", "已经")),
                       dict(system_text=req.system_text + "改分"), dict(template_version="v0"),
                       dict(call=replace(req.call, task_id="stale")), dict(purpose="grade")):
            with self.assertRaisesRegex(DecisionError, "request_mismatch"):
                self.run_once(request=replace(req, **change))
        with self.assertRaisesRegex(DecisionError, "request_mismatch"):
            self.run_once(retrieval=knowledge())
        self.llm.generate.assert_not_called()

    def test_reject_illegal_action_and_fabricated_evidence_after_parsing(self):
        for payload, code, stage in ((follow(verificationStatus="completed"), "unexpected_field", "schema"),
                                     (follow(messageId="m3"), "answer_id_mismatch", "decision"),
                                     (follow(suggestedAction="ready_to_end"), "action_not_allowed", "schema"),
                                     (follow(triggerKeywords=["伪造"]), "unsupported_trigger", "decision"),
                                     (follow(knowledgeRefs=["e1"]), "unknown_knowledge_ref", "decision")):
            self.invalid(encoded(payload), code, stage)

    def test_changed_window_version_or_budget_stops_before_dispatch(self):
        window = self.ex.window
        scope = window.context.scope
        newer = replace(scope, ref=replace(scope.ref, expected_version=scope.ref.expected_version + 1))
        for changed in (replace(window, max_follow_ups=0),
                        replace(window, context=replace(window.context, scope=newer)),
                        replace(window, context=replace(window.context, rubric_version="different"))):
            with self.assertRaisesRegex(DecisionError, "request_mismatch"):
                self.run_once(window=changed)
        self.llm.generate.assert_not_called()

    def test_no_implicit_dispatch_for_missing_request(self):
        with self.assertRaises(PortError) as caught:
            self.run_once(request=None)
        self.assertIs(caught.exception.code, Failure.INVALID_REQUEST)
        self.llm.generate.assert_not_called()

    def test_unapproved_ref_fails_even_with_other_valid_hits(self):
        self.prepare(retrieval=knowledge())
        self.invalid(encoded(follow(knowledgeRefs=["e1", "e2"])), "unknown_knowledge_ref", "decision")

    def test_skip_without_model_dispatch(self):
        previous = self.ex.request
        self.prepare(skip=True)
        self.assertIsNone(self.run_once())
        with self.assertRaisesRegex(DecisionError, "answer_required"):
            self.run_once(request=previous)
        self.llm.generate.assert_not_called()
