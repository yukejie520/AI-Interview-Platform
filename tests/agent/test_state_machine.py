"""A01 纯规则测试。策略数值、确认记录和提交后的快照均为合成输入。"""

import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace

from agent.contracts import (
    AlreadyEnded, AppliedResult, CandidateTransition, Decision, End, GenerationFailed,
    GenerationRef, Modality, ModelSuggestion, OrchestratorDecision, Pause, Policy,
    Question, Rejected, Resume, Retry, SessionSnapshot, Skip, Status, Submit, TurnRef,
    VoiceConfirmation,
)
from agent.state_machine import initial_state, propose


JOB = "java-backend"
Q1 = Question("q1", JOB, 0, "如何判断键存在？")
FOLLOW = Question("q1f", JOB, 0, "如何区分键不存在与值为 null？", "q1")
Q2 = Question("q2", JOB, 1, "请说明你负责的接口。")
TEXT = "可以用 containsKey 判断。"
POLICY = Policy(main_question_count=2, max_follow_ups_per_main=1, max_follow_ups_total=1,
                min_follow_up_ms=100, min_main_ms=50, max_retries=1,
                supports_pause=True, supports_skip=True)


def start():
    return SessionSnapshot(session_id="s1", guest_id="guest", job_id=JOB, policy=POLICY,
                           remaining_ms=200, state=initial_state(JOB, Q1, version=1))


def turn_ref(s):
    return TurnRef(s.session_id, s.state.version, s.state.turn, s.state.current.question_id)


def answer(s, text=TEXT, gid="g1", mid="m2"):
    return Submit(turn_ref(s), gid, mid, Modality.TEXT, text, original_text=text)


def voice(s):
    text = "  我没有上线。\n"
    ref = turn_ref(s)
    verified = VoiceConfirmation(ref, s.guest_id, "cf1", "as1", "au1", 1, text)
    request = Submit(ref, "g1", "m2", Modality.VOICE, text, confirmation_id="cf1")
    return replace(s, confirmation=verified), request


def task_ref(s):
    return GenerationRef(s.session_id, s.state.version, s.state.turn,
                         s.state.current.question_id, s.job_id, s.state.generation.generation_id)


def follow(s):
    return OrchestratorDecision(task_ref(s), Decision.FOLLOW_UP, FOLLOW, ("containsKey",))


def next_main(s):
    return OrchestratorDecision(task_ref(s), Decision.NEXT_QUESTION, Q2)


def finish(s):
    return OrchestratorDecision(task_ref(s), Decision.READY_TO_END, None)


