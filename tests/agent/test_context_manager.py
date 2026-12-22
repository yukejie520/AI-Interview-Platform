"""A03 从 A01 候选受理结果构造合成快照，经真实 A02 边界读取测试替身。"""

import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, replace
from unittest.mock import Mock

from agent.context_manager import CharacterBudget, ContextError, ContextManager, ContextTask
from agent.contracts import (
    CandidateTransition, GenerationFailed, GenerationRef, Modality, Policy, Question,
    Retry, SessionSnapshot, SessionState, Skip, Status, Submit, TurnRef, VoiceConfirmation,
)
from agent.ports import (
    AgentPorts, BankQuestion, BankRequest, ContextPort, ContextRequest, Failure,
    HistoryMessage, InterviewContext, KnowledgePort, LLMPort, Origin, PortError,
    QuestionBank, QuestionPort,
)
from agent.state_machine import propose


JAVA = "java-backend"
WEB = "web-frontend"
DOUBLE = Origin.TEST_DOUBLE
TEXT = "  我没有上线。\n    if (!ready) return;  🧪\n"
LARGE = CharacterBudget(100_000)


class ContextManagerTests(unittest.TestCase):
    def setUp(self):
        self.source = Mock(spec_set=ContextPort, origin=DOUBLE)
        self.bank = Mock(spec_set=QuestionPort, origin=DOUBLE)
        self.ports = AgentPorts(origin=DOUBLE, context=self.source, questions=self.bank,
                                llm=Mock(spec_set=LLMPort, origin=DOUBLE),
                                knowledge=Mock(spec_set=KnowledgePort, origin=DOUBLE))
        self.manager = ContextManager(self.ports)
        self.prepare()

    def tearDown(self):
        self.ports.llm.generate.assert_not_called()
        self.ports.knowledge.search.assert_not_called()

    def prepare(self, *, job=JAVA, earlier=(), follow=False, skip=False, voice=False, text=TEXT):
        """已发布主问题 q，先前主问题 old0..n，可选子题 f。"""
        messages = []
        asked = set()

        def emit(qid, role, body, index, parent=None):
            seq = len(messages) + 1
            messages.append(HistoryMessage(session_id="s", job_id=job, message_id=f"m{seq}",
                                           seq=seq, at=seq * 1000, role=role, text=body,
                                           question_id=qid, main_index=index,
                                           follow_up=parent is not None, parent_question_id=parent))
            asked.add(qid)

        for index, old in enumerate(earlier):
            emit(f"old{index}", "interviewer", f"旧问题{index}", index)
            emit(f"old{index}", "candidate", old, index)
        index = len(earlier)
        main = "你负责过什么？"
        emit("q", "interviewer", main, index)
        if follow:
            emit("q", "candidate", "我只参与测试，没有负责上线。", index)
            emit("f", "interviewer", "你如何验证？", index, "q")
        last = messages[-1]
        current = Question(last.question_id, job, index, last.text, last.parent_question_id)
        policy = Policy(main_question_count=index + 1, max_follow_ups_per_main=1,
                        max_follow_ups_total=index + 1, min_follow_up_ms=100,
                        min_main_ms=50, max_retries=1, supports_skip=True, supports_pause=True)
        state = SessionState(Status.AWAITING_ANSWER, last.seq, current, frozenset(asked),
                             answered=len(asked) - 1, follow_ups_used=int(follow))
        ref = TurnRef("s", state.version, state.turn, current.question_id)
        confirmation = None
        if skip:
            command = Skip(ref, "g")
        else:
            emit(current.question_id, "candidate", text, index, current.parent_question_id)
            if voice:
                confirmation = VoiceConfirmation(ref, "guest", "cf", "asr", "audio", 2, text)
                command = Submit(ref, "g", messages[-1].message_id, Modality.VOICE, text,
                                 confirmation_id="cf")
            else:
                command = Submit(ref, "g", messages[-1].message_id, Modality.TEXT,
                                 text, original_text=text)
        before = SessionSnapshot(session_id="s", guest_id="guest", job_id=job,
                                 policy=policy, state=state, remaining_ms=8000, confirmation=confirmation)
        candidate = propose(before, command)
        self.assertIsInstance(candidate, CandidateTransition)
        state = candidate.projected
        self.snapshot = replace(before, state=state, confirmation=None)
        request = ContextRequest(GenerationRef("s", state.version, state.turn,
                                               current.question_id, job, "g"), messages[-1].seq)
        self.task = ContextTask(request, "skip" if skip else "answer", state.generation.answer, 1)
        self.history = tuple(messages)
        self.context = InterviewContext(origin=DOUBLE, scope=request, history=self.history,
                                        summary="", main_index=index, follow_ups_used=int(follow),
                                        remaining_ms=7900, question_bank_version="b2", rubric_version="r3")
        self.source.read_context.return_value = self.context
        bank = BankRequest(job, "b2")
        self.entry = BankQuestion(bank, "q", "项目经历深挖", main, True)
        self.bank.read_bank.return_value = QuestionBank(DOUBLE, bank, (self.entry,))

    def build(self, budget=LARGE, **options):
        return self.manager.build(self.snapshot, self.task, budget, **options)

    def change(self, **changes):
        self.source.read_context.return_value = replace(self.context, **changes)

    def rejected(self, reason, budget=LARGE, **options):
        with self.assertRaises(ContextError) as caught:
            self.build(budget, **options)
        self.assertEqual(caught.exception.reason, reason)
        self.assertNotIn(TEXT.strip(), str(caught.exception))

    def port_rejected(self, code):
        with self.assertRaises(PortError) as caught:
            self.build()
        self.assertIs(caught.exception.code, code)

    def test_text_keeps_task_identity_versions_and_single_answer(self):
        window = self.build()
        self.source.read_context.assert_called_once_with(self.task.scope)
        self.bank.read_bank.assert_called_once_with(BankRequest(JAVA, "b2"))
        self.assertEqual(window.context.scope, ContextRequest(GenerationRef("s", 2, 1, "q", JAVA, "g"), 2))
        self.assertEqual((window.context.question_bank_version, window.context.rubric_version,
                          window.context.remaining_ms, window.context.follow_ups_used), ("b2", "r3", 7900, 0))
        self.assertEqual((window.category, window.max_follow_ups, window.action),
                         ("项目经历深挖", 1, "answer"))
        self.assertEqual(window.context.history, self.history)
        self.assertIs(window.current.question, self.history[0])
        self.assertIs(window.current.answer, self.history[1])
        self.assertIsNone(window.parent)
        self.assertIs(window.context.origin, DOUBLE)

    def test_voice_and_text_share_evidence_without_exporting_confirmation(self):
        typed = self.build()
        self.prepare(voice=True)
        # I2 合同没有 confirmationId，服务端已在受理时检查。
        self.task = replace(self.task, answer=replace(self.task.answer, confirmation_id=None))
        spoken = self.build()
        self.assertEqual(spoken.context, typed.context)
        self.assertEqual((spoken.modality, typed.modality), (Modality.VOICE, Modality.TEXT))
        self.assertEqual(spoken.current.answer.text, TEXT)
        self.assertNotIn("confirmation_id", repr(spoken))
        self.task = replace(self.task, answer=replace(self.task.answer, confirmation_id="other"))
        self.rejected("accepted_answer_mismatch")

    def test_voice_without_authoritative_confirmation_stops_before_read(self):
        self.prepare(voice=True)
        state = self.snapshot.state
        missing = replace(state.generation.answer, confirmation_id=None)
        generation = replace(state.generation, answer=missing)
        self.snapshot = replace(self.snapshot, state=replace(state, generation=generation))
        self.rejected("inactive_snapshot")
        self.source.read_context.assert_not_called()

    def test_skip_has_no_answer_or_extra_message(self):
        self.prepare(skip=True, job=WEB)
        result = self.build()
        self.assertEqual(result.action, "skip")
        self.assertEqual(result.context.scope.through_seq, 1)
        self.assertIsNone(result.current.answer)
        self.assertIsNone(result.modality)
        self.assertEqual(result.context.history, self.history)
        self.bank.read_bank.assert_called_once_with(BankRequest(WEB, "b2"))

    def test_skip_rejects_candidate_message_and_forged_task_answer(self):
        original = self.task
        self.prepare(skip=True)
        self.task = replace(self.task, answer=original.answer)
        self.rejected("skip_mismatch")
        self.task = replace(self.task, scope=original.scope, answer=None)
        fake = replace(self.history[0], role="candidate", seq=2, message_id="m2")
        self.change(scope=original.scope, history=self.history + (fake,))
        self.rejected("unexpected_skip_answer")

    def test_three_audit_gaps_pass_transport_but_fail_task_checks(self):
        q, a = self.history
        extended = replace(self.task.scope, through_seq=3)
        self.task = replace(self.task, scope=extended)
        for history, reason in (
            ((), "empty_history"),
            ((a,), "missing_current_question"),
            ((q, a, replace(a, seq=3, message_id="other")), "ambiguous_answer"),
        ):
            with self.subTest(reason=reason):
                self.change(scope=extended, history=history)
                self.assertEqual(self.ports.read_context(extended).history, history)
                self.rejected(reason)
        self.bank.read_bank.assert_not_called()

    def test_missing_answer_or_summary_as_substitute(self):
        self.change(history=self.history[:1], summary=TEXT)
        self.rejected("missing_current_answer")
        self.change(history=(), summary="面试官与候选人已完成问答")
        self.rejected("empty_history")

    def test_mismatched_i1_message_id_question_and_exact_text(self):
        q, a = self.history
        for changes, reason in (
            (dict(message_id="another"), "answer_id_mismatch"),
            (dict(question_id="other"), "unknown_question"),
            (dict(text=TEXT.replace("没有", "")), "answer_text_mismatch"),
            (dict(text=TEXT.strip()), "answer_text_mismatch"),
        ):
            with self.subTest(reason=reason):
                self.change(history=(q, replace(a, **changes)))
                self.rejected(reason)
        self.change(history=(replace(q, text="另一个问题"), a))
        self.rejected("question_text_mismatch")

    def test_current_question_unique_and_before_answer(self):
        q, a = self.history
        self.change(history=(q, replace(q, seq=2, message_id="other")))
        self.rejected("ambiguous_question")
        self.change(history=(replace(a, seq=1), replace(q, seq=2)))
        self.rejected("answer_before_question")

    def test_system_tail_does_not_replace_accepted_answer(self):
        notice = replace(self.history[-1], role="system", question_id=None, text="系统提示",
                         message_id="notice", seq=3)
        self.task = replace(self.task, scope=replace(self.task.scope, through_seq=3))
        self.change(scope=self.task.scope, history=self.history + (notice,), summary="虚构经历")
        result = self.build()
        self.assertEqual(result.current.answer.message_id, "m2")
        self.assertEqual(result.context.history, self.history)
        self.assertTrue(result.summary_omitted)
        self.assertEqual(result.context.summary, "")
        self.assertEqual(result.omitted_messages, 1)

    def test_task_must_match_authoritative_generation_before_read(self):
        task = self.task
        for changes in (dict(session_id="other"), dict(job_id=WEB), dict(expected_version=1),
                        dict(turn=0), dict(generation_id="old"), dict(question_id="q2")):
            scope = replace(task.scope, ref=replace(task.scope.ref, **changes))
            self.task = replace(task, scope=scope)
            self.rejected("task_mismatch")
        for changes in (dict(message_id="m3"), dict(question_id="other"),
                        dict(final_text="已上线"), dict(modality=Modality.VOICE)):
            self.task = replace(task, answer=replace(task.answer, **changes))
            self.rejected("accepted_answer_mismatch")
        self.task = replace(task, action="skip", answer=None)
        self.rejected("answer_required")
        self.source.read_context.assert_not_called()

    def test_inactive_or_invalid_snapshot_stops_before_read(self):
        for status in (Status.GENERATION_FAILED, Status.ENDED):
            state = replace(self.snapshot.state, status=status)
            self.snapshot = replace(self.snapshot, state=state)
            self.rejected("inactive_snapshot")
        self.source.read_context.assert_not_called()

    def test_task_limit_cannot_exceed_policy(self):
        self.prepare(earlier=("旧答",))
        for value in (2, 999):
            with self.subTest(value=value):
                self.task = replace(self.task, max_follow_ups=value)
                self.rejected("follow_up_limit_mismatch")
        self.source.read_context.assert_not_called()

    def test_policy_caps_and_stricter_task_limit(self):
        policy = replace(self.snapshot.policy, max_follow_ups_per_main=2, max_follow_ups_total=1)
        self.snapshot = replace(self.snapshot, policy=policy)
        self.task = replace(self.task, max_follow_ups=2)
        self.rejected("follow_up_limit_mismatch")
        self.snapshot = replace(self.snapshot, policy=replace(policy, max_follow_ups_total=2))
        self.assertEqual(self.build().max_follow_ups, 2)
        self.task = replace(self.task, max_follow_ups=0)
        self.assertEqual(self.build().max_follow_ups, 0)

    def test_spent_session_budget_cannot_be_reused(self):
        self.prepare(follow=True)
        self.assertEqual(self.build().max_follow_ups, 0)

    def test_conflicting_historical_main_indices_fail_before_trimming(self):
        self.prepare(earlier=("旧答一", "旧答二"))
        for index in (0, 2):
            with self.subTest(index=index):
                history = list(self.history)
                history[2] = replace(history[2], main_index=index)
                history[3] = replace(history[3], main_index=index)
                self.change(history=tuple(history))
                self.rejected("main_index_conflict", CharacterBudget(0))
        self.bank.read_bank.assert_not_called()

    def test_main_order_uses_question_seq_even_with_missing_indices(self):
        self.prepare(earlier=("a", "b"))
        self.change(history=tuple(replace(m, main_index=1-i//2) if i < 4 else m
                                  for i, m in enumerate(self.history)))
        self.rejected("main_index_out_of_order")
        self.prepare(earlier=("a", "b", "c"))
        history = list(self.history)
        for i, index in enumerate((None, 2, None, None, 0, None)):
            history[i] = replace(history[i], main_index=index)
        self.change(history=tuple(history))
        self.rejected("main_index_out_of_order")

    def test_main_order_accepts_filtered_gaps_and_omitted_index(self):
        self.prepare(earlier=("a", "b", "c"), follow=True)
        for history in (self.history[:2] + self.history[4:],
                        tuple(replace(m, main_index=None) if m.question_id == "old1" else m
                              for m in self.history)):
            self.change(history=history)
            self.assertEqual(self.build().context.history, history)

    def test_current_index_reserved_even_when_only_old_answer_has_index(self):
        self.prepare(earlier=("旧答",), follow=True)
        history = tuple(replace(m, main_index=None) for m in self.history)
        self.change(history=history)
        self.assertEqual(self.build().context.history, history)
        self.change(history=(history[0], replace(history[1], main_index=1), *history[2:]))
        self.rejected("main_index_conflict")

    def test_out_of_scope_and_stale_i1(self):
        for changes in (dict(expected_version=1), dict(session_id="s2"), dict(job_id=WEB)):
            self.change(scope=replace(self.task.scope, ref=replace(self.task.scope.ref, **changes)))
            self.port_rejected(Failure.SCOPE_MISMATCH)
        for changes in (dict(session_id="s2"), dict(job_id=WEB)):
            self.change(history=(self.history[0], replace(self.history[1], **changes)))
            self.port_rejected(Failure.SCOPE_MISMATCH)
        self.source.read_context.side_effect = PortError(Failure.CONTEXT_STALE)
        self.port_rejected(Failure.CONTEXT_STALE)
        self.bank.read_bank.assert_not_called()

    def test_future_duplicate_and_out_of_order_messages(self):
        q, a = self.history
        for history in ((q, replace(a, seq=3)), (q, replace(a, message_id="m1")), (a, q), (q, q)):
            self.change(history=history)
            self.port_rejected(Failure.INVALID_RESPONSE)

    def test_progress_and_bank_must_match(self):
        self.change(follow_ups_used=1)
        self.rejected("progress_mismatch")
        self.change(question_bank_version="b3")
        self.port_rejected(Failure.SCOPE_MISMATCH)
        self.change()
        for changes in (dict(question_id="another"), dict(text="篡改题干")):
            item = replace(self.entry, **changes)
            self.bank.read_bank.return_value = QuestionBank(DOUBLE, self.entry.bank, (item,))
            self.rejected("main_question_not_in_bank")

    def test_retry_uses_new_version_and_task_but_original_message(self):
        original = self.task.scope
        failed = propose(self.snapshot, GenerationFailed(original.ref, True))
        self.snapshot = replace(self.snapshot, state=failed.projected)
        retry = propose(self.snapshot, Retry("s", failed.projected.version, "g", "retry"))
        self.snapshot = replace(self.snapshot, state=retry.projected, remaining_ms=7200)
        self.rejected("task_mismatch")
        self.source.read_context.assert_not_called()
        new_ref = replace(original.ref, expected_version=retry.projected.version, generation_id="retry")
        self.task = replace(self.task, scope=replace(original, ref=new_ref))
        self.change(scope=self.task.scope)
        result = self.build()
        self.assertEqual(result.context.scope.ref, GenerationRef("s", 4, 1, "q", JAVA, "retry"))
        self.assertEqual(result.context.remaining_ms, 7200)
        self.assertEqual(result.context.history, self.history)
        self.assertEqual(result.current.answer.message_id, "m2")

    def test_follow_up_keeps_parent_and_original_answer_even_when_skipped(self):
        for skip in (False, True):
            self.prepare(follow=True, skip=skip, earlier=("早先的内容",))
            required = self.build().required_chars
            result = self.build(CharacterBudget(required))
            self.assertEqual(result.context.history, self.history[2:])
            self.assertEqual(result.parent.question.question_id, "q")
            self.assertEqual(result.parent.answer.text, "我只参与测试，没有负责上线。")
            self.assertEqual(result.current.question.parent_question_id, "q")
            self.assertEqual(result.current.answer is None, skip)
            self.assertEqual(result.context.main_index, 1)
            self.assertEqual(result.context.follow_ups_used, 1)
            self.rejected("context_limit_exceeded", CharacterBudget(required - 1))

    def test_missing_parent_or_original_answer(self):
        self.prepare(follow=True)
        q, a, child, reply = self.history
        self.change(history=(a, child, reply))
        self.rejected("missing_parent_question")
        self.change(history=(q, child, reply), summary=a.text)
        self.rejected("missing_parent_answer")
        self.change(history=(q, a, replace(child, parent_question_id="unrelated"), reply))
        self.rejected("question_relation_mismatch")
        self.change(history=(q, replace(child, seq=2), replace(a, seq=3), reply))
        self.rejected("invalid_parent_order")

    def test_sparse_i1_uses_snapshot_parent_id_and_keeps_originals(self):
        self.prepare(follow=True, earlier=("另一题的原答",))
        history = tuple(replace(m, main_index=None, parent_question_id=None, follow_up=None)
                        for m in self.history)
        self.change(history=history)
        result = self.build(CharacterBudget(self.build().required_chars))
        self.assertEqual(result.context.history, history[2:])
        self.assertIs(result.parent.answer, history[3])
        self.assertIs(result.current.answer, history[5])
        self.assertIsNone(result.current.question.parent_question_id)

    def test_recent_complete_turns_preferred_and_order_preserved(self):
        self.prepare(earlier=("旧内容" * 30,) * 60)
        budget = CharacterBudget(self.build().required_chars + 700)
        window = self.build(budget)
        self.assertEqual(window.context.history, self.history[-4:])
        self.assertLessEqual(window.used_chars, budget.limit)
        self.assertEqual(window.omitted_messages, 118)
        self.assertEqual(window, self.build(budget))

    def test_required_older_answer_pins_its_question_and_cannot_be_dropped(self):
        self.prepare(earlier=("我没有使用 Redis", "近期但可选的消息"))
        pins = frozenset({"m2"})
        minimal = self.build(required_message_ids=pins).required_chars
        result = self.build(CharacterBudget(minimal), required_message_ids=pins)
        self.assertEqual(result.context.history, self.history[:2] + self.history[-2:])
        self.rejected("context_limit_exceeded", CharacterBudget(minimal - 1), required_message_ids=pins)
        self.rejected("missing_required_evidence", required_message_ids=frozenset({"absent"}))

    def test_old_follow_up_stays_with_main_and_conflicting_parent_is_rejected(self):
        self.prepare(earlier=("主答", "追答", "其他主答"))
        msgs = list(self.history)
        for i in (2, 3):
            msgs[i] = replace(msgs[i], main_index=0, parent_question_id="old0", follow_up=True)
        for i in (4, 5, 6, 7):
            msgs[i] = replace(msgs[i], main_index=msgs[i].main_index - 1)
        state = self.snapshot.state
        state = replace(state, current=replace(state.current, main_index=2), follow_ups_used=1)
        self.snapshot = replace(self.snapshot, state=state)
        self.change(history=tuple(msgs), main_index=2, follow_ups_used=1)
        pins = frozenset({"m4"})
        minimum = self.build(required_message_ids=pins).required_chars
        kept = self.build(CharacterBudget(minimum), required_message_ids=pins)
        self.assertEqual(kept.context.history, tuple(msgs[:4] + msgs[6:]))
        trimmed = self.build(CharacterBudget(self.build().required_chars))
        self.assertEqual(trimmed.context.history, tuple(msgs[6:]))
        msgs[3] = replace(msgs[3], parent_question_id="old2")
        self.change(history=tuple(msgs), main_index=2, follow_ups_used=1)
        self.rejected("question_relation_mismatch", required_message_ids=pins)

    def test_long_answer_exact_character_boundary_with_output_reserve(self):
        self.prepare(text=TEXT * 500)
        window = self.build()
        payload = {**asdict(window.context), "origin": DOUBLE.value, "action": "answer",
                   "category": self.entry.category, "max_follow_ups": 1, "modality": "text"}
        measured = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        self.assertEqual(window.used_chars, measured)
        exact = self.build(CharacterBudget(measured + 10, reserved=10))
        self.assertEqual(exact.current.answer.text, TEXT * 500)
        self.rejected("context_limit_exceeded", CharacterBudget(measured + 9, reserved=10))
        self.rejected("context_limit_exceeded", CharacterBudget(0))

    def test_invalid_budgets(self):
        for limit, reserved in ((True, 0), (-1, 0), (1, 2), (1, -1), (5.5, 0)):
            with self.assertRaises(ValueError):
                CharacterBudget(limit, reserved)

    def test_originals_immutable_and_not_leaked_by_repr(self):
        self.prepare(follow=True, earlier=("较早原文",))
        original = deepcopy((self.snapshot, self.task, self.context))
        window = self.build(CharacterBudget(self.build().required_chars))
        self.assertEqual((self.snapshot, self.task, self.context), original)
        self.assertEqual(self.context.history, self.history)
        self.assertEqual(window.current.answer.text, TEXT)
        self.assertNotIn("没有上线", repr(window))
        with self.assertRaises(FrozenInstanceError):
            window.current.answer.text = "更改"
