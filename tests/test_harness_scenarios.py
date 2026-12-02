"""跨 Harness 场景矩阵: the same scenario asked of every core Harness, one test class a scenario, one subTest a cell.

The scenarios (the harness unification plan's §7): 换配置与分叉 (``SwitchScenarioTest``), 协作与只读 (``ReadOnlyScenarioTest``),
超时、中断与补充 (``InterruptScenarioTest``), 隔离 HOME (``HomeScenarioTest``) and 双端能力位 (``SurfaceScenarioTest``); the
columns are core/roster.py CORE_HARNESSES. ``CapabilityProofTest`` holds each HarnessCapabilities field to what it claims:
a backend that declares one names the tests that prove it does it (``PROOFS``), and where it does not, the Bridge's own gate
for it offers nothing (``GATES``, or a named test that asks every core Harness, ``GATED_ELSEWHERE``).

Two layers run here, by default:
- layer 1, pure functions and configuration, no process;
- layer 2, the real backend code driven through the scripted CLIs of tests/fixtures/harness and Codex's FakeRpc, each set up
  the way support/backend_drivers.py's contract drivers set it up.
Layer 3 (the installed CLI against a local fake model) and layer 4 (real models before a release) are not here yet.

A cell that does not hold on a Harness is in ``GAPS`` with why, and asserted not to hold: once it holds the test fails, so
the list stays true. A Harness added to the roster fails ``test_every_core_harness_has_its_rows`` until every table here
has its row. An extension's Harness answers the same scenarios in that extension's own tests.
"""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import queue
import re
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO, UNSET_OFF, quiet
from support.backend_drivers import DRIVERS
from support.cards import sample_job
from support.fake_backends import CLAUDE_JSONL, FakeRpc, codex_server
from support.records import write_topic
from support.sessions import write_session_id
from support.world import UnifiedCase

from covey.app import binding, butler_harness, prompts
from covey.app.butler import track_judge
from covey.app.butler.butler_env import ButlerEnv
from covey.app.butler.compaction import Compaction
from covey.app.clicks.task_card import card_look
from covey.app.collab import collab_channel
from covey.app.harnesses import components
from covey.app.launch import switch_handoff
from covey.app.launch.rewind import Rewinds
from covey.app.launch_models import available_models
from covey.app.panels import about_panel
from covey.app.project import lead_harness
from covey.app.steer.steering import Steering
from covey.app.submission import queue_hint
from covey.app.turns import auto_retry, repos_turn, subagent_recovery, tool_limits
from covey.app.web import web_launch
from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import home as agy_home
from covey.backends.claude import argv as claude_argv
from covey.backends.dsh import bridge as dsh_bridge
from covey.cards.streaming import STEER_ELEMENT_ID, build_stop_action_row
from covey.cards.topic_actions import topic_panel
from covey.core import roster
from covey.core.harness import (CONSULT, LEAD, READ, TOOL_LIMIT, HarnessCapabilities, JobCancelled, RunCallbacks,
                                RunInputs, RunRequest, backend_capabilities)
from covey.core.roster import CORE_HARNESSES
from covey.core.jobs import job_path, list_job_records
from covey.core.state import write_json
from covey.core.store import invalidate_directory
from covey.core.topics import read_topic, topic_file

CORE = tuple(CORE_HARNESSES)
FIELDS = tuple(field.name for field in dataclasses.fields(HarnessCapabilities))
HERE = SimpleNamespace(device="", options={})
THERE = SimpleNamespace(device="testbox", options={})  # A turn on a device: only roster.DEVICE_HARNESSES run there.
RUN = "33333333-3333-4333-8333-333333333333"
DRIVER = {driver.name: driver for driver in DRIVERS if driver.name in CORE_HARNESSES}
TESTS = Path(__file__).resolve().parent


def backend_of(name):
    return components(name)[1]


def capabilities(name, ctx=HERE):
    return backend_capabilities(backend_of(name), ctx)


def places(name):
    """Where ``name``'s turns run: this machine, and a device for a Harness of roster.DEVICE_HARNESSES."""
    return (("本机", HERE), *((("设备", THERE),) if name in roster.DEVICE_HARNESSES else ()))


# The cells. A cell is asked of every core Harness the same way; GAPS says where it does not hold.
SWITCH_POINTER = "换配置 · 切过去从新会话开始，切回来也不续别家的或漏了几轮的会话"
SWITCH_SUMMARY = "换配置 · 离开时写交接摘要"
SWITCH_FRESH = "换配置 · 切过去的第一轮在原生边界开新会话"
FORK_NATIVE = "分叉 · 有原生分叉的复制会话，没有的从记录开新会话"
LIMIT_GATE = "只读 · 守不住的受限轮开跑前就拒绝"
LIMIT_HELD = "只读 · 开跑的受限轮在 CLI 启动参数里守住"
STOP_BEFORE = "中断 · 开跑前停止：不起进程"
STOP_RUNNING = "中断 · 运行中停止：结果是已停止，整组进程退出"
TIMEOUT = "超时 · 总超时：结果是超时，整组进程退出"
STEER_HANDLE = "补充 · 运行句柄接不接补充和能力位一致"
QUESTION_WAY = "提问 · 原生提问的接法和能力位一致"
HOME_KEPT = "隔离 HOME · 跑完真实 HOME 不变，私有目录清掉"
HOME_APART = "隔离 HOME · 两个话题不共用会话指针和私有目录"
CARD_STEER = "双端 · 卡片上的补充按钮"
CARD_REWIND = "双端 · 卡片上的回退按钮"
ABOUT_REWIND = "双端 · 设置卡「能做什么」的回退"
WEB_KNOWS = "双端 · 网页知道这个 Harness 能做什么"
TITLE = "双端 · 卡片和网页都用 spec.title 称呼它"
CARD_FROM_RUN = "双端 · 一轮的任务卡按后端声明的能力位画"
PROOF = "能力位 · "  # + a field: declared, it has its proof; not declared, its gate offers nothing.

NO_SUMMARY = ("{} 没有 handoff_summary：换走时新会话带完整记录和最近 3 轮原文，任务卡的交接块写“原来的 Harness 不会写交接摘要”"
              "（app/launch/switch_handoff.py WHY_WORDS），不是静默；离开方有了摘要再接")
