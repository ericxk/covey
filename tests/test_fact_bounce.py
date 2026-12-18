"""实查退回 (core/fact_check.py send_back, app/turns/fact_bounce.py): a working turn's reply that says tests passed no command
ran, or names a relative path here that is nowhere, goes back to its turn once before it goes out; a turn that changed no
file, a device's, a wake-up's, a lead's or the butler's never does, and a second run never loses the first reply."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from support import make_job
from support.world import UnifiedCase
from test_question_bounce import choice, finished
from covey.app.turns import fact_bounce, question_bounce
from covey.core import fact_check, health_scan, turn_source
from covey.core.harness import RunCallbacks
from covey.core.jobs import find_job_record
from covey.core.trace import ToolTrace

CLAIM = "改好了，相关测试全部通过。"


def step(trace, name, detail, n, status="completed"):
    trace.accept("tool", {"id": f"s{n}", "name": name, "detail": detail, "status": status, "started_at": time.time()})


def traced(*steps):
    """A ToolTrace of ``(name, detail)`` steps, in order."""
    trace = ToolTrace()
    for n, (name, detail) in enumerate(steps, 1):
        step(trace, name, detail, n)
    return trace


class HardTest(unittest.TestCase):
    """``hard``: which of a ``check`` result's findings send a reply back."""

    def found(self, unfound=(), claimed=False, ran=False, unknown=()):
        return {"files": {"named": len(unfound), "unfound": list(unfound)},
                "commits": {"named": len(unknown), "unknown": list(unknown)},
                "tests": {"claimed": claimed, "ran": ran}, "cut": False, "ms": 1}

    def test_tests_said_passed_that_no_command_ran_and_a_relative_path_nowhere_go_back_in_that_order(self):
        sent = fact_check.hard(self.found(["pkg/gone.py", "/abs/gone.py"], claimed=True))
        self.assertEqual(sent.reasons, (fact_check.TESTS, fact_check.FILES))
        self.assertEqual(sent.files, ("pkg/gone.py",))
        self.assertEqual(fact_check.hard(self.found(claimed=True)), fact_check.SendBack((fact_check.TESTS,)))

    def test_an_absolute_path_a_commit_git_does_not_know_and_tests_that_ran_are_only_noted(self):
        for found in (self.found(["/abs/elsewhere/gone.py"]), self.found(unknown=["0bad0bad1"]),
                      self.found(claimed=True, ran=True), self.found(), {}):
            with self.subTest(found=found):
                self.assertIsNone(fact_check.hard(found))
        self.assertTrue(fact_check.doubtful(self.found(["/abs/elsewhere/gone.py"])))  # The note under the reply stays.

    def test_sent_back_decides_what_goes_back_and_empty_only_notes(self):
        found = self.found(["pkg/gone.py"], claimed=True)
        with mock.patch.object(fact_check, "SENT_BACK", (fact_check.FILES,)):
            self.assertEqual(fact_check.hard(found).reasons, (fact_check.FILES,))
        with mock.patch.object(fact_check, "SENT_BACK", ()):
            self.assertIsNone(fact_check.hard(found))

    def test_the_prompt_names_what_is_not_so_and_asks_for_the_whole_reply_again(self):
        sent = fact_check.SendBack((fact_check.TESTS, fact_check.FILES), ("pkg/gone.py", "docs/x.md"))
        prompt = sent.prompt()
        self.assertTrue(prompt.startswith("[Bridge 退回实查]"))
        for words in ("没有跑过测试", "实跑相关测试", "`pkg/gone.py`、`docs/x.md`", "完整写一遍", "检查点"):
            self.assertIn(words, prompt)
        self.assertNotIn("没有跑过测试", fact_check.SendBack((fact_check.FILES,), ("a/b.py",)).prompt())
        self.assertEqual(sent.note, "交付前实查有对不上的（说测试通过但这一轮没跑测试、提到的文件本机没找到），先退回核对一次，改好再发给你")


