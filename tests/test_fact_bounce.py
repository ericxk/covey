"""实查退回 (core/fact_check.py send_back, app/turns/fact_bounce.py): a working turn's reply that says tests passed no command
ran, names a relative path here that is nowhere, or comes with a delivered commit not checked before review, goes back to
its turn once before it goes out; a turn that changed no file, a device's, a lead's or the butler's never does, one the
Bridge woke only for its own delivery, and a second run never loses the first reply."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.world import UnifiedCase
from test_question_bounce import choice, finished
from covey.app.turns import fact_bounce, question_bounce, runner, worker
from covey.backends.acp.events import AcpEventAdapter
from covey.core import background, fact_check, health_scan, turn_source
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


def acp_traced(*calls):
    """The trace of an ACP turn: each call ``(kind, rawInput)`` announced by its tool's name alone, its parameters after it."""
    trace = ToolTrace()
    adapter = AcpEventAdapter(trace.accept, time.time)
    for n, (kind, raw) in enumerate(calls):
        call = {"toolCallId": f"c{n}"}
        adapter.accept({"sessionUpdate": "tool_call", "kind": kind, "title": "tool", "rawInput": {}, **call})
        adapter.accept({"sessionUpdate": "tool_call_update", "rawInput": raw, "status": "completed", **call})
    return trace