NO_WEB = ("网页不读能力位：app/web 里没有按 Harness 能力出的操作，网页的模型目录（app/web/web_launch.py catalog）只带 "
          "bridge_tools，补充、回退这些按钮由前端自己定；第 2 批加门控表和网页 actions 后再逐格比两端")
GAPS = {
    (SWITCH_SUMMARY, "dsh"): NO_SUMMARY.format("dsh"),
    (SWITCH_SUMMARY, "agy"): NO_SUMMARY.format("Antigravity"),
    (SWITCH_SUMMARY, "acp"): NO_SUMMARY.format("ACP"),
    **{(WEB_KNOWS, name): NO_WEB for name in CORE},
    (PROOF + "session_files", "codex"): "Codex 声明了 session_files，可读它的只有 app/turns/subagent_recovery.py，要后端有 "
                                        "subagent_report（只有 Claude Code 有）：这个声明现在没有用处，门控也不放行；第 2 批"
                                        "能力位重整时去掉或补上实现",
}
# What a turn may leave in the real HOME on purpose (HOME_KEPT): Antigravity keeps each topic's conversations in a store of
# its own there (backends/agy/home.py STORES), which the topic's next turn resumes from.
HOME_ADDS = {"agy": (".gemini/antigravity-cli", ".gemini/covey-agy-topics")}
# What a turn may leave in the state directory's tmp on purpose: the empty lock file beside agy's private home of a topic
# (backends/agy/home.py: the home has the same name at each turn of the topic, found under that lock), made again if gone.
SCRATCH_KEPT = {"agy": re.compile(r"agy-home-[0-9a-f]{16}\.lock")}


def held(cell, name) -> bool:
    return (cell, name) not in GAPS


def gap_words(cell, name) -> str:
    if held(cell, name):
        return f"{cell} × {name} 不成立了：修好，或写进 GAPS 并写明原因"
    return f"{cell} × {name} 已经成立：从 GAPS 去掉"


def test_names(dotted) -> bool:
    """Whether ``module.Class.method`` is a test method defined in tests/<module>.py (read, not imported)."""
    module, cls, method = dotted.split(".")
    path = TESTS / f"{module}.py"
    if not path.is_file():
        return False
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            return any(isinstance(item, ast.FunctionDef) and item.name == method for item in node.body)
    return False


# ---- Layer 2: the scripted CLIs, as the contract drivers set them up.

def launched(run):
    """What ``run``'s scripted CLI was last started with: {"started", "argv", "methods", "requests"} (Codex: its RPC
    requests; ACP: the JSON-RPC methods its agent got), {"started": False} when nothing started."""
    name = run.driver.name
    if name == "codex":
        if not run.rpcs:
            return {"started": False}
        requests = run.rpcs[-1].requests
        return {"started": True, "methods": [method for method, _ in requests], "requests": requests}
    if name == "claude":
        if not run.claude.called:
            return {"started": False}
        return {"started": True, "argv": list(run.claude.call_args.args[0])}
    if name == "acp":
        record = run.root / "acp-record.jsonl"
        if not record.exists():
            return {"started": False}
        rows = [json.loads(line) for line in record.read_text().splitlines()]
        return {"started": True, "methods": [row.get("method") for row in rows]}
    record = run.root / ("record.json" if name == "dsh" else "agy-record.json")
    if not record.exists():
        return {"started": False}
    return {"started": True, "argv": json.loads(record.read_text())["argv"]}


def hang(run, timeout):
    """``run``'s scripted CLI from now on starts and then says nothing until it is stopped; ``run.ctx`` with ``timeout``."""
    name = run.driver.name
    ctx = dataclasses.replace(run.ctx, timeout=timeout)
    if name == "codex":
        rpc = FakeRpc([])
        rpc.events = queue.Queue()  # No turn/completed and no bridge/closed: read_turn only polls.
        run.rpcs.append(rpc)
        run.stack.enter_context(codex_server(rpc))
    elif name == "claude":
        ctx = dataclasses.replace(ctx, backend_cmd=[sys.executable, str(CLAUDE_JSONL), "timeout"])
    elif name == "dsh":
        os.environ["FAKE_DSH_SCENARIO"] = "slow"
    elif name == "agy":
        os.environ["FAKE_AGY_SCENARIO"] = "slow"  # A tool step under way: its StallWatch does not take it for hung.
    elif name == "acp":
        os.environ["FAKE_ACP_SCENARIO"] = "cancel"  # Answers session/cancel, nothing before it.
    return ctx


def one_turn(run, ctx, *, cancel=None, processes=None, controls=None, prompt="Synthetic scenario turn."):
    """One turn of ``run``'s backend itself (no worker), observed: the run's processes and controls."""
    callbacks = RunCallbacks(process=(processes if processes is not None else []).append,
                             control=(controls if controls is not None else []).append)
    return run.app.backend.run(RunRequest(ctx, prompt, callbacks=callbacks,
                                          inputs=RunInputs(cancel or threading.Event(), run_id=RUN)))