class WroteTest(unittest.TestCase):
    """``wrote``: a working turn is one that changed a file, told from its own steps."""

    def test_a_turn_that_only_read_searched_ran_tests_or_answered_changed_nothing(self):
        for trace in (None, ToolTrace(),
                      traced(("read", "/w/pkg/a.py"), ("grep", "TODO"), ("glob", "**/*.py"), ("webfetch", "https://x")),
                      traced(("bash", "git status && git log --oneline -3"), ("bash", "python3 -B -m pytest tests -q"),
                             ("bash", "ls 2>/dev/null; cat a.txt > /dev/null"), ("bash", 'python3 -c "print(1 > 0)"'),
                             ("bash", "rg -n x src 2>&1 | head"))):
            with self.subTest(trace=trace):
                self.assertFalse(fact_check.wrote(trace, "/w"))

    def test_a_file_tools_change_and_a_command_that_writes_a_file_are_work(self):
        for name, detail in (("edit", "/w/pkg/a.py"), ("write", "/w/pkg/new.py"), ("multiedit", "/w/a.py"),
                             ("bash", "git commit -m fix"), ("bash", "sed -i 's/a/b/' pkg/a.py"),
                             ("bash", "cat > notes/report.md <<'EOF'\nx\nEOF"), ("bash", "echo x >> log.txt")):
            with self.subTest(detail=detail):
                self.assertTrue(fact_check.wrote(traced(("read", "/w/a.py"), (name, detail)), "/w"))

    def test_a_redirection_kept_with_the_steps_escapes_is_still_read_as_one(self):
        """A step's detail is kept escaped (core/text.py safe_text): its ``>`` is ``&gt;`` and its quotes entities."""
        trace = ToolTrace()
        step(trace, "bash", "写报告 · cat > out/r.md <<'EOF'", 1)
        self.assertIn("&gt;", trace.steps["s1"]["detail"])
        self.assertTrue(fact_check.wrote(trace))  # No workdir: only whether it writes is asked.

    def test_the_checkpoint_write_a_note_and_a_failed_read_are_no_work(self):
        trace = ToolTrace()
        trace.steps["c"] = {"title": "更新检查点", "status": "done", "detail": "covey checkpoint set '{}' > cp.log"}
        trace.steps["n"] = {"title": "修改文件", "status": "note", "detail": "/w/a.py"}
        self.assertFalse(fact_check.wrote(trace, "/w"))

    def test_a_subtasks_change_is_the_turns(self):
        trace = ToolTrace()
        child = ToolTrace()
        step(child, "edit", "/w/pkg/a.py", 1)
        trace.children["agent-1"] = child
        self.assertTrue(fact_check.wrote(trace, "/w"))