class HardTest(unittest.TestCase):
    """``hard``: which of a ``check`` result's findings send a reply back."""

    def found(self, unfound=(), claimed=False, ran=False, unknown=(), unchecked=()):
        return {"files": {"named": len(unfound), "unfound": list(unfound)},
                "commits": {"named": len(unknown), "unknown": list(unknown)},
                "tests": {"claimed": claimed, "ran": ran}, "checks": {"unchecked": list(unchecked)}, "cut": False, "ms": 1}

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

    def test_a_delivered_commit_not_checked_goes_back_too_and_alone_when_the_turn_passes_on_others_results(self):
        found = self.found(["pkg/gone.py"], claimed=True, unchecked=["0bad0bad1234"])
        self.assertEqual(fact_check.hard(found).reasons, (fact_check.TESTS, fact_check.FILES, fact_check.CHECKS))
        sent = fact_check.hard(found, delivery_only=True)
        self.assertEqual(sent, fact_check.SendBack((fact_check.CHECKS,), (), ("0bad0bad1234",)))
        self.assertIn("`0bad0bad`", sent.prompt())
        self.assertIn("scripts/land.py check", sent.prompt())
        self.assertIn("交付的提交没过送审前检查", sent.note)
        self.assertIsNone(fact_check.hard(self.found(["pkg/gone.py"], claimed=True), delivery_only=True))
        self.assertEqual(fact_check.note(self.found(unchecked=["0bad0bad1234"])),
                         "（实查提醒：交付的提交 `0bad0bad` 没有送审前检查的通过记录，请再核对一下。）")
        old = self.found()  # A record written before commits were looked at.
        del old["checks"]
        self.assertEqual((fact_check.doubtful(old), fact_check.hard(old)), (False, None))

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
        for words in ("没有跑过测试", "把相关测试跑一遍", "`pkg/gone.py`、`docs/x.md`", "完整写一遍", "检查点"):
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

    def test_a_comment_a_heredocs_body_a_test_and_an_arrow_write_nothing(self):
        for command in ("# 检查 queue -> dispatched 延迟\ngit status", "# 对比 old => new\ngit diff --stat",
                        "# 统计 elapsed > 5s 的任务\nrg -n elapsed covey/", "# 查找历史 git commit 记录\ngit log -n 5",
                        "# 查看上次 git revert 之后的变更\ngit log -n 3", "# 检查代码里有没有 sed -i\nrg -n 'sed -i' covey/",
                        "git log -n 3  # 看 a > b 的那次", "python3 - <<'EOF'\nif n >= 3:\n    print(n)\nEOF",
                        "python3 - <<EOF\ndef f(x) -> int:\n    return x\nEOF", "python3 - <<-'PY'\nprint(2 > 1)\n\tPY",
                        "if [[ $x > 0 ]]; then echo ok; fi", "echo $(( a > b ))", "cat <<< 'a > b'",
                        'echo "it # is" | wc -c', "echo ${#name}"):
            with self.subTest(command=command):
                self.assertFalse(fact_check.wrote(traced(("bash", command)), "/w"))
        purpose = ToolTrace()  # "<purpose> · <command>", the purpose with its own " · " and an arrow.
        purpose.steps["p"] = {"title": "执行命令", "status": "completed", "detail": "排查 A · B -> C · git status"}
        self.assertFalse(fact_check.wrote(purpose, "/w"))

    def test_a_heredocs_end_is_its_word_on_a_line_of_its_own(self):
        for command in ("python3 -B - <<\\PY\nprint(2 > 1)\nPY",  # A delimiter escaped with a backslash.
                        "python3 -B - <<'EOF'\n    EOF\nprint(2 > 1)\nEOF",  # Indented, the word ends no plain heredoc.
                        "python3 - <<-EOF\n\t\tif 2 > 1: pass\n\tEOF"):  # ... and one of <<- after its tabs.
            with self.subTest(command=command):
                self.assertFalse(fact_check.wrote(traced(("bash", command)), "/w"))
        self.assertTrue(fact_check.wrote(traced(("bash", "cat <<-EOF\nx\n\tEOF\necho y > /w/a.txt")), "/w"))

    def test_a_write_whose_message_echo_or_script_holds_a_dot_separator_is_still_one(self):
        """The " · " that ends a step's purpose is on its first line, outside quotes and comments."""
        for command in ('git commit -m "实查退回 · 修复误报"', '提交改动 · git commit -m "实查退回 · 修复误报"',
                        'echo done > /w/out.txt\necho "步骤 1 · 完成"', "sed -i 's/a/b/' /w/a.py\n# 核对 A · B",
                        '写入配置 · echo x > /w/a.txt\npython3 -c \'print("A · B")\'',
                        'sed -i "s/a/b/" /w/a.py && echo "完成 · 退出"', "cat <<'EOF' > /w/out.md\n标题 · 说明\nEOF",
                        "echo x > /w/a.txt  # 写 A · B"):
            with self.subTest(command=command):
                self.assertTrue(fact_check.wrote(traced(("bash", command)), "/w"))
        for command in ("看 'a · b' 的提交 · git log -n 3", "排查 A · B -> C · git status"):
            with self.subTest(command=command):
                self.assertFalse(fact_check.wrote(traced(("bash", command)), "/w"))

    def test_a_write_beside_a_comment_or_after_a_heredoc_is_still_one(self):
        for command in ("# 写结果\necho done > /w/out.txt", "python3 - <<'EOF'\nprint(1 > 0)\nEOF\necho ok >> /w/log.txt",
                        "cat <<EOF > /w/notes.md\n# 标题\nEOF", "git commit -m 'fix # 3'", "x=1 # 注释\nsed -i 's/a/b/' /w/a.py"):
            with self.subTest(command=command):
                self.assertTrue(fact_check.wrote(traced(("bash", command)), "/w"))

    def test_a_step_that_failed_changed_nothing(self):
        for name, detail in (("edit", "/w/pkg/a.py"), ("bash", "echo x > /w/a.txt")):
            with self.subTest(detail=detail):
                failed = ToolTrace()
                step(failed, name, detail, 1, status="failed")
                self.assertEqual(failed.steps["s1"]["status"], "failed")
                self.assertFalse(fact_check.wrote(failed, "/w"))
                self.assertTrue(fact_check.wrote(traced((name, detail)), "/w"))

    def test_writes_into_the_bridges_state_or_the_topics_outputs_are_no_work(self):
        outputs, state = "/x/misc-tasks/runs/20261218-topic-x", "/x/data/state"
        for name, detail in (("write", f"{outputs}/plan.md"), ("bash", f"git diff a..b > {outputs}/t.diff"),
                             ("bash", f"cd {outputs} && python3 draw.py > fig.json"), ("edit", f"{state}/checkpoints/cp.json"),
                             ("bash", f"echo x >> {outputs}/r1/log.txt")):
            with self.subTest(detail=detail):
                self.assertFalse(fact_check.wrote(traced((name, detail)), "/w", (outputs, state)))
                self.assertTrue(fact_check.wrote(traced((name, detail)), "/w"))
        for name, detail in (("write", f"{outputs}-other/plan.md"), ("write", "/w/pkg/a.py"), ("bash", "echo x > rel.txt")):
            with self.subTest(detail=detail):
                self.assertTrue(fact_check.wrote(traced((name, detail)), "/w", (outputs, state)))