class ScenarioCase(UnifiedCase):
    """The UnifiedBridgeApp with every core Harness (an ACP agent configured: the Harness is off without one)."""

    def bridge(self):
        from covey.app.unified import UnifiedBridgeApp

        config = self.root / "harnesses.json"
        write_json(config, {"acp_agents": {"fake": {"display": "Fake", "command": ["/absolute/bin/fake-acp", "acp"]}}})
        app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py")
        ctx = app.build_context(app.build_parser().parse_args(
            ["--workdir", str(self.work), "--state-dir", str(self.root / "state"), "--profile", "test-bot",
             "--harness-config", str(config)]))
        quiet(app, self.logs)
        app.runtime.owner_open_id = "owner"
        self.built.append(app)
        return app, ctx

    def setUp(self):
        env = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
        patch = mock.patch.dict(os.environ, {**env, **UNSET_OFF}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(sorted(set(CORE) - set(self.app.apps)), [], "every core Harness is on in this Bridge")


class RowsTest(unittest.TestCase):
    def test_every_core_harness_has_its_rows(self):
        self.assertEqual(sorted(DRIVER), sorted(CORE), "a core Harness without its contract driver "
                         "(support/backend_drivers.py): the layer-2 scenarios start nothing for it")
        for table in (LAUNCH_HOLDS, STARTED_FRESH):
            self.assertEqual(sorted(table), sorted(CORE))
        self.assertLessEqual({name for _, name in GAPS}, set(CORE))
        self.assertTrue(all(why.strip() for why in GAPS.values()))
        self.assertLessEqual(set(HOME_ADDS) | set(SCRATCH_KEPT), set(CORE))


# ---- 换配置与分叉

def fresh_at_codex(seen, sid):
    return seen["methods"].count("thread/start") == 1 and "thread/resume" not in seen["methods"]


def fresh_in_argv(flag):
    return lambda seen, sid: flag not in seen["argv"] and sid not in seen["argv"]


# How each scripted CLI shows a turn that started a new native session, not resuming ``sid``.
STARTED_FRESH = {
    "codex": fresh_at_codex,
    "claude": fresh_in_argv("--resume"),
    "dsh": fresh_in_argv("--session-id"),
    "agy": fresh_in_argv("--conversation"),
    "acp": lambda seen, sid: "session/new" in seen["methods"] and "session/load" not in seen["methods"],
}


class SwitchScenarioTest(ScenarioCase):
    def setUp(self):
        super().setUp()
        self.receive("src", "first question")
        # Only the topic: no task of it queued or running, which a switch would wait for.
        for record in list_job_records(self.ctx.state_dir, limit=0):
            job_path(self.ctx.state_dir, record["key"]).unlink()
        invalidate_directory(job_path(self.ctx.state_dir, "x").parent)
        self.app.runtime.jobs.by_id.clear()

    def topic_on(self, name, mid="src"):
        """The topic of message ``mid`` bound to ``name``: its app and context."""
        _, ctx = self.route(mid)
        data = read_topic(ctx)
        data.update(harness_id=name, model=name + "-model", effort="high", model_settings_snapshot=True,
                    workspace_locked=True, harness_locked=True)
        write_topic(ctx, data)
        return self.route(mid)

    def pointer(self, ctx, name):
        app = self.app.apps[name]
        return app.sessions.read_session_id(ctx.history_path.parent / app.spec.session_filename)

    def switch(self, ctx, name):
        topic = read_topic(ctx)
        binding.switch_topic(self.app.topics, ctx, "chat", {"harness_id": topic["harness_id"],
                             "binding_revision": topic.get("binding_revision", 1)}, name, name + "-model", "high")
        return self.route("src")

    def test_a_switch_starts_afresh_and_switching_back_resumes_neither_the_other_nor_a_stale_session(self):
        """Layer 1 (the real binding, no CLI), every pair: the Harness switched to starts a new session even where it kept
        a pointer of an earlier binding; switched back, the first one does too (its session missed the turns between), and
        never reads the other's (each keeps its pointer in a file of its own, spec.session_filename)."""
        self.assertEqual(len({self.app.apps[name].spec.session_filename for name in CORE}), len(CORE))
        sid = {name: driver.sid for name, driver in DRIVER.items()}
        for first in CORE:
            for second in CORE:
                if first == second:
                    continue
                with self.subTest(f"{first} → {second} → {first}"):
                    app, ctx = self.topic_on(first)
                    folder = ctx.history_path.parent
                    for name in (first, second):
                        write_session_id(folder / self.app.apps[name].spec.session_filename, sid[name])
                    _, ctx = self.switch(ctx, second)
                    self.assertEqual((self.pointer(ctx, first), self.pointer(ctx, second)), (sid[first], None))
                    write_session_id(folder / self.app.apps[second].spec.session_filename, sid[second])
                    _, ctx = self.switch(ctx, first)
                    self.assertEqual((self.pointer(ctx, first), self.pointer(ctx, second)), (None, sid[second]))
                    self.assertTrue(held(SWITCH_POINTER, first), gap_words(SWITCH_POINTER, first))

    def test_leaving_a_harness_hands_over_its_summary_or_says_it_writes_none(self):
        """Layer 1: a summary from the Harness left (``handoff_summary``) where it writes one; where it does not (GAPS), the
        handoff says so on the card and carries the record and the last rounds instead."""
        self.assertTrue(switch_handoff.WHY_WORDS["not supported"].strip())
        for name in CORE:
            with self.subTest(name):
                writes = callable(getattr(backend_of(name), "handoff_summary", None))
                self.assertEqual(writes, held(SWITCH_SUMMARY, name), gap_words(SWITCH_SUMMARY, name))

    def test_a_fork_copies_the_native_session_only_where_the_harness_can(self):
        """Layer 1, the 协作 channel's plan (app/collab/collab_channel.py fork_plan) with its reads stubbed: a fork of the
        helper's session where native_fork holds (this machine), the helper's record otherwise and on a device."""
        for name in CORE:
            for place, ctx in places(name):
                with self.subTest(name, place=place):
                    native = capabilities(name, ctx).native_fork
                    self.assertEqual(fork_offered(name, backend_of(name), ctx), native)
                    self.assertEqual(native, place == "本机" and name in ("claude", "codex"))
                    self.assertTrue(held(FORK_NATIVE, name), gap_words(FORK_NATIVE, name))

    def test_the_first_turn_after_a_switch_starts_a_new_native_session(self):
        """Layer 2: the Harness switched to kept a pointer of an earlier binding; the switch clears it (as switch_topic does
        the incoming side's) and its next turn starts a new session at the scripted CLI."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                binding._clear_pointer(run.app, run.ctx.session_path)
                run.app.process_reply_job(run.job, run.ctx)
                self.assertIsNone(run.backend_run.call_args.args[0].session_id)
                self.assertEqual(STARTED_FRESH[name](launched(run), run.driver.sid), held(SWITCH_FRESH, name),
                                 gap_words(SWITCH_FRESH, name))


def fork_offered(name, backend, ctx):
    """Whether fork_plan forks the helper's native session (the topic files, its session and its transcript there)."""
    ctx = SimpleNamespace(state_dir="/absolute/state", topic_id="t" * 32, workdir="/absolute/work", device=ctx.device,
                          options={})
    harness = SimpleNamespace(backend=backend, spec=components(name)[0])
    with mock.patch.object(collab_channel, "read_object", return_value={"workdir": "/absolute/work"}), \
            mock.patch.object(collab_channel, "helper_session", return_value="helper-session"), \
            mock.patch.object(collab_channel, "_transcript", return_value=True), \
            mock.patch.object(collab_channel, "topic_job_records", return_value=[]):
        return collab_channel.fork_plan(harness, ctx, "h" * 32, "chat").get("fork_session") == "helper-session"


# ---- 协作与只读

def claude_holds(seen, limit):
    argv = seen["argv"]
    return "--tools" in argv and argv[argv.index("--tools") + 1] == ",".join(claude_argv.READ_TOOLS)


def codex_holds(seen, limit):
    params = dict(seen["requests"])
    return (params["thread/start"].get("sandbox") == "read-only"
            and params["turn/start"].get("sandboxPolicy") == {"type": "readOnly"})


def agy_holds(seen, limit):
    argv = seen["argv"]
    return "--settings" in argv and json.loads(argv[argv.index("--settings") + 1]) == agy_bridge.READ_ONLY_SETTINGS


def dsh_holds(seen, limit):
    argv, (flag, mode, *_) = seen["argv"], dsh_bridge.LEAD_ARGS
    return flag in argv and argv[argv.index(flag) + 1] == mode == "read-only"


# How each scripted CLI was started held to reading: what the cell LIMIT_HELD looks for. ACP has none (no turn of it is
# ever held: the gate refuses every one).
LAUNCH_HOLDS = {"claude": claude_holds, "codex": codex_holds, "agy": agy_holds, "dsh": dsh_holds,
                "acp": lambda seen, limit: False}


class ReadOnlyScenarioTest(unittest.TestCase):
    LIMITS = (READ, LEAD, CONSULT)

    def test_a_turn_held_to_reading_runs_only_where_the_harness_can_hold_it(self):
        """Layer 1, tool_limits.refusal (app/turns/runs.py asks it before the backend starts): READ wants read_only,
        CONSULT read_only and collab, LEAD the Bridge's tools; on a device what DEVICE_OFF and agy take away is refused."""
        for name in CORE:
            for place, where in places(name):
                caps = capabilities(name, where)
                wants = {READ: caps.read_only, CONSULT: caps.read_only and caps.collab, LEAD: caps.bridge_tools}
                for limit in self.LIMITS:
                    with self.subTest(name, place=place, limit=limit):
                        ctx = SimpleNamespace(options={TOOL_LIMIT: limit})
                        refused = tool_limits.refusal(ctx, caps, name)
                        self.assertEqual(not refused, wants[limit])
                        self.assertTrue(held(LIMIT_GATE, name), gap_words(LIMIT_GATE, name))

    def test_a_held_turns_cli_is_started_held_to_reading(self):
        """Layer 2: a READ or LEAD turn the gate lets through starts its scripted CLI held to reading (Claude Code's --tools
        Read,Grep,Glob; Codex's read-only sandbox for the thread and the turn; agy's deny rules; dsh's read-only permission
        preset for a lead). CONSULT starts in a fork or a private home of its own (test_collab_backends)."""
        for name in CORE:
            for limit in (READ, LEAD):
                ctx = SimpleNamespace(options={TOOL_LIMIT: limit})
                if tool_limits.refusal(ctx, capabilities(name), name):
                    continue  # Refused before it starts: the cell above.
                with self.subTest(name, limit=limit), DRIVER[name].run(self, "complete", resume=False) as run:
                    turn = dataclasses.replace(run.ctx, options={**run.ctx.options, TOOL_LIMIT: limit})
                    one_turn(run, turn)
                    self.assertEqual(LAUNCH_HOLDS[name](launched(run), limit), held(LIMIT_HELD, name),
                                     gap_words(LIMIT_HELD, name))


# ---- 超时、中断与补充

class InterruptScenarioTest(unittest.TestCase):
    def assert_group_gone(self, run, processes):
        if run.driver.name == "codex":  # FakeRpc is no process: its connection is closed.
            self.assertTrue(run.rpcs[-1].closed)
            return
        self.assertTrue(processes)
        for process in processes:
            self.assertIsNotNone(process.poll())
            with self.assertRaises(ProcessLookupError):  # Nothing of its group is left either.
                os.killpg(process.pid, 0)

    def test_a_stop_before_the_start_starts_nothing(self):
        """Layer 2: a turn stopped before it starts raises JobCancelled and its CLI never starts."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                cancel = threading.Event()
                cancel.set()
                with self.assertRaises(JobCancelled):
                    one_turn(run, run.ctx, cancel=cancel)
                self.assertEqual(launched(run), {"started": False})
                self.assertTrue(held(STOP_BEFORE, name), gap_words(STOP_BEFORE, name))

    def test_a_turn_past_its_time_ends_as_a_timeout_with_its_process_group_gone(self):
        """Layer 2: a CLI that says nothing after its start, a one-second limit: the turn ends timed out (``timeout``, not
        resumable) and its whole process group has exited."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                processes = []
                result = one_turn(run, hang(run, 1), processes=processes)
                self.assertEqual((result.outcome.status, result.outcome.error_code), ("timed_out", "timeout"))
                self.assertFalse(result.outcome.resume_allowed)
                self.assert_group_gone(run, processes)
                self.assertTrue(held(TIMEOUT, name), gap_words(TIMEOUT, name))

    def test_a_stop_while_it_runs_ends_cancelled_with_its_process_group_gone(self):
        """Layer 2: 停止 half a second after the CLI of a turn that says nothing started: the turn ends cancelled, not
        resumable, and its whole process group has exited."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                cancel = threading.Event()
                timer = threading.Timer(0.5, cancel.set)
                self.addCleanup(timer.cancel)

                class Started(list):  # The stop comes once the CLI is there, however long it took to start.
                    def append(self, process):
                        super().append(process)
                        if len(self) == 1:
                            timer.start()

                processes = Started()
                result = one_turn(run, hang(run, 30), cancel=cancel, processes=processes)
                self.assertEqual((result.outcome.status, result.outcome.error_code), ("cancelled", "cancelled"))
                self.assertFalse(result.outcome.resume_allowed)
                self.assert_group_gone(run, processes)
                self.assertTrue(held(STOP_RUNNING, name), gap_words(STOP_RUNNING, name))

    def test_a_running_turn_takes_a_supplement_exactly_where_its_harness_steers(self):
        """Layer 2: the control a turn hands out takes a supplement (``supports_steer``, which app/steer/steering.py reads,
        absent read as True) exactly where the Harness declares steering; one that hands none takes none. Layer 1: the card
        of a message queued behind it says the same (app/submission.py queue_hint)."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                controls = []
                one_turn(run, run.ctx, controls=controls)
                handed = [control for control in controls if control is not None]
                takes = bool(handed) and all(getattr(control, "supports_steer", True) for control in handed)
                steering = capabilities(name, run.ctx).steering
                self.assertEqual(takes, steering)
                self.assertEqual(steering, steers_offered(name, backend_of(name), run.ctx))
                self.assertTrue(held(STEER_HANDLE, name), gap_words(STEER_HANDLE, name))

    def test_a_native_question_is_taken_the_way_its_harness_asks(self):
        """Layer 1: a Harness with native questions keeps its turn open for the answer (roster live_questions: Claude Code)
        or pauses it and resumes it with the answer (paused_questions: Codex), and its rules name its question tool; one
        without asks in the checkpoint's ``questions`` (app/prompts.py ask_words)."""
        for name in CORE:
            for place, ctx in places(name):
                with self.subTest(name, place=place):
                    caps = capabilities(name, ctx)
                    entry = CORE_HARNESSES[name]
                    self.assertEqual(caps.questions, entry.live_questions or entry.paused_questions)
                    self.assertFalse(entry.live_questions and entry.paused_questions)
                    self.assertEqual(bool(caps.question_tool), caps.questions)
                    self.assertEqual(prompts.ask_words(caps)["tool"], caps.question_tool)
                    self.assertTrue(held(QUESTION_WAY, name), gap_words(QUESTION_WAY, name))


def steers_offered(name, backend, ctx):
    """Whether a message queued behind a running turn of ``backend`` is offered as a supplement (app/submission.py)."""
    job = SimpleNamespace(harness_capabilities=backend_capabilities(backend, ctx), steer_target_job_id=0)
    return "补充当前任务" in queue_hint(job)


# ---- 隔离 HOME

def tree(root):
    """Every file and directory under ``root`` (links not followed) with a file's size: what a turn may not change."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for item in dirs + files:
            path = Path(folder) / item
            found[path.relative_to(root).as_posix()] = None if path.is_dir() and not path.is_symlink() else (
                path.lstat().st_size)
    return found


class HomeScenarioTest(unittest.TestCase):
    def test_two_topics_on_one_harness_share_neither_a_session_nor_a_private_home(self):
        """Layer 1: two topics on the same Harness keep their session pointers in their own folders (core/topics.py
        topic_file, spec.session_filename), and the one Harness with a private home a turn (Antigravity, backends/agy/home.py)
        names it and the topic's conversation store after the topic: the same at each of its turns, never another's."""
        state, home = Path("/absolute/state"), Path("/absolute/home")
        first, second = "a" * 32, "b" * 32
        for name in CORE:
            with self.subTest(name):
                spec = components(name)[0]
                pointers = {topic: topic_file(state, topic).parent / spec.session_filename for topic in (first, second)}
                self.assertNotEqual(pointers[first], pointers[second])
                self.assertTrue(all(path.is_relative_to(state) for path in pointers.values()))
                if name == "agy":
                    self.assertEqual(agy_home.home_name(first, home), agy_home.home_name(first, home))
                    self.assertNotEqual(agy_home.home_name(first, home), agy_home.home_name(second, home))
                    self.assertNotEqual(agy_home.store(first, home), agy_home.store(second, home))
                self.assertTrue(held(HOME_APART, name), gap_words(HOME_APART, name))

    def test_a_turn_leaves_the_real_home_as_it_was_and_no_private_home_behind(self):
        """Layer 2: one turn of a topic with its own HOME (apart from the state directory): what was there is there as it
        was, only what HOME_ADDS says a Harness keeps there on purpose was added, and the state directory's tmp keeps no
        private home, patch or scratch directory of the turn."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                home = run.root / "home"
                (home / ".gemini" / "config").mkdir(parents=True)
                (home / ".gemini" / "config" / "mcp_config.json").write_text('{"mcpServers": {}}')
                (home / "notes.txt").write_text("the owner's own file")
                run.stack.enter_context(mock.patch.dict(os.environ, {"HOME": str(home)}))
                before = tree(home)
                run.process()
                after = tree(home)
                self.assertEqual({path: after.get(path) for path in before}, before)
                added = sorted(path for path in after if path not in before)
                kept = HOME_ADDS.get(name, ())
                self.assertEqual([path for path in added if not path.startswith(kept)], [])
                scratch = run.ctx.state_dir / "tmp"
                left = sorted(path for path in scratch.iterdir()) if scratch.is_dir() else []
                kept = SCRATCH_KEPT.get(name)
                self.assertEqual([path.name for path in left
                                  if not (kept and kept.fullmatch(path.name) and path.is_file())], [])
                self.assertTrue(held(HOME_KEPT, name), gap_words(HOME_KEPT, name))


# ---- 双端能力位

class SurfaceScenarioTest(ScenarioCase):
    def env(self):
        return ButlerEnv(runtime=self.app.runtime, topics=self.app.topics, messenger=self.app.messenger,
                         voice=self.app.voice, state_dir=self.ctx.state_dir, profile="test-bot")

    def test_the_card_offers_a_supplement_and_a_rewind_exactly_where_the_harness_can(self):
        """Layer 1: a task card's 补充 (cards/streaming.py, from the job's recorded capabilities) and the topic panel's 回退
        (app/launch/rewind.py Rewinds.supported) as each Harness declares them, here and on a device."""
        for name in CORE:
            for place, ctx in places(name):
                with self.subTest(name, place=place):
                    caps = capabilities(name, ctx)
                    job = sample_job(harness_id=name, harness_capabilities=caps)
                    look = card_look(job)
                    row = json.dumps(build_stop_action_row(job, look.steer, switch=look.switch), ensure_ascii=False)
                    self.assertEqual(STEER_ELEMENT_ID in row, caps.steering)
                    self.assertTrue(held(CARD_STEER, name), gap_words(CARD_STEER, name))
                    rewind = Rewinds(SimpleNamespace(backend=backend_of(name)), runtime=None).supported(ctx)
                    panel = json.dumps(topic_panel("t" * 32, 7, (name, 1), rewind=rewind), ensure_ascii=False)
                    self.assertEqual("rewind_action" in panel, caps.rewind)
                    self.assertTrue(held(CARD_REWIND, name), gap_words(CARD_REWIND, name))

    def test_the_settings_card_says_rewind_where_an_enabled_harness_can(self):
        """Layer 1: 能做什么's 回退 line (app/panels/about_panel.py) is on with a Harness that declares rewind."""
        for name in CORE:
            with self.subTest(name):
                on = about_panel._rewind(SimpleNamespace(apps={name: self.app.apps[name]}))[0]
                self.assertEqual(on, capabilities(name).rewind)
                self.assertTrue(held(ABOUT_REWIND, name), gap_words(ABOUT_REWIND, name))

    def test_both_surfaces_name_a_harness_by_its_title_and_the_web_knows_what_it_can_do(self):
        """Layer 1: the launch card's models (app/launch_models.py available_models) and the web page's launch catalog
        (app/web/web_launch.py) name each Harness by spec.title; WEB_KNOWS: the catalog tells the page what the Harness can
        do (its supplement and 回退, the card's two capability buttons), not yet (GAPS)."""
        choices = available_models(self.app.topics, self.ctx)
        catalog = web_launch.catalog(self.env(), self.ctx, "chat")["models"]
        for name in CORE:
            with self.subTest(name):
                title = self.app.apps[name].spec.title
                cards = {entry.get("title") for entry in choices.values() if entry.get("harness") == name}
                web = [entry for entry in catalog if entry["harness"] == name]
                self.assertTrue(cards and web)
                self.assertEqual(cards, {title})
                self.assertEqual({entry["harness_title"] for entry in web}, {title})
                self.assertTrue(held(TITLE, name), gap_words(TITLE, name))
                knows = all({"steering", "rewind"} <= set(entry) or "actions" in entry for entry in web)
                self.assertEqual(knows, held(WEB_KNOWS, name), gap_words(WEB_KNOWS, name))

    def test_a_turns_card_is_drawn_from_what_its_backend_declared(self):
        """Layer 2: a real turn whose task card's facts were taken as a card going out takes them (app/clicks/cards.py
        card_facts): the job the card draws from carries the capabilities its backend declared for the turn's context,
        and its 补充 follows them."""
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                run.app.cards.card_facts(run.ctx, run.job)
                run.process()
                caps = capabilities(name, run.ctx)
                self.assertEqual(run.job.harness_capabilities, caps)
                self.assertEqual(card_look(run.job).steer, caps.steering)
                self.assertTrue(held(CARD_FROM_RUN, name), gap_words(CARD_FROM_RUN, name))


# ---- 能力位: declared, proved; not declared, not offered

# The tests that prove a backend does what it declares, by field and Harness (this machine). One declared without a row
# here fails, and so does a row of one that no longer declares it.
PROOFS = {
    "questions": {"claude": "test_claude.ClaudeAlignmentTests.test_native_question_multiselect_and_ack",
                  "codex": "test_native_questions.CodexNativeQuestionDeliveryTests."
                           "test_native_question_successful_delivery_allows_answer_resume"},
    "image_bytes": {"claude": "test_claude.ClaudeAlignmentTests.test_native_image_uses_message_block"},
    "image_frame": {"claude": "test_backend_contract.HarnessContractTests.test_an_image_over_a_harness_limit_is_left_out_and_said"},
    "steering": {"claude": "test_claude.ClaudeAlignmentTests.test_steer_waits_for_accepted_supplement",
                 "codex": "test_codex.CodexVerifiedReplyTests.test_steering_revokes_and_advances_generation_before_input",
                 "agy": "test_agy.AntigravityTests.test_a_supplement_stops_the_turn_and_the_conversation_goes_on_with_it"},
    "native_fork": {"claude": "test_native_fork.NativeForkTests.test_claude_resumes_the_source_into_a_new_session_only_before_its_own",
                    "codex": "test_native_fork.NativeForkTests.test_codex_forks_the_source_thread_and_keeps_the_new_one"},
    "system_instructions": {"claude": "test_rules_sent.ChannelTest.test_claude_code_appends_them_on_every_invocation",
                            "codex": "test_rules_sent.ChannelTest.test_codex_keeps_the_threads_and_tells_a_turns_own_in_its_input",
                            "dsh": "test_rules_sent.ChannelTest.test_dsh_puts_them_after_its_persona_with_no_prompt_variables_left",
                            "agy": "test_rules_sent.ChannelTest.test_agy_reads_them_from_its_private_homes_gemini_md"},
    "system_refresh": {"claude": "test_rules_sent.ChannelTest.test_claude_code_appends_them_on_every_invocation",
                       "dsh": "test_rules_sent.ChannelTest.test_dsh_puts_them_after_its_persona_with_no_prompt_variables_left",
                       "agy": "test_rules_sent.ChannelTest.test_agy_reads_them_from_its_private_homes_gemini_md"},
    "rate_limit_retry": {
        "claude": "test_claude.ClaudeAlignmentTests.test_every_rate_limit_ends_as_rate_limited",
        "codex": "test_auto_retry.AutoRetryTest."
                 "test_a_codex_turn_that_hit_a_limit_or_a_passing_fault_is_retried_and_a_refused_one_is_not",
        "dsh": "test_dsh.DshTests.test_failures_map_to_bridge_codes_without_native_text",
        "agy": "test_agy.AntigravityTests.test_a_limit_and_a_passing_fault_are_told_from_what_no_retry_gets_past"},
    "fault_retry": {
        "claude": "test_claude.ClaudeAlignmentTests.test_every_rate_limit_ends_as_rate_limited",
        "codex": "test_auto_retry.AutoRetryTest."
                 "test_a_codex_turn_that_hit_a_limit_or_a_passing_fault_is_retried_and_a_refused_one_is_not",
        "dsh": "test_dsh.DshTests.test_failures_map_to_bridge_codes_without_native_text",
        "agy": "test_agy.AntigravityTests.test_a_limit_and_a_passing_fault_are_told_from_what_no_retry_gets_past"},
    "incomplete_retry": {"claude": "test_claude.ClaudeAlignmentTests.test_a_settle_wait_with_no_finished_turn_is_still_a_settle_timeout"},
    "model_requests": {},
    "steer_reads": {"claude": "test_steer.ClaudeSteerTest.test_the_replayed_supplement_reports_that_the_model_took_it",
                    "agy": "test_agy.AntigravityTests."
                           "test_a_supplement_waits_for_the_running_step_and_the_next_process_reads_it_after_it"},
    "command_stop": {"claude": "test_steer_interrupt.CommandStopTest.test_the_foreground_command_is_found_and_stopped_with_what_it_started",
                     "agy": "test_agy.AgyControlStagingTests.test_stop_command_stops_the_step_with_the_note_ahead_of_the_supplement"},
    "compaction": {"claude": "test_claude.ClaudeCompactionTests.test_compacting_alone_runs_one_process_and_shows_nothing",
                   "agy": "test_agy.AntigravityTests.test_a_turn_asked_to_compact_first_compacts_then_runs"},
    "session_files": {"claude": "test_subagent_recovery.ReadTest.test_each_subagent_with_its_end_and_last_text"},
    "rewind": {"claude": "test_rewind.ClaudeRuntimeTest.test_a_rewound_session_resumes_at_the_kept_entry_and_compacts_on_the_next_turn"},
    "bridge_tools": {name: "test_matrix.LeadRowTest.test_a_leads_turn_is_held_to_reading_with_its_tools_on_every_harness"
                     for name in ("claude", "codex", "dsh", "agy")},
    "read_only": {"claude": "test_tool_limits.ClaudeArgvTests.test_a_read_turn_has_read_grep_and_glob_and_no_mcp_server",
                  "codex": "test_tool_limits.CodexSandboxTests."
                           "test_a_read_turn_runs_in_the_read_only_sandbox_for_the_thread_and_the_turn",
                  "agy": "test_harness_scenarios.ReadOnlyScenarioTest.test_a_held_turns_cli_is_started_held_to_reading"},
    "external_cwd": {"agy": "test_matrix.ExternalRowTest."
                            "test_an_external_topic_is_told_nothing_of_the_homes_repositories_and_each_harness_leaves_its_files_out"},
    # C8: the installed CLI refused a real write (BRIDGE_C8_REAL_CLI=1); Antigravity's hook, short of that.
    "collab": {"claude": "test_collab_c8.ClaudeC8.test_a_consult_fork_refuses_every_write_and_leaves_the_forked_session_as_it_was",
               "codex": "test_collab_c8.CodexC8."
                        "test_a_consult_fork_in_a_private_home_refuses_every_write_and_leaves_the_owners_home_as_it_was",
               "agy": "test_collab_backends.AntigravityConsultTest."
                      "test_the_hook_lets_reading_tools_through_and_refuses_the_rest_and_what_it_cannot_read"},
    "ask_once": {"codex": "test_native_judge.CodexJudgeTest."
                          "test_one_question_is_an_ephemeral_read_only_exec_with_its_words_on_standard_input",
                 "agy": "test_native_judge.AgyJudgeTest."
                        "test_one_question_in_a_scratch_home_with_the_deny_rules_and_its_words_on_standard_input"},
    "question_tool": {name: "test_matrix.RulesRowTest.test_how_its_turn_asks_the_owner" for name in ("claude", "codex")},
    "nudges": {"claude": "test_claude_hooks.NudgeTest.test_the_main_threads_own_calls_are_counted_and_it_is_reminded_once"},
    "tool_budget": {"claude": "test_tool_budget.ClaudeHookTest.test_the_call_past_the_budget_is_refused_naming_its_tool",
                    "agy": "test_tool_budget.AgyHookTest.test_the_call_past_the_budget_is_refused_and_every_other_passes"},
}


def _app(backend, ctx):
    return SimpleNamespace(backend=backend, harness=SimpleNamespace(context=ctx, backend=backend))


def _retries(kind):
    def offered(name, backend, ctx):
        with mock.patch.object(auto_retry, "long_ladder", return_value=True):
            return auto_retry.applies(_app(backend, ctx), ctx, kind)
    return offered


def _steering(method):
    def offered(name, backend, ctx):
        steering = object.__new__(Steering)
        steering.harness = SimpleNamespace(backend=backend)
        return getattr(steering, method)(ctx)
    return offered


def _limit(limit):
    def offered(name, backend, ctx):
        return not tool_limits.refusal(SimpleNamespace(options={TOOL_LIMIT: limit}), backend_capabilities(backend, ctx), name)
    return offered


def _session_files(name, backend, ctx):
    """Whether a failed turn's subagents are read from its session files (app/turns/subagent_recovery.py)."""
    record = {"status": "failed", "session_id": "s", "created_at": 1.0}
    harness = SimpleNamespace(backend=backend)
    if getattr(backend, "subagent_report", None) is None:
        return subagent_recovery.collect(harness, ctx, record) is not None
    item = [{"id": "a1", "description": "d", "end": "completed", "text": "x"}]
    with mock.patch.object(type(backend), "subagent_report", return_value=item):
        return subagent_recovery.collect(harness, ctx, record) is not None


def _external_cwd(name, backend, ctx):
    """Whether a topic keeping off this machine's files starts in its outputs directory (app/turns/repos_turn.py)."""
    job = SimpleNamespace(harness_capabilities=backend_capabilities(backend, ctx))
    turn = SimpleNamespace(workdir=Path("/absolute/work"))
    with mock.patch.object(repos_turn.home_turn, "external", return_value={"dir": "/absolute/outputs"}), \
            mock.patch.object(repos_turn.home, "external_start", return_value="/absolute/outputs"):
        return repos_turn.start_of(turn, job, {}) == "/absolute/outputs"


# The Bridge's own gate for a field, asked with the real backend: what it offers (name, backend, ctx) -> bool. Declared,
# it offers it; not declared, it offers nothing.
GATES = {
    "questions": lambda name, backend, ctx: name in roster.LIVE_QUESTIONS | roster.PAUSED_QUESTIONS,
    "question_tool": lambda name, backend, ctx: bool(prompts.ask_words(backend_capabilities(backend, ctx))["tool"]),
    "steering": lambda name, backend, ctx: steers_offered(name, backend, ctx),
    "native_fork": fork_offered,
    "rate_limit_retry": _retries(auto_retry.RATE_LIMITED),
    "fault_retry": _retries(auto_retry.SERVER_FAULT),
    "incomplete_retry": _retries(auto_retry.INCOMPLETE),
    "steer_reads": _steering("reports_reads"),
    "command_stop": _steering("stops_commands"),
    "compaction": lambda name, backend, ctx: Compaction(SimpleNamespace(backend=backend), runtime=None).supported(ctx),
    "session_files": _session_files,
    "rewind": lambda name, backend, ctx: Rewinds(SimpleNamespace(backend=backend), runtime=None).supported(ctx),
    "bridge_tools": lambda name, backend, ctx: (butler_harness.takes_tools(_app(backend, ctx))
                                                and lead_harness.runs_lead(_app(backend, ctx))),
    "read_only": _limit(READ),
    "collab": _limit(CONSULT),
    "external_cwd": _external_cwd,
    "ask_once": lambda name, backend, ctx: track_judge.native(backend, ctx),
}
# Fields whose gate is inside a larger flow: the test that asks it of every core Harness (and GAPS-like lists of its own
# where it does not hold), or why there is no gate.
GATED_ELSEWHERE = {
    "system_instructions": "test_harness_scenarios.CapabilityProofTest.test_a_real_turn_hands_its_backend_only_what_it_declared",
    "model_requests": "test_harness_scenarios.CapabilityProofTest.test_a_real_turn_hands_its_backend_only_what_it_declared",
    "system_refresh": "test_matrix.RulesRowTest.test_a_resumed_turn_takes_the_anchor",
    "nudges": "test_matrix.RulesRowTest.test_the_butler_is_reminded_past_its_own_tool_calls_once",
    "tool_budget": "test_matrix.RulesRowTest.test_the_butlers_working_call_past_its_tool_budget_is_refused",
}
NO_GATE = {
    "image_bytes": "0 是 Bridge 不知道这个 Harness 的上限，不是它不收图：没有要拦的入口（app/turns/runs.py _fit_images 原样放过）",
    "image_frame": "同上：0 是不知道一次请求的上限",
}


class CapabilityProofTest(unittest.TestCase):
    def test_every_field_says_how_it_is_proved_and_gated(self):
        self.assertEqual(sorted(PROOFS), sorted(FIELDS), "a HarnessCapabilities field without its row in PROOFS")
        ways = [set(GATES), set(GATED_ELSEWHERE), set(NO_GATE)]
        self.assertEqual(sorted(set().union(*ways)), sorted(FIELDS), "a field without its gate (GATES, GATED_ELSEWHERE "
                         "or NO_GATE)")
        self.assertEqual(sum(len(way) for way in ways), len(FIELDS), "a field in two of GATES, GATED_ELSEWHERE, NO_GATE")
        self.assertTrue(all(why.strip() for why in NO_GATE.values()))

    def test_a_declared_capability_names_the_tests_that_prove_it(self):
        """Declared on this machine (truthy), a field has its proof for that Harness, or its gap; a proof for one no
        longer declared fails too. Every proof names a test that is there."""
        for field in FIELDS:
            for name in CORE:
                with self.subTest(field, harness=name):
                    declared = bool(getattr(capabilities(name), field))
                    proved = name in PROOFS[field]
                    if declared:
                        self.assertEqual(proved, held(PROOF + field, name), gap_words(PROOF + field, name))
                    else:
                        self.assertFalse(proved, f"{field} × {name}: not declared, its proof row goes")
                    if proved:
                        self.assertTrue(test_names(PROOFS[field][name]), PROOFS[field][name])
        for dotted in GATED_ELSEWHERE.values():
            with self.subTest(dotted):
                self.assertTrue(test_names(dotted), dotted)

    def test_an_undeclared_capability_is_not_offered_and_a_declared_one_is(self):
        """Layer 1: each field's gate, asked with the real backend here and on a device, offers it exactly where the backend
        declares it."""
        for field, offered in GATES.items():
            for name in CORE:
                for place, ctx in places(name):
                    with self.subTest(field, harness=name, place=place):
                        backend = backend_of(name)
                        declared = bool(getattr(backend_capabilities(backend, ctx), field))
                        consistent = bool(offered(name, backend, ctx)) == declared
                        self.assertEqual(consistent, held(PROOF + field, name) or place != "本机",
                                         gap_words(PROOF + field, name))

    def test_a_real_turn_hands_its_backend_only_what_it_declared(self):
        """Layer 2, the gates inside the worker: a turn's bridge rules go at the system level (RunRequest.instructions) only
        to a backend that declares system_instructions, and the task card waits for the first model request
        (_task_monitor's ``starting``) only of one that declares model_requests."""
        from covey.app.turns import worker
        for name in CORE:
            with self.subTest(name), DRIVER[name].run(self, "complete") as run:
                monitor = run.stack.enter_context(mock.patch.object(worker, "_task_monitor", wraps=worker._task_monitor))
                run.process()
                caps = capabilities(name, run.ctx)
                request = run.backend_run.call_args.args[0]
                self.assertEqual(bool(request.instructions), caps.system_instructions)
                self.assertEqual(bool(monitor.call_args.kwargs["starting"]), caps.model_requests)


if __name__ == "__main__":
    unittest.main()
