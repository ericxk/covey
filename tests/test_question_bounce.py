"""问题卡退回 (core/question_gate.py, app/turns/question_bounce.py): a card of small choices whose recommended option says no
cost, or a new session's card about a plan not given yet, goes back to its turn once; a card of the five high-risk kinds
never does; and a second run never loses the first reply (core/reply_state.py START_GENERATION, HeldReplies)."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.world import UnifiedCase
from covey.app.turns import question_bounce
from covey.app.turns.question_bounce import HeldReplies
from covey.core import question_gate
from covey.core.harness import RunCallbacks, RunResult
from covey.core.reply_state import START_GENERATION, ReplyError, ReplyState
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import authorize_verified_reply, current_generation, observe_verified_reply
from covey.core.trace import ToolTrace


def choice(label, description, **extra):
    return {"id": "q1", "header": "做法", "question": "按哪种做？", "kind": "other",
            "options": [{"label": label, "description": description}, {"label": "另一种", "description": "慢一点"}], **extra}


class GateTest(unittest.TestCase):
    def test_a_small_choice_whose_recommended_option_says_no_cost_goes_back_with_its_label(self):
        bounce = question_gate.check([choice("先合主干再补文档（推荐）", "先合主干")])
        self.assertEqual(bounce.reasons, (question_gate.COST,))
        self.assertEqual(bounce.labels, ("先合主干再补文档",))
        self.assertIn("“先合主干再补文档”", bounce.prompt())
        self.assertIn("更新检查点 questions", bounce.prompt())
        self.assertIn("project_ask", bounce.prompt(question_gate.LEAD))
        self.assertNotIn("检查点", bounce.prompt(question_gate.LEAD))
        self.assertIn("同一个提问工具", bounce.prompt(question_gate.NATIVE))

    def test_a_cost_or_a_reason_in_the_description_lets_the_card_go(self):
        for words in ("不选的话文档会落后一版", "避免两个话题改同一处", "否则要返工两次"):
            with self.subTest(words=words):
                self.assertIsNone(question_gate.check([choice("先合主干（推荐）", words)]))

    def test_a_card_with_any_high_risk_question_or_one_the_owner_decides_goes_as_it_is(self):
        bare = choice("A（推荐）", "")
        for other in ({**bare, "id": "q2", "kind": "deploy"},
                      {**bare, "id": "q2", "question": "改完要不要部署到本机？"},
                      {**bare, "id": "q2", "kind": "owner_asked"},
                      {**bare, "id": "q2", "options": [{"label": "同意（推荐）", "grants_approval": True}]}):
            with self.subTest(other=other):
                self.assertIsNone(question_gate.check([bare, other]))

    def test_a_blocked_question_and_a_multiple_choice_are_not_looked_at(self):
        self.assertIsNone(question_gate.check([choice("A（推荐）", "", kind="blocked")]))
        self.assertIsNone(question_gate.check([choice("A（推荐）", "", multiple=True)]))
        self.assertIsNone(question_gate.check([choice("A（推荐）", "", multiSelect=True)]))

    def test_a_new_sessions_card_about_a_plan_not_given_goes_back_and_a_resumed_one_does_not(self):
        card = [choice("A（推荐）", "不选就要多等一天")]
        asked = "给我出个改造方案"
        self.assertEqual(question_gate.check(card, reply="先问两句。", request=asked, first_turn=True).reasons,
                         (question_gate.PLAN,))
        self.assertIsNone(question_gate.check(card, reply="先问两句。", request=asked, first_turn=False))
        self.assertIsNone(question_gate.check(card, reply="方案如下。" * 80, request=asked, first_turn=True))
        self.assertIsNone(question_gate.check(card, reply="先问两句。", request="帮我把这个 bug 修了", first_turn=True))
        long_details = "结论一句。\n<details><summary>明细</summary>\n" + "很长" * 400 + "\n</details>"
        self.assertEqual(question_gate.visible_chars(long_details), len("结论一句。"))


SID = "11111111-2222-4333-8444-555555555555"


class GenerationTest(unittest.TestCase):
    """The store and a second run count their None notifications from the same place, and the first reply stays the
    job's candidate until the second has one of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ctx = SimpleNamespace(state_dir=root / "state", workdir=root)
        self.ctx.state_dir.mkdir()
        self.job = make_job(job_id=7, message_id="om_bounce", chat_id="oc_1", topic_id="om_bounce")
        self.job.bridge_run_id = str(uuid.uuid4())
        self.publish = lambda reply: observe_verified_reply(self.ctx, self.job, "codex", reply)

    def run_once(self, state, text):
        state.invalidate()
        if text:
            state.preserve(SID, ("u1",), ("m-" + str(state.generation),), text)
        return state.reply

    def outcome(self, reply):
        return ExecutionOutcome("completed", "", True, True, True, True, reply.fingerprint)

    def test_a_second_run_that_never_replies_leaves_the_first_reply_authorizable(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        start = current_generation(self.ctx, self.job, "codex")
        held = HeldReplies(self.publish, start, SID)
        self.run_once(ReplyState({START_GENERATION: start}, self.job.bridge_run_id, held), "")
        self.assertFalse(held.flushed)
        self.assertIs(self.job.verified_reply, first)
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))

    def test_a_second_run_that_replies_takes_the_first_ones_place(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        start = current_generation(self.ctx, self.job, "codex")
        held = HeldReplies(self.publish, start, SID)
        second = self.run_once(ReplyState({START_GENERATION: start}, self.job.bridge_run_id, held), "第二条")
        self.assertTrue(held.flushed)
        self.assertEqual(second.generation, start + 1)
        self.assertFalse(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", second, self.outcome(second)))

    def test_a_reply_from_another_session_is_refused_and_the_first_reply_stays(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        start = current_generation(self.ctx, self.job, "codex")
        held = HeldReplies(self.publish, start, "22222222-2222-4333-8444-555555555555")
        with self.assertRaises(ReplyError):
            self.run_once(ReplyState({START_GENERATION: start}, self.job.bridge_run_id, held), "新会话里的回复")
        self.assertFalse(held.flushed)
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))

    def test_a_run_that_does_not_start_at_the_stores_generation_is_refused_and_the_first_reply_stays(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        held = HeldReplies(self.publish, current_generation(self.ctx, self.job, "codex"), SID)
        with self.assertRaises(ReplyError):
            self.run_once(ReplyState({}, self.job.bridge_run_id, held), "第二条")
        self.assertFalse(held.flushed)
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))