class SendBackTest(unittest.TestCase):
    """``send_back`` on a job: only a working turn's reply, looked at here without git, within BUDGET."""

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

    def test_an_acp_agents_tests_are_seen_whatever_shape_it_gives_its_command_and_a_turn_that_ran_none_goes_back(self):
        command = "python3 -B scripts/test_map.py run --why x"
        for raw in ({"command": command}, json.dumps({"command": command}), command, '{"command": "' + command,
                    {"raw": json.dumps({"cmd": command})}):
            with self.subTest(raw=raw):
                self.job.tool_trace = acp_traced(("edit", {"path": str(self.root / "pkg" / "core" / "real.py")}), ("execute", raw))
                self.assertIsNone(self.sent(CLAIM))
        for raw in ({"command": "git status"}, json.dumps({"command": "git status"}), "git status"):
            with self.subTest(raw=raw):
                self.job.tool_trace = acp_traced(("edit", str(self.root / "pkg" / "core" / "real.py")), ("execute", raw))
                self.assertEqual(self.sent(CLAIM).reasons, (fact_check.TESTS,))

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

    def woken(self, kind):
        """A turn with ``self.job``'s steps and checkpoint that a lead's wake-up or the Bridge started."""
        job = make_job(job_id=10, message_id="om_wake", topic_id="t1", turn_source={"kind": kind},
                       checkpoint_path=self.job.checkpoint_path)
        job.tool_trace = self.job.tool_trace
        self.assertEqual(turn_source.kind(job), kind)
        return job

    def test_a_devices_a_wake_ups_and_a_proxy_topics_turn_never_goes_back(self):
        self.ctx.device = "gpu-1"
        self.assertIsNone(self.sent(CLAIM))
        self.ctx.device = ""
        self.assertIsNone(fact_check.working(self.ctx, self.woken(turn_source.WAKE), self.logs.append))
        self.assertIsNone(self.sent(CLAIM, self.woken(turn_source.BRIDGE_WAKE)))  # Its claims pass on others' results.
        with mock.patch.object(fact_check, "read_topic", return_value={"proxy": {"contact": "x"}}):
            self.assertIsNone(self.sent(CLAIM))

    def deliver(self, **delivery):
        self.job.checkpoint_path = str(self.root / "cp.json")
        Path(self.job.checkpoint_path).write_text(json.dumps({"phase": "改完了", "delivery": delivery}, ensure_ascii=False))

    def test_a_delivered_commit_not_checked_goes_back_whoever_woke_the_topic_but_never_a_leads_or_a_devices(self):
        commit = "0bad0bad1" * 4
        self.deliver(commit=[commit])
        with mock.patch.object(fact_check.land_checks, "unchecked", return_value=[commit]) as unchecked:
            for job in (self.job, self.woken(turn_source.BRIDGE_WAKE)):
                sent = self.sent("改好了，停在分支。", job)
                self.assertEqual((sent.reasons, sent.commits), ((fact_check.CHECKS,), (commit,)))
                self.assertEqual(unchecked.call_args.args[1], [commit])
            self.assertIn(f"fact send-back job=#9 reasons=checks files=[] unchecked=['{commit}']", self.logs)
            unchecked.reset_mock()
            self.assertIsNone(fact_check.working(self.ctx, self.woken(turn_source.WAKE), self.logs.append))
            self.ctx.device = "gpu-1"
            self.assertIsNone(self.sent("改好了，停在分支。"))
            self.assertEqual(fact_check.settle(self.ctx, self.job, "改好了，停在分支。", self.logs.append), "")
            unchecked.assert_not_called()
        self.ctx.device = ""
        with mock.patch.object(fact_check.land_checks, "unchecked", return_value=[]):  # Checked: it goes.
            self.assertIsNone(self.sent("改好了，停在分支。"))

    def test_a_turn_that_delivers_no_commit_asks_git_nothing(self):
        for delivery in ({}, {"commit": ""}, {"commit": "见分支"}):
            with self.subTest(delivery=delivery), \
                    mock.patch.object(fact_check.land_checks, "unchecked", side_effect=AssertionError("asked")):
                self.deliver(**delivery)
                self.assertIsNone(self.sent("改好了。"))
        self.assertEqual(self.logs, [])

    def test_a_delivery_that_cannot_be_read_leaves_the_rest_of_the_look(self):
        self.deliver(commit="0bad0bad1")
        with mock.patch.object(fact_check, "read_checkpoint", side_effect=OSError("disk")):
            self.assertEqual(self.sent(CLAIM).reasons, (fact_check.TESTS,))
        self.assertIn("fact send-back of job #9 without its delivery: OSError", self.logs)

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

    def test_no_thread_to_be_had_sends_nothing_back_and_leaves_no_note(self):
        dead = mock.Mock(**{"start.side_effect": RuntimeError("can't start new thread")})
        with mock.patch.object(fact_check.threading, "Thread", return_value=dead):
            self.assertIsNone(self.sent(CLAIM))
            self.assertEqual(fact_check.settle(self.ctx, self.job, CLAIM, self.logs.append), "")
        self.assertIn("fact send-back of job #9 not started (can't start new thread): the reply goes as it is", self.logs)
        self.assertIn("fact check of job #9 not started (can't start new thread): the reply goes without its note", self.logs)

    def test_the_look_before_the_reply_is_on_a_thread_no_task_runner_waits_for(self):
        names = []
        real = threading.Thread
        with mock.patch.object(fact_check.threading, "Thread", side_effect=lambda **kw: names.append(kw["name"]) or real(**kw)):
            self.sent(CLAIM)
            fact_check.settle(self.ctx, self.job, CLAIM, self.logs.append)
        self.assertEqual(names, [background.FACT_SEND_BACK, background.FACT_CHECK])
        self.assertNotIn(background.FACT_SEND_BACK, runner.BACKGROUND)
        self.assertIn(background.FACT_CHECK, runner.BACKGROUND)

    def test_a_turn_that_wrote_only_its_plan_into_the_topics_outputs_goes_as_it_is(self):
        outputs = self.root / "runs" / "20261218-topic-x"
        self.job.tool_trace = traced(("write", str(outputs / "plan.md")), ("bash", f"git diff > {outputs}/t.diff"))
        with mock.patch.object(fact_check.home, "outputs_for", return_value=str(outputs)) as outputs_for:
            self.assertIsNone(self.sent("方案拟新建 pkg/core/new_feature.py，相关测试全部通过后再合入。改好了，测试全部通过。"))
            outputs_for.assert_called_once_with(self.ctx, {})
            step(self.job.tool_trace, "edit", str(self.root / "pkg" / "core" / "real.py"), 3)  # Then a change of code.
            self.assertEqual(self.sent(CLAIM).reasons, (fact_check.TESTS,))
        self.assertFalse(any("fact send-back job=#9" in line for line in self.logs[:-1]))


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

    def test_a_delivered_commit_still_not_checked_after_going_back_once_goes_out_and_the_record_says_so(self):
        self.cp.write_text(json.dumps({"phase": "改完了", "delivery": {"commit": "0bad0bad1"}}, ensure_ascii=False))
        with mock.patch.object(fact_check.land_checks, "unchecked", return_value=["0bad0bad1"]):
            result, calls = self.run_with(lambda request: finished("改好了，检查没过：test_x 在这台机器上起不来。", "sid-1"),
                                          first="改好了，停在分支。")
            self.assertIn("scripts/land.py check", calls[1].prompt)
            self.assertEqual((len(calls), self.job.fact_bounce), (2, {"reasons": ["checks"], "how": question_bounce.REPLACED}))
            _, calls = self.run_with(lambda request: self.fail("no third run"), first=result.text)
            self.assertEqual(len(calls), 1)
            said = fact_check.settle(self.ctx, self.job, result.text, lambda line: None)
        self.assertIn("交付的提交 `0bad0bad` 没有送审前检查的通过记录", said)
        # What the lead's receipt of the turn says it with (project_loop.py end_receipt).
        self.assertEqual(fact_check.note(find_job_record(self.ctx.state_dir, "om_f1")[fact_check.FIELD]), said)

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
        for case in cases:  # None of them looks at the reply on disk either.
            with self.subTest(case=case), case, mock.patch.object(fact_check, "send_back", side_effect=AssertionError("look")):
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