class SendBackTest(unittest.TestCase):
    """``send_back`` on a job: only a working turn's reply, looked at here without git, within HOLD."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "pkg" / "core").mkdir(parents=True)
        (self.root / "pkg" / "core" / "real.py").write_text("x = 1\n")
        self.ctx = mock.Mock(state_dir=self.root / "state", workdir=str(self.root), device="", topic_id="t1")
        self.job = make_job(job_id=9, message_id="om_sb", topic_id="t1")
        self.job.tool_trace = traced(("edit", str(self.root / "pkg" / "core" / "real.py")))
        self.logs = []
        self.topic = mock.patch.object(fact_check, "read_topic", return_value={})
        self.topic.start()
        self.addCleanup(mock.patch.stopall)

    def sent(self, reply, job=None):
        job = job or self.job
        steps = fact_check.working(self.ctx, job, self.logs.append)
        return fact_check.send_back(self.ctx, job, reply, steps, self.logs.append) if steps is not None else None

    def test_tests_said_passed_that_no_command_ran_go_back_and_tests_that_ran_do_not(self):
        sent = self.sent(CLAIM)
        self.assertEqual(sent.reasons, (fact_check.TESTS,))
        self.assertIn("fact send-back job=#9 reasons=tests files=[]", self.logs)
        step(self.job.tool_trace, "bash", "python3 -B scripts/test_map.py run --why x", 2)
        self.assertIsNone(self.sent(CLAIM))

    def test_a_plan_a_condition_or_a_failure_is_no_claim(self):
        for reply in ("测试通过后再合并。", "若单测失败则回退。", "如果测试全部通过就部署。", "测试没有通过，还在查。",
                      "全量下载并通过校验。", "要求测试全过才合入。"):
            with self.subTest(reply=reply):
                self.assertIsNone(self.sent(reply))

    def test_a_relative_path_here_that_is_nowhere_goes_back_and_one_found_touched_or_elsewhere_does_not(self):
        sent = self.sent("改了 pkg/core/gone.py 和 pkg/core/real.py。")
        self.assertEqual((sent.reasons, sent.files), ((fact_check.FILES,), ("pkg/core/gone.py",)))
        for reply in ("改了 core/real.py:3。",  # One level below the workdir.
                      "结果在 r4/record.md。",  # Relative to a place the reply does not say.
                      f"改了 {self.root}/pkg/core/gone.py。",  # Absolute: only noted.
                      "提交 0bad0bad1 已推。"):  # A commit: only noted, and git is not run.
            with self.subTest(reply=reply), mock.patch.object(fact_check.subprocess, "run", side_effect=AssertionError("git")):
                self.assertIsNone(self.sent(reply))
        step(self.job.tool_trace, "write", str(self.root / "pkg" / "core" / "made.py"), 3)
        self.assertIsNone(self.sent("新建了 pkg/core/made.py。"))  # A step wrote it (then it was moved away).

    def test_a_turn_that_changed_nothing_is_let_go_before_anything_is_read_from_disk(self):
        self.job.tool_trace = traced(*((("read", str(self.root / "pkg" / "core" / "real.py")), ("bash", "git log -1")) * 200))
        with mock.patch.object(fact_check, "read_topic", side_effect=AssertionError("read")), \
                mock.patch.object(fact_check.threading, "Thread", side_effect=AssertionError("thread")):
            started = time.monotonic()
            self.assertIsNone(fact_check.working(self.ctx, self.job, self.logs.append))
            self.assertLess(time.monotonic() - started, 0.2)  # 400 steps looked at in memory.
        self.assertEqual(self.logs, [])

    def test_a_devices_a_wake_ups_and_a_proxy_topics_turn_never_goes_back(self):
        self.ctx.device = "gpu-1"
        self.assertIsNone(self.sent(CLAIM))
        self.ctx.device = ""
        for kind in (turn_source.WAKE, turn_source.BRIDGE_WAKE):
            with self.subTest(kind=kind):
                job = make_job(job_id=10, message_id="om_wake", topic_id="t1", turn_source={"kind": kind})
                job.tool_trace = self.job.tool_trace
                self.assertEqual(turn_source.kind(job), kind)
                self.assertIsNone(fact_check.working(self.ctx, job, self.logs.append))
        with mock.patch.object(fact_check, "read_topic", return_value={"proxy": {"contact": "x"}}):
            self.assertIsNone(self.sent(CLAIM))

    def test_a_look_that_fails_or_does_not_finish_sends_nothing_back(self):
        with mock.patch.object(fact_check, "read_topic", side_effect=OSError("disk")):
            self.assertIsNone(self.sent(CLAIM))
        self.assertIn("fact send-back of job #9 skipped: OSError", self.logs)
        stuck = mock.patch.object(fact_check, "check", side_effect=lambda *a, **k: time.sleep(1) or {})
        with stuck:  # A network disk that hangs: the reply waits BUDGET seconds at most.
            started = time.monotonic()
            self.assertIsNone(self.sent(CLAIM))
            self.assertLess(time.monotonic() - started, fact_check.BUDGET + 0.3)
        self.assertIn(f"fact send-back of job #9 still running after {fact_check.BUDGET}s: the reply goes as it is", self.logs)
        with mock.patch.object(fact_check, "SENT_BACK", ()):
            self.assertIsNone(self.sent(CLAIM))


class RunsTest(UnifiedCase):
    """runs._run: a working turn's reply goes back once on its session, after a card's would have, and never loses the first."""

    def setUp(self):
        super().setUp()
        self.runs = self.app.apps["claude"].runs
        self.cp = self.ctx.state_dir / "cp-fact.json"
        self.cp.write_text(json.dumps({"phase": "改完了"}, ensure_ascii=False))
        self.job = make_job(job_id=4, chat_id="oc_1", message_id="om_f1", topic_id="om_f1", user_text="把按钮改成蓝色",
                            checkpoint_path=str(self.cp))
        self.job.cancel_event = threading.Event()
        self.job.tool_trace = traced(("edit", str(Path(self.ctx.workdir) / "button.css")))
        self.job.bridge_run_id = str(uuid.uuid4())
        self.callbacks = RunCallbacks()
        self.left = mock.patch.object(self.runs, "_leave_checkpoint_question").start()
        self.note = mock.patch.object(self.runs, "_bridge_note").start()
        mock.patch.object(fact_check, "read_topic", return_value={}).start()  # An ordinary topic's topic.json.
        self.addCleanup(mock.patch.stopall)

    def run_with(self, second, first=CLAIM):
        calls = []

        def backend(request):
            calls.append(request)
            if len(calls) == 1:
                return finished(first, "sid-1")
            return second(request)

        with mock.patch.object(self.runs.harness.backend, "run", side_effect=backend):
            result = self.runs._run(self.ctx, self.job, "sid-0", None, self.callbacks, self.job.user_text, "规则", ())
        return result, calls

    def ran_tests(self, request):
        step(self.job.tool_trace, "bash", "python3 -B -m pytest tests -q", 9)
        return finished("改好了，跑了 pytest，12 例通过。", "sid-1")

    def test_a_claim_of_tests_no_command_ran_runs_the_turn_again_on_its_session_and_the_second_reply_ends_it(self):
        result, calls = self.run_with(self.ran_tests)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].prompt.startswith("[Bridge 退回实查]"))
        self.assertEqual((calls[1].session_id, calls[1].instructions), ("sid-1", "规则"))
        self.assertEqual(result.text, "改好了，跑了 pytest，12 例通过。")
        self.assertEqual(self.job.fact_bounce, {"reasons": ["tests"], "how": question_bounce.REPLACED})
        self.assertEqual(find_job_record(self.ctx.state_dir, "om_f1")[fact_check.BOUNCE_FIELD], self.job.fact_bounce)
        self.assertEqual(self.job.question_bounce, {})
        self.note.assert_called_once_with(self.ctx, self.job, fact_bounce.FACT.note_key,
                                          "交付前实查有对不上的（说测试通过但这一轮没跑测试），先退回核对一次，改好再发给你")
        self.assertIs(self.left.call_args.args[2], result)
        self.assertEqual(fact_check.note(fact_check.check(result.text, trace=self.job.tool_trace)), "")

    def test_a_turn_that_changed_no_file_goes_as_it_is(self):
        self.job.tool_trace = traced(("read", "/w/a.py"), ("grep", "TODO"))
        result, calls = self.run_with(lambda request: self.fail("no second run"))
        self.assertEqual((len(calls), result.text, self.job.fact_bounce), (1, CLAIM, {}))
        self.note.assert_not_called()

    def test_a_second_run_that_fails_or_raises_leaves_the_first_reply_and_its_note(self):
        for second in (lambda request: finished("出错了", "sid-1", error=True),
                       lambda request: (_ for _ in ()).throw(RuntimeError("backend gone"))):
            with self.subTest(second=second):
                self.job.fact_bounce = {}
                result, calls = self.run_with(second)
                self.assertEqual((len(calls), result.text), (2, CLAIM))
                self.assertEqual(self.job.fact_bounce["how"], question_bounce.KEPT)
                self.assertEqual(json.loads(self.cp.read_text()), {"phase": "改完了"})
                self.assertIn("说测试通过了", fact_check.note(fact_check.check(result.text, trace=self.job.tool_trace)))

    def test_a_second_reply_still_not_so_goes_out_with_its_note_and_is_not_sent_back_again(self):
        result, calls = self.run_with(lambda request: finished("改好了，测试都过了。", "sid-1"))
        self.assertEqual((len(calls), result.text), (2, "改好了，测试都过了。"))
        self.assertEqual(self.job.fact_bounce["how"], question_bounce.REPLACED)
        self.assertIn("说测试通过了", fact_check.note(fact_check.check(result.text, trace=self.job.tool_trace)))
        _, calls = self.run_with(lambda request: self.fail("no third run"))  # The job runs again (a fresh session).
        self.assertEqual(len(calls), 1)

    def test_a_card_sent_back_first_leaves_the_reply_to_its_note(self):
        self.cp.write_text(json.dumps({"requires_user": True, "question": "按哪种做？",
                                       "questions": [choice("改成蓝色（推荐）", "改成蓝色")]}, ensure_ascii=False))
        _, calls = self.run_with(lambda request: finished(CLAIM, "sid-1"))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].prompt.startswith("[Bridge 退回问题卡]"))
        self.assertEqual((self.job.question_bounce["how"], self.job.fact_bounce), (question_bounce.REPLACED, {}))
        self.job.question_bounce = {"reasons": ["cost"], "how": "refused"}  # A native question refused in the turn.
        self.cp.write_text(json.dumps({"phase": "改完了"}))
        _, calls = self.run_with(lambda request: self.fail("no second run"))
        self.assertEqual(len(calls), 1)

    def test_a_leads_the_butlers_a_stopped_or_a_waiting_turn_and_one_switched_off_go_as_they_are(self):
        cases = (mock.patch.object(type(self.runs), "lead_turn", staticmethod(lambda ctx, job: True)),
                 mock.patch.object(type(self.runs), "slim", staticmethod(lambda ctx, job: True)),
                 mock.patch.object(self.job.cancel_event, "is_set", return_value=True),
                 mock.patch.object(self.runs.questions, "has_open_native_questions", return_value=True),
                 mock.patch.object(fact_check, "SENT_BACK", ()))
        for case in cases:
            with self.subTest(case=case), case:
                _, calls = self.run_with(lambda request: self.fail("no second run"))
                self.assertEqual(len(calls), 1)
                self.assertEqual(self.job.fact_bounce, {})

    def test_a_checkpoint_that_cannot_be_read_skips_the_second_run_and_the_first_reply_goes(self):
        self.cp.unlink()  # The turn removed the checkpoint the Bridge seeded: nothing to put back if the first reply stays.
        result, calls = self.run_with(lambda request: self.fail("no second run"))
        self.assertEqual((len(calls), result.text), (1, CLAIM))
        self.assertEqual(self.job.fact_bounce, {"reasons": ["tests"], "how": question_bounce.SKIPPED})
        self.note.assert_not_called()

    def test_a_relative_path_nowhere_goes_back_named_and_a_reply_that_drops_it_ends_the_turn(self):
        (Path(self.ctx.workdir) / "web").mkdir()
        first = "改了 web/gone.css，按钮已是蓝色。"
        result, calls = self.run_with(lambda request: finished("改了 web/button.css，按钮已是蓝色。", "sid-1"), first=first)
        self.assertIn("`web/gone.css`", calls[1].prompt)
        self.assertEqual(self.job.fact_bounce, {"reasons": ["files"], "how": question_bounce.REPLACED})
        self.assertEqual(result.text, "改了 web/button.css，按钮已是蓝色。")


class HealthScanTest(unittest.TestCase):
    """The daily scan counts the replies sent back and those the second run set right, from words of a known shape only."""

    def record(self, n, bounce=None, fact=None):
        raw = {"job_id": n, "status": "done", "updated_at": "2026-12-18T10:00:00+08:00"}
        if bounce is not None:
            raw["fact_bounce"] = bounce
        if fact is not None:
            raw["fact_check"] = fact
        return health_scan.job_of(raw)

    def test_sent_back_and_set_right_are_counted(self):
        still = {"files": {"unfound": []}, "commits": {"unknown": []}, "tests": {"claimed": True, "ran": False}}
        jobs = [self.record(1, {"reasons": ["tests"], "how": "replaced"}),
                self.record(2, {"reasons": ["tests"], "how": "replaced"}, still),
                self.record(3, {"reasons": ["files"], "how": "kept"}),
                self.record(4), self.record(5, {})]
        part = health_scan.checks_part(jobs)["fact_check"]
        self.assertEqual((part["sent_back"], part["sent_back_fixed"]), (3, 1))
        self.assertEqual([job.bounced for job in jobs], ["replaced", "replaced", "kept", "", ""])

    def test_a_how_of_another_shape_is_left_out(self):
        self.assertEqual(self.record(1, {"how": "/home/user/secret token=abc"}).bounced, "other")
        self.assertEqual(self.record(2, "replaced").bounced, "")


if __name__ == "__main__":
    unittest.main()