def finished(text, sid, error=False):
    reply = VerifiedRootReply("claude", str(uuid.uuid4()), sid, ("u",), ("m",), text)
    if error:
        return RunResult(text, sid, True, outcome=ExecutionOutcome("failed", "transport_error", True, True, True, False, ""))
    return RunResult(text, sid, False, reply, ExecutionOutcome("completed", "", True, True, True, True, reply.fingerprint))


class RunsTest(UnifiedCase):
    """runs._run: the second run on the first one's session, its prompt, and which result the turn ends with."""

    def setUp(self):
        super().setUp()
        self.runs = self.app.apps["claude"].runs
        self.cp = self.ctx.state_dir / "cp-bounce.json"
        self.job = make_job(job_id=3, chat_id="oc_1", message_id="om_b1", topic_id="om_b1", user_text="帮我改一下这个按钮",
                            checkpoint_path=str(self.cp))
        self.job.cancel_event = threading.Event()
        self.job.tool_trace = ToolTrace()
        self.job.bridge_run_id = str(uuid.uuid4())
        self.callbacks = RunCallbacks()
        self.left = mock.patch.object(self.runs, "_leave_checkpoint_question").start()
        self.note = mock.patch.object(self.runs, "_bridge_note").start()
        self.addCleanup(mock.patch.stopall)

    def ask(self, questions):
        self.cp.write_text(json.dumps({"requires_user": True, "question": "按哪种做？", "questions": questions},
                                      ensure_ascii=False))

    def run_with(self, second):
        calls = []

        def backend(request):
            calls.append(request)
            if len(calls) == 1:
                return finished("改好了，有一处要你定。", "sid-1")
            return second(request)

        with mock.patch.object(self.runs.harness.backend, "run", side_effect=backend):
            result = self.runs._run(self.ctx, self.job, "sid-0", None, self.callbacks, "帮我改一下这个按钮", "规则", ())
        return result, calls

    def test_a_card_without_its_cost_runs_the_turn_again_on_its_session_and_the_second_reply_ends_it(self):
        self.ask([choice("改成蓝色（推荐）", "改成蓝色")])

        def fixed(request):
            self.ask([choice("改成蓝色（推荐）", "不选的话按钮和别处不一致")])
            return finished("改好了，按钮那处要你定（已补上代价）。", "sid-1")

        result, calls = self.run_with(fixed)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].prompt.startswith("[Bridge 退回问题卡]"))
        self.assertEqual(calls[1].session_id, "sid-1")
        self.assertEqual(calls[1].instructions, "规则")
        self.assertEqual(calls[1].context.options[START_GENERATION], 1)
        self.assertEqual(result.text, "改好了，按钮那处要你定（已补上代价）。")
        self.assertEqual(self.job.question_bounce, {"reasons": ["cost"], "how": question_bounce.REPLACED})
        self.note.assert_called_once_with(self.ctx, self.job, question_bounce.NOTE_KEY, "问题卡先退回补齐一次（推荐项没写不选的代价），补好再发给你")
        self.left.assert_called_once()
        self.assertIs(self.left.call_args.args[2], result)

    def test_a_second_run_that_fails_before_any_reply_leaves_the_first_reply(self):
        self.ask([choice("改成蓝色（推荐）", "")])
        result, calls = self.run_with(lambda request: finished("出错了", "sid-1", error=True))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)

    def test_a_second_run_that_raises_before_any_reply_leaves_the_first_reply(self):
        self.ask([choice("改成蓝色（推荐）", "")])

        def broken(request):
            raise RuntimeError("backend gone")

        result, _ = self.run_with(broken)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)

    def test_when_the_first_reply_stays_so_do_its_card_and_its_session_only_if_the_second_run_ended_cleanly(self):
        first_card = [choice("改成蓝色（推荐）", "")]
        self.ask(first_card)

        def half_done(request):
            self.ask([])  # It took the card away, then failed before it wrote a reply.
            return finished("出错了", "sid-1", error=True)

        result, _ = self.run_with(half_done)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(json.loads(self.cp.read_text())["questions"], first_card)
        self.assertTrue(result.outcome.resume_allowed)  # The failed run confirmed its identity and cleanup.
        self.job.question_bounce = {}
        self.ask(first_card)
        stopped, _ = self.run_with(lambda request: (self.job.cancel_event.set(), finished("停了", "sid-1", error=True))[1])
        self.assertFalse(stopped.outcome.resume_allowed)  # Stopped: no card is registered, the next turn opens a new session.
        self.assertEqual(stopped.text, "改好了，有一处要你定。")

    def test_a_second_run_in_a_new_session_lets_it_go_and_keeps_the_first_reply_and_the_first_prompt(self):
        self.ask([choice("改成蓝色（推荐）", "")])
        events = []
        self.callbacks = RunCallbacks(event=lambda kind, data, control: events.append(kind))

        def elsewhere(request):
            request.callbacks.event("prompt_read", {"uuid": "u2", "session_id": "sid-2"}, None)
            request.callbacks.event("tool", {}, None)
            self.job.native_session_claims.add("sid-2")  # As observe_session claims what the backend reports.
            request.callbacks.verified_reply(None)
            request.callbacks.verified_reply(VerifiedRootReply("claude", self.job.bridge_run_id, "sid-2", ("u",), ("m",), "答非所问", 2))
            return finished("答非所问", "sid-2")

        with mock.patch.object(question_bounce, "finish_native_session") as let_go:
            result, _ = self.run_with(elsewhere)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)
        let_go.assert_called_once_with(self.ctx, "claude", "sid-2", self.job.bridge_run_id, False)
        self.assertNotIn("sid-2", self.job.native_session_claims)
        self.assertEqual(events, ["tool"])  # The second run's prompt is not recorded over the first's.

    def test_a_high_risk_card_or_a_good_one_goes_as_it_is_and_a_card_goes_back_once_a_job(self):
        for questions in ([choice("部署到本机（推荐）", "")], [choice("改成蓝色（推荐）", "否则和别处不一致")]):
            with self.subTest(questions=questions):
                self.ask(questions)
                _, calls = self.run_with(lambda request: self.fail("no second run"))
                self.assertEqual(len(calls), 1)
        self.ask([choice("改成蓝色（推荐）", "")])
        self.job.question_bounce = {"reasons": ["cost"], "how": question_bounce.REPLACED}
        _, calls = self.run_with(lambda request: self.fail("no second run"))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()