class ClaimTest(unittest.TestCase):
    """``check``'s claim of tests: one clause says tests passed as what was done, not a plan, a doubt or a 通过 of "by way of"."""

    def claimed(self, reply):
        found = fact_check.check(reply)
        return bool(found) and found["tests"]["claimed"]

    def test_a_pass_denied_doubted_or_still_to_come_is_no_claim(self):
        for reply in ("本次改动未能通过测试。", "当前分支没有通过单测。", "目前还没通过测试，还在排查。", "这样写不能通过测试。",
                      "代码尚未通过测试。", "只改了文档，不保证测试全部通过。", "本地缺环境，无法确认测试通过。", "本轮未验证单测通过。",
                      "改动已提交，待测试通过。", "合入前需要测试全部通过。", "本轮未跑测试，请你在测试机上确认通过测试。",
                      "为了通过测试，把默认值改成了 0。", "这处修改是为了让单测通过。"):
            with self.subTest(reply=reply):
                self.assertFalse(self.claimed(reply))

    def test_a_claim_never_runs_past_its_clause_or_into_a_word_or_a_by_way_of(self):
        for reply in ("本轮未跑测试。修改已通过语法检查。", "这次不跑单测。方案已通过评审。", "这里的测试通过环境变量控制开关。",
                      "单测通过mock隔离了外部依赖。", "测试数据通过脚本生成。", "latest版本已通过审核。", "测试通过率 92%。",
                      # 通过 with spaces before a word, as the owner's writing has them: no space taken for a mark.
                      "单测通过 mock 隔离了外部依赖。", "测试通过 API 触发校验。", "测试通过 2 个样本验证。",
                      "测试通过 pytest-cov 统计覆盖率。", "这个改法很难通过测试。", "旧数据难以通过测试。",
                      "补上空值判空后，预期测试全部通过。", "本轮未跑测试\n修改已通过语法检查。"):
            with self.subTest(reply=reply):
                self.assertFalse(self.claimed(reply))

    def test_a_pass_said_as_done_is_a_claim(self):
        for reply in (CLAIM, "改好了，测试都过了。", "已通过测试。", "单测 25 例全部通过。", "25 个测试全部通过。",
                      "相关测试全部通过并已提交。", "12 tests passed", "不仅改了样式，单测也全部通过。", "已确认测试全部通过。",
                      "单测全部通过\n下一步部署", "测试全部通过 (25/25)", "改好了，pytest 全部通过。", "改好了，unittest 全过。",
                      "Fixed and all tests passed.", "unit test passed", "all tests green", "测试 已全部通过。",
                      "请查看结果：单测全部通过。", "未改动主干：相关测试全部通过。", "请确认：所有测试全部通过。"):
            with self.subTest(reply=reply):
                self.assertTrue(self.claimed(reply))

    def test_the_repositorys_checks_and_a_packages_tests_are_tests_run(self):
        for command in ("pnpm --filter web test", "npm test", "npx playwright test", "python3 -B scripts/privacy_check.py",
                        "python3 -B scripts/code_map.py --check", "python3 -B scripts/concepts.py --check",
                        "pyflakes covey bin tests", "ruff check covey/", "mypy covey/", "yarn run test:unit"):
            with self.subTest(command=command):
                self.assertTrue(fact_check.check(CLAIM, trace=traced(("bash", command)))["tests"]["ran"])
        for command in ("pnpm --filter web build", "npm install test-utils", "python3 -B scripts/code_map.py --write"):
            with self.subTest(command=command):
                self.assertFalse(fact_check.check(CLAIM, trace=traced(("bash", command)))["tests"]["ran"])