class StateMachineTests(unittest.TestCase):
    def setUp(self):
        self.s = start()

    def step(self, s, action):
        """仅在测试中模拟后端采纳，以便构造下一步输入。"""
        result = propose(s, action)
        self.assertIsInstance(result, CandidateTransition)
        self.assertEqual((result.session_id, result.expected_version), (s.session_id, s.state.version))
        self.assertEqual(result.projected.version, s.state.version + 1)
        return replace(s, state=result.projected, confirmation=None)

    def denied(self, s, action, reason):
        self.assertEqual(propose(s, action), Rejected(reason))

    def test_a01_01_text(self):
        s = self.step(self.s, answer(self.s))
        self.assertEqual((s.state.status, s.state.turn, s.state.answered, s.state.skipped),
                         (Status.GENERATING, 1, 1, 0))
        task = s.state.generation
        self.assertEqual((task.generation_id, task.answer.message_id, task.answer.question_id),
                         ("g1", "m2", "q1"))
        self.assertEqual((task.answer.modality, task.answer.final_text), (Modality.TEXT, TEXT))

    def test_a01_02_confirmed_voice(self):
        s, request = voice(self.s)
        self.assertEqual((s.state.turn, s.state.version), (0, 1))
        spoken = self.step(s, request)
        typed = self.step(self.s, answer(self.s, request.final_text))
        self.assertEqual(spoken.state.status, Status.GENERATING)
        record = spoken.state.generation.answer
        self.assertEqual((record.modality, record.confirmation_id, record.final_text),
                         (Modality.VOICE, "cf1", "  我没有上线。\n"))
        self.assertEqual(self.step(spoken, next_main(spoken)), self.step(typed, next_main(typed)))

    def test_a01_03_unconfirmed_voice(self):
        s, request = voice(self.s)
        self.denied(self.s, request, "voice_unconfirmed")
        self.denied(s, replace(request, confirmation_id=None), "voice_unconfirmed")
        self.denied(s, replace(request, final_text=request.final_text.strip()), "confirmation_mismatch")

    def test_a01_04_empty_answer(self):
        s, request = voice(self.s)
        for text in ("", "  \n\t", None):
            self.denied(s, answer(s, text), "invalid_answer")
            self.denied(s, replace(request, final_text=text), "invalid_answer")
        self.denied(s, replace(answer(s), original_text=" "), "invalid_text_input")

    def test_a01_05_stale_version(self):
        action = answer(self.s)
        self.denied(self.s, replace(action, ref=replace(action.ref, expected_version=0)),
                    "version_mismatch")
        self.denied(self.s, End("s1", 0, "user"), "version_mismatch")

    def test_a01_06_wrong_question_or_turn(self):
        ref = turn_ref(self.s)
        for action in (answer(self.s), Skip(ref, "g1")):
            self.denied(self.s, replace(action, ref=replace(ref, question_id="q2")), "question_mismatch")
            self.denied(self.s, replace(action, ref=replace(ref, turn=1)), "turn_mismatch")

    def test_a01_07_duplicate_while_generating(self):
        original = answer(self.s)
        s = self.step(self.s, original)
        self.denied(s, original, "version_mismatch")
        self.denied(s, answer(s), "not_awaiting_answer")
        self.denied(s, Skip(turn_ref(s), "g2"), "not_awaiting_answer")

    def test_a01_08_pause_resume(self):
        s, request = voice(self.s)
        paused = self.step(s, Pause("s1", 1))
        self.assertEqual(paused.state.status, Status.PAUSED)
        self.denied(paused, answer(paused), "not_awaiting_answer")
        resumed = self.step(paused, Resume("s1", 2))
        self.assertEqual(resumed.state, replace(s.state, version=3))
        self.denied(replace(resumed, confirmation=s.confirmation),
                    replace(request, ref=turn_ref(resumed)), "confirmation_mismatch")

    def test_a01_09_failure_and_retry_preserve_answer(self):
        s = self.step(self.s, answer(self.s))
        failed = self.step(s, GenerationFailed(task_ref(s), True))
        self.assertEqual(failed.state.status, Status.GENERATION_FAILED)
        retried = self.step(failed, Retry("s1", 3, "g1", "g2"))
        self.assertEqual(retried.state.status, Status.GENERATING)
        self.assertEqual(retried.state.generation.answer, s.state.generation.answer)
        self.assertEqual(retried.state.generation.retry_of, "g1")
        self.assertEqual(retried.state.generation.generation_id, "g2")
        self.assertEqual((retried.state.turn, retried.state.answered, retried.state.follow_ups_used),
                         (1, 1, 0))
        self.denied(retried, follow(s), "version_mismatch")
        self.assertEqual(self.step(retried, follow(retried)).state.follow_ups_used, 1)

    def test_a01_10_skip_main(self):
        s = self.step(self.s, Skip(turn_ref(self.s), "g1"))
        self.assertIsNone(s.state.generation.answer)
        self.assertEqual((s.state.turn, s.state.answered, s.state.skipped), (1, 0, 1))
        self.denied(s, follow(s), "skip_cannot_follow_up")
        self.assertEqual(self.step(s, next_main(s)).state.current, Q2)

    def test_a01_11_follow_and_skip_child(self):
        s = self.step(self.s, answer(self.s))
        child = self.step(s, follow(s))
        self.assertEqual(child.state.current, FOLLOW)
        self.assertEqual((child.state.turn, child.state.follow_ups_used), (1, 1))
        skipped = self.step(child, Skip(turn_ref(child), "g2"))
        self.assertIsNone(skipped.state.generation.answer)
        main = self.step(skipped, next_main(skipped))
        self.assertEqual((main.state.current.main_index, main.state.answered, main.state.skipped,
                          main.state.turn, main.state.follow_ups_used), (1, 1, 1, 2, 1))

    def test_a01_12_follow_up_limits(self):
        s = self.step(self.s, answer(self.s))
        for change in (dict(max_follow_ups_per_main=0), dict(max_follow_ups_total=0)):
            self.denied(replace(s, policy=replace(POLICY, **change)), follow(s),
                        "follow_up_budget_exhausted")
        short = replace(s, remaining_ms=99)
        self.denied(short, follow(short), "follow_up_budget_exhausted")
        self.assertEqual(self.step(short, next_main(short)).state.current, Q2)
        child = self.step(replace(s, remaining_ms=100), follow(s))
        child = self.step(child, answer(child, gid="g2", mid="m4"))
        nested = replace(FOLLOW, question_id="q1ff", parent_question_id="q1f")
        self.denied(child, replace(follow(child), next_question=nested), "invalid_follow_up")
        main = self.step(child, next_main(child))
        s2 = self.step(main, answer(main, gid="g3", mid="m6"))
        new = replace(FOLLOW, question_id="q2f", parent_question_id="q2", main_index=1)
        self.denied(s2, replace(follow(s2), next_question=new), "follow_up_budget_exhausted")

    def test_a01_13_ready_to_end(self):
        s = self.step(self.s, answer(self.s))
        self.denied(s, finish(s), "invalid_ready_to_end")
        main = self.step(s, next_main(s))
        last = self.step(main, answer(main, gid="g2", mid="m4"))
        for item in (last, replace(s, remaining_ms=0)):
            ready = self.step(item, finish(item))
            self.assertEqual(ready.state.status, Status.READY_TO_END)
            self.assertIsNone(ready.state.current)
            self.assertIsNone(ready.state.generation)
            self.assertEqual(ready.state.turn, item.state.turn)
            ended = self.step(ready, End("s1", ready.state.version, "completed"))
            self.assertEqual(ended.state.status, Status.ENDED)

    def test_a01_14_end_during_generation_blocks_late_results(self):
        s = self.step(self.s, answer(self.s))
        ended = self.step(s, End("s1", 2, "user"))
        self.assertEqual((ended.state.status, ended.state.answered), (Status.ENDED, 1))
        self.assertIsNone(ended.state.generation)
        for event in (follow(s), GenerationFailed(task_ref(s), True), Retry("s1", 3, "g1", "g2")):
            self.denied(ended, event, "session_ended")

    def test_a01_15_end_replay(self):
        end = End("s1", 1, "user")
        ended = self.step(self.s, end)
        self.assertEqual(propose(ended, end), AlreadyEnded("s1", 2))
        self.assertEqual(propose(ended, replace(end, expected_version=2)), AlreadyEnded("s1", 2))
        self.denied(ended, replace(end, session_id="s2"), "session_mismatch")

    def test_first_question_and_job_boundary(self):
        web = replace(Q1, job_id="web-frontend", text="什么是事件循环？")
        self.assertEqual(initial_state(web.job_id, web, 1).current, web)
        for q in (web, FOLLOW, Q2, replace(Q1, main_index=False)):
            self.assertEqual(initial_state(JOB, q, 1), Rejected("invalid_first_question"))
        self.assertEqual(initial_state(JOB, Q1, -1), Rejected("invalid_version"))

    def test_unknown_job_even_if_question_matches(self):
        unknown = replace(Q1, job_id="unknown")
        self.assertEqual(initial_state("unknown", unknown, 1), Rejected("unsupported_job"))
        bad = replace(self.s, job_id="unknown", state=replace(self.s.state, current=unknown))
        self.denied(bad, answer(bad), "invalid_snapshot")

    def test_retry_preserves_used_budget_and_configured_second_main_can_follow(self):
        s = replace(self.s, policy=replace(POLICY, max_follow_ups_total=2, max_retries=2))
        s = self.step(s, answer(s))
        s = self.step(s, follow(s))
        s = self.step(s, answer(s, gid="g2", mid="m4"))
        for new_id in ("g3", "g4"):
            previous = s.state.generation.generation_id
            s = self.step(s, GenerationFailed(task_ref(s), True))
            s = self.step(s, Retry("s1", s.state.version, previous, new_id))
            self.assertEqual((s.state.turn, s.state.follow_ups_used), (2, 1))
            self.assertEqual(s.state.generation.answer.message_id, "m4")
        s = self.step(s, next_main(s))
        s = self.step(s, answer(s, text="我负责查询接口。", gid="g5", mid="m6"))
        q = Question("q2f", JOB, 1, "怎样验证查询接口？", "q2")
        decision = OrchestratorDecision(task_ref(s), Decision.FOLLOW_UP, q, ("查询",))
        result = self.step(s, decision)
        self.assertEqual(result.state.follow_ups_used, 2)
        self.assertEqual(result.state.current, q)
        self.denied(result, decision, "version_mismatch")

    def test_determinism_immutable_and_distinct_results(self):
        s, action = voice(self.s)
        before = deepcopy((s, action))
        first = propose(s, action)
        self.assertEqual(first, propose(s, action))
        self.assertEqual((s, action), before)
        self.assertNotIsInstance(first, AppliedResult)
        self.denied(first, action, "invalid_snapshot")
        with self.assertRaises(FrozenInstanceError):
            s.state.answered = 1
        with self.assertRaises(FrozenInstanceError):
            first.projected.generation.answer.final_text = "changed"
        generating = self.step(s, action)
        suggestion = ModelSuggestion("m2", Decision.READY_TO_END, "", ())
        self.denied(generating, suggestion, "unsupported_action")
        self.denied(s, None, "unsupported_action")

    def test_voice_binding(self):
        s, request = voice(self.s)
        for changes in (dict(guest_id="another"), dict(task_id=""), dict(revision=-1),
                        dict(audio_id="local-2"), dict(audio_id="blob:test"), dict(confirmation_id="cf2"),
                        dict(ref=replace(request.ref, session_id="s2")),
                        dict(ref=replace(request.ref, question_id="q2")),
                        dict(ref=replace(request.ref, turn=1))):
            with self.subTest(changes=changes):
                other = replace(s, confirmation=replace(s.confirmation, **changes))
                self.denied(other, request, "confirmation_mismatch")
        self.denied(s, replace(request, original_text="手填"), "confirmation_mismatch")
        self.denied(s, replace(request, modality="voice"), "invalid_modality")
        self.denied(s, replace(answer(s), confirmation_id="cf1"), "invalid_text_input")

    def test_generation_identity_for_success_and_failure(self):
        s = self.step(self.s, answer(self.s))
        for event in (next_main(s), GenerationFailed(task_ref(s), False)):
            for key, value, reason in (
                ("session_id", "s2", "session_mismatch"), ("expected_version", 1, "version_mismatch"),
                ("question_id", "q2", "question_mismatch"), ("turn", 0, "turn_mismatch"),
                ("job_id", "web-frontend", "generation_mismatch"),
                ("generation_id", "stale", "generation_mismatch"),
            ):
                with self.subTest(field=key, event=type(event).__name__):
                    self.denied(s, replace(event, ref=replace(event.ref, **{key: value})), reason)

    def test_invalid_question_shapes_and_trigger_evidence(self):
        s = self.step(self.s, answer(self.s))
        for words in ((), ("Redis",), ("containsKey", "Redis")):
            self.denied(s, replace(follow(s), trigger_keywords=words), "unsupported_trigger")
        for q in (replace(FOLLOW, parent_question_id="q0"), replace(FOLLOW, main_index=1),
                  replace(FOLLOW, job_id="web-frontend"), replace(FOLLOW, text=" ")):
            self.denied(s, replace(follow(s), next_question=q), "invalid_follow_up")
        for q in (FOLLOW, replace(Q2, job_id="web-frontend"), replace(Q2, main_index=2)):
            self.denied(s, replace(next_main(s), next_question=q), "invalid_next_question")
        self.denied(s, replace(next_main(s), next_question=Q1), "repeated_question")
        self.denied(s, replace(next_main(s), next_question=None), "missing_question")
        self.denied(s, replace(follow(s), decision="follow_up"), "invalid_decision")
        self.denied(s, replace(follow(s), trigger_keywords=["containsKey"]), "invalid_keywords")
        expired = replace(s, remaining_ms=0)
        self.denied(expired, next_main(s), "invalid_next_question")
        self.denied(expired, replace(finish(s), next_question=Q2), "invalid_ready_to_end")

    def test_retry_bounds_and_skip_failure(self):
        s = self.step(self.s, answer(self.s))
        retriable = GenerationFailed(task_ref(s), True)
        retry = Retry("s1", 3, "g1", "g2")
        self.denied(self.step(s, replace(retriable, retryable=False)), retry, "not_retryable")
        skipped = self.step(self.s, Skip(turn_ref(self.s), "g1"))
        self.denied(self.step(skipped, retriable), retry, "not_retryable")
        failed = self.step(s, retriable)
        self.denied(failed, replace(retry, failed_generation_id="g0"), "generation_mismatch")
        self.denied(failed, replace(retry, new_generation_id="g1"), "invalid_generation_id")
        self.denied(replace(failed, remaining_ms=0), retry, "retry_budget_exhausted")
        retried = self.step(failed, retry)
        failed_again = self.step(retried, GenerationFailed(task_ref(retried), True))
        self.denied(failed_again, Retry("s1", 5, "g2", "g3"), "retry_budget_exhausted")

    def test_invalid_counters_versions_and_capabilities(self):
        s = self.s
        for value in (-1, True, 1.5, "1"):
            for field in ("max_follow_ups_total", "max_follow_ups_per_main", "max_retries",
                          "main_question_count", "min_follow_up_ms", "min_main_ms"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    replace(POLICY, **{field: value})
            for field in ("version", "answered", "skipped", "follow_ups_used"):
                bad = replace(s.state, **{field: value})
                self.denied(replace(s, state=bad), answer(s), "invalid_snapshot")
            self.denied(replace(s, remaining_ms=value), answer(s), "invalid_snapshot")
            self.denied(s, Pause("s1", value), "invalid_version")
        self.denied(s, Skip(replace(turn_ref(s), turn=False), "g1"), "turn_mismatch")
        for state in (replace(s.state, answered=1), replace(s.state, follow_ups_used=2),
                      replace(s.state, status=Status.GENERATING), replace(s.state, current=None)):
            self.denied(replace(s, state=state), answer(s), "invalid_snapshot")
        disabled = replace(s, policy=replace(POLICY, supports_skip=False, supports_pause=False))
        self.denied(disabled, Skip(turn_ref(s), "g1"), "skip_disabled")
        self.denied(disabled, Pause("s1", 1), "pause_disabled")
        self.denied(s, End("s1", 1, "model"), "invalid_end_reason")

    def test_state_action_matrix(self):
        # 用可到达的真实规则分支构造六态，逐格检查八种动作，S5 重放不算转移。
        waiting = self.s
        active = self.step(waiting, answer(waiting))
        paused = self.step(waiting, Pause("s1", 1))
        failed = self.step(active, GenerationFailed(task_ref(active), True))
        ready = self.step(replace(active, remaining_ms=0), finish(active))
        ended = self.step(active, End("s1", 2, "user"))
        allowed = {
            Status.AWAITING_ANSWER: {Submit, Skip, Pause, End},
            Status.PAUSED: {Resume, End},
            Status.GENERATING: {OrchestratorDecision, GenerationFailed, End},
            Status.GENERATION_FAILED: {Retry, End},
            Status.READY_TO_END: {End},
            Status.ENDED: set(),
        }
        self.assertEqual(set(allowed), set(Status))
        for s in (waiting, active, paused, failed, ready, ended):
            v = s.state.version
            ref = TurnRef("s1", v, s.state.turn, "q1")
            task = GenerationRef("s1", v, s.state.turn, "q1", JOB, "g1")
            actions = (replace(answer(waiting), ref=ref), Skip(ref, "g2"), Pause("s1", v),
                       Resume("s1", v), Retry("s1", v, "g1", "g2"), GenerationFailed(task, True),
                       replace(next_main(active), ref=task), End("s1", v, "user"))
            for action in actions:
                with self.subTest(status=s.state.status, action=type(action).__name__):
                    result = propose(s, action)
                    if type(action) in allowed[s.state.status]:
                        self.assertIsInstance(result, CandidateTransition)
                        if isinstance(action, End):
                            self.assertEqual(result.projected.status, Status.ENDED)
                    elif s is ended and isinstance(action, End):
                        self.assertIsInstance(result, AlreadyEnded)
                    else:
                        self.assertIsInstance(result, Rejected)
                        self.assertTrue(result.reason)