from test_project_lead import ToolsCase  # noqa: E402 - the lead's tools, as test_project_ask.py uses them
from test_question_dedup import LEAD, Case, Rpc  # noqa: E402 - NativeQuestions with a member and a lead topic

from covey.core import butler  # noqa: E402
from covey.core.checkpoint import read_checkpoint  # noqa: E402
from covey.core.jobs import checkpoint_file, find_job_record  # noqa: E402


class NativeTest(Case):
    """A native question on a Harness that takes a refusal back in the turn (Claude Code): sent back once, before anything is
    registered; never a lead's, never on a Harness whose refusal ends the run."""

    def test_a_topics_question_without_its_cost_goes_back_in_the_turn_once_a_job(self):
        rpc, job = Rpc(), self.job()
        saved, calls = self.ask(self.native(), job, [choice("改成蓝色（推荐）", "")], rpc)
        self.assertEqual((saved, calls), ([], []))
        ((request, reason),) = rpc.refused
        self.assertEqual(request, "req-1")
        self.assertTrue(reason.startswith("[Bridge 退回问题卡]"))
        self.assertEqual(find_job_record(self.state, job.message_id)[question_gate.FIELD],
                         {"reasons": ["cost"], "how": "refused", "request": "req-1"})
        self.assertIn("同一个提问工具", reason)
        replay = Rpc()  # The same event again, to a Bridge that restarted: neither refused again nor asked.
        saved, calls = self.ask(self.native(), make_job(message_id=job.message_id, topic_id=job.topic_id, chat_id=job.chat_id,
                                                        job_id=job.job_id, checkpoint_path=job.checkpoint_path),
                                [choice("改成蓝色（推荐）", "")], replay)
        self.assertEqual((saved, calls, replay.refused), ([], [], []))
        again = Rpc()
        saved, calls = self.ask(self.native(), job, [choice("改成蓝色（推荐）", "")], again, request="req-2")
        self.assertEqual(again.refused, [])
        self.assertIn("register", calls)

    def test_a_leads_question_a_high_risk_one_and_one_on_a_harness_that_cannot_take_it_back_are_asked(self):
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))  # is_lead reads this state.
        for native, job, questions in ((self.native(), self.job(topic=LEAD, key="om_l"), [choice("改成蓝色（推荐）", "")]),
                                       (self.native(), self.job(key="om_d"), [choice("部署到本机（推荐）", "")]),
                                       (self.native(refuses=False), self.job(key="om_r"), [choice("改成蓝色（推荐）", "")])):
            with self.subTest(job=job.message_id):
                rpc = Rpc()
                _, calls = self.ask(native, job, questions, rpc)
                self.assertEqual(rpc.refused, [])
                self.assertIn("register", calls)


class ProjectAskTest(ToolsCase):
    """A lead's project_ask: a small choice without its cost is refused once a turn; the second call is written."""

    def test_a_small_choice_without_its_cost_is_refused_once_then_written_and_a_high_risk_one_never(self):
        text = self.refused("project_ask", questions=[choice("改成蓝色（推荐）", "")])
        self.assertIn("[Bridge 退回问题卡]", text)
        self.assertIn("project_ask", text)
        self.assertFalse(read_checkpoint(checkpoint_file(self.state, "lead-job")).get("questions"))
        answer = self.tool("project_ask", questions=[choice("改成蓝色（推荐）", "")])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(find_job_record(self.state, "lead-job")[question_gate.FIELD]["reasons"], ["cost"])

    def test_a_high_risk_choice_is_written_at_once(self):
        answer = self.tool("project_ask", questions=[choice("部署到本机（推荐）", "")])
        self.assertTrue(answer["ok"], answer)