class BasesTest(unittest.TestCase):
    """``check``'s files when the workdir is a home of many repositories: only the topic's are opened one level down."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for n in range(101):  # A home's other repositories, each with its own docs/ and src/.
            (self.home / f"repo{n}" / "docs").mkdir(parents=True)
            (self.home / f"repo{n}" / "src").mkdir()
        self.tree = self.home / "wt_covey"
        (self.tree / "covey" / "core").mkdir(parents=True)
        (self.tree / "covey" / "core" / "fact_check.py").write_text("x = 1\n")
        (self.tree / "web" / "client" / "src").mkdir(parents=True)

    def unfound(self, reply, repos=None, trace=None):
        found = fact_check.check(reply, trace=trace, workdir=str(self.home),
                                 repos=(str(self.tree),) if repos is None else repos, commits=False)
        return found["files"]["unfound"] if found else []

    def test_a_path_only_another_repository_of_the_home_could_hold_is_not_held_to_it(self):
        started = time.monotonic()
        for reply in ("同目录的 src/app.ts 不受影响。", "以前写在 docs/old_design.md，现已废弃。", "后续可以按需补充 docs/xxx.md 说明。",
                      "涉及 src/a.ts、docs/b.md、tests/c.py、scripts/d.sh、output/e.json 共 5 个示例文件。"):
            with self.subTest(reply=reply):
                self.assertEqual(self.unfound(reply), [])
        self.assertLess(time.monotonic() - started, fact_check.BUDGET)
        self.assertEqual(self.unfound("修改了 covey/core/nonexistent.py。"), ["covey/core/nonexistent.py"])
        self.assertEqual(self.unfound("改了 core/fact_check.py。"), [])  # One level below the topic's repository.
        self.assertEqual(self.unfound("相关页面在 web/src/app.ts。"), ["web/src/app.ts"])

    def test_without_a_repository_the_workdir_is_opened_as_before(self):
        self.assertEqual(self.unfound("改了 covey/core/fact_check.py 和 covey/core/gone.py。", repos=()), ["covey/core/gone.py"])
        tree = self.home / "repo1" / "docs"
        (tree / "guide.md").write_text("x\n")
        self.assertEqual(self.unfound("见 docs/guide.md 和 docs/gone.md。", repos=()), ["docs/gone.md"])

    def test_a_path_a_step_reached_with_its_escapes_undone_is_no_unfound(self):
        trace = ToolTrace()
        step(trace, "bash", "cd wt_covey && sed -n 1,5p covey/core/moved_away.py > /dev/null", 1)
        self.assertIn("\\_", trace.steps["s1"]["detail"])  # Kept escaped (core/text.py safe_text).
        self.assertEqual(self.unfound("看过 wt_covey/covey/core/moved_away.py。", repos=(), trace=trace), [])


class WorkerTest(unittest.TestCase):
    """app/turns/worker.py: the reply that goes out is looked at, a kept first reply whose second run was stopped too."""

    def settle(self, status, delivery):
        job = SimpleNamespace(topic_id="t5", chat_id="oc_1", job_id=8, message_id="om_w", kind="chat",
                              cancelled_before_start=False, execution_lock=threading.Lock(), execution_started=False,
                              turn_source={}, fact_note="", pending_branch_ids=())
        turn = SimpleNamespace(status=status, final_text=CLAIM, verified_delivery=delivery)
        with mock.patch.object(worker, "context_for_job", side_effect=lambda ctx, job: ctx), \
             mock.patch.object(worker, "_start_turn", return_value=(0, None)), \
             mock.patch.object(worker, "_run_turn", return_value=(turn, None)), \
             mock.patch.object(worker, "record_hands"), mock.patch.object(worker.rules_sent, "settle"), \
             mock.patch.object(worker, "_deliver_turn") as deliver, \
             mock.patch.object(worker.butler_reactions, "begin"), \
             mock.patch.object(worker.butler_tracks, "release_pointer"), \
             mock.patch.object(worker.context_summary, "settle") as summary, \
             mock.patch.object(worker.project_lead, "pack_settle") as pack, \
             mock.patch.object(worker.fact_check, "settle", return_value="（实查提醒：…）") as fact:
            worker.process_bridge_reply_job(job, SimpleNamespace(state_dir=Path("/absolute/state"), profile=""),
                                            harness=SimpleNamespace(backend=None), runtime=SimpleNamespace(log=lambda line: None),
                                            messenger=None, cards=None, sessions=None, runs=None, artifacts=None,
                                            questions=None, steering=None, record_job_state=mock.Mock())
        deliver.assert_called_once()
        return job, (summary.called, fact.called, pack.called)

    def test_a_stopped_second_runs_kept_reply_keeps_its_note_and_nothing_else_settles(self):
        job, called = self.settle("cancelled", object())
        self.assertEqual((called, job.fact_note), ((False, True, False), "（实查提醒：…）"))

    def test_a_stopped_turn_with_no_reply_kept_is_not_looked_at_and_an_ended_one_settles_all(self):
        self.assertEqual(self.settle("cancelled", None)[1], (False, False, False))
        self.assertEqual(self.settle("failed", None)[1], (False, False, False))
        for status in ("done", "waiting_user"):
            with self.subTest(status=status):
                self.assertEqual(self.settle(status, None)[1], (True, True, True))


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

    def test_a_second_run_never_started_is_not_counted_and_an_absolute_path_left_is_set_right(self):
        absolute = {"files": {"unfound": ["/other/machine/a.py"]}, "commits": {"unknown": []},
                    "tests": {"claimed": False, "ran": False}}
        relative = {**absolute, "files": {"unfound": ["pkg/gone.py"]}}
        jobs = [self.record(1, {"reasons": ["tests"], "how": "skipped"}),
                self.record(2, {"reasons": ["files"], "how": "replaced"}, absolute),
                self.record(3, {"reasons": ["files"], "how": "replaced"}, relative)]
        part = health_scan.checks_part(jobs)["fact_check"]
        self.assertEqual((part["sent_back"], part["sent_back_fixed"], part["files_unfound"]), (2, 1, 2))

    def test_a_how_of_another_shape_is_left_out(self):
        self.assertEqual(self.record(1, {"how": "/home/user/secret token=abc"}).bounced, "other")
        self.assertEqual(self.record(2, "replaced").bounced, "")


if __name__ == "__main__":
    unittest.main()
