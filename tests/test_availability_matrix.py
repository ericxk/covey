"""可用性矩阵：5 个入口 × 5 类场景 = 25 格，每格都问同一件事：这个 Harness 加这个模型，现在能不能接活。

入口（``ENTRIES``）是用户会碰到这个判断的地方：管家、负责人、普通话题、辅助模型、设置页与网页。前三个真的派一轮任务
（``dispatched``：绑定写进 topic.json，经 app/turns/job_dispatch.py 和 app/turns/runs.py 走到后端的 ``run``，只有 ``run`` 是
替身），再问这个入口自己的几处旁路（备用、唤醒、换个 Harness、交接摘要）。辅助模型走 app/assist.py 的 ``route`` 和 ``ask``，
再绕过它直接问每家 Harness 的一问一答，只有启动进程那一步是替身。设置页问模型目录、配置行和保存时的校验。

场景（``SCENARIOS``）是同一批现场（``World``），五个入口用同一张表：表里每行（``Row``）写明这条线路开工前放不放行、错误码、
给用户的话，以及会挑线路的入口（辅助模型、备用、换个 Harness）怎么看它。每格都核对：放行的，跑起来的正是选的那个 Harness 和
模型；拒掉的，什么都没启动，错误码和中文原因对得上，不会悄悄换成原生账号或原生默认模型；同一张表正着问、倒着问答案一样
（``both_ways``：缓存不串到别的线路上）。

``KNOWN_GAPS`` 是还没做到的格子和原因，现在是空的：一格坏了就修好它。列进去的格子一旦成立，这里会失败，提醒把它去掉。
``JUDGES`` 登记每家能一问一答的核心 Harness；新加一家而没登记，tests/test_structure.py 的 ``NoSilentJudgeFallbackTest``
会失败。
"""
from __future__ import annotations

import contextlib
import dataclasses
import itertools
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.fake_lark import FakeCardKit
from support.records import write_topic
from support.worker_seams import leave_out_side_work
from test_matrix import HarnessCellsCase

from covey.app import assist, availability, butler_harness, launch_models
from covey.app.butler import track_judge
from covey.app.channels.text_router import parse_model_binding
from covey.app.launch import harness_switch, switch_handoff
from covey.app.panels import welcome
from covey.app.project import project_loop, project_tools
from covey.app.target_resolver import topic_target
from covey.app.turns import scheduler_failover, worker_failover
from covey.app.web import web_rules, web_settings, web_switch
from covey.backends.agy import accounts as agy_accounts
from covey.cards import settings_rows
from covey.core import (acp_agents, butler, butler_settings, devices, failure, gateways, local_paths, one_shot, plugin_gateways,
                        projects, quota_hold, same_account)
from covey.core.harness import AskFailed, RunResult
from covey.core.jobs import carry_device, find_job_record, job_key
from covey.core.model_names import readable_model
from covey.core.state import read_json, write_json, write_private_text
from covey.core.topics import load_topic

ENTRIES = {"E1": "管家", "E2": "负责人", "E3": "普通话题", "E4": "辅助模型", "E5": "设置页与网页"}
SCENARIOS = {"S1": "原生账号正常", "S2": "原生账号用完或没登录，外部网关可用", "S3": "网关插件没装，或密钥没就绪",
             "S4": "供应商已下线", "S5": "网关和原生是同一个账号，以及远端设备"}
KNOWN_GAPS: dict = {}  # (入口, 场景)：还做不到的原因。

# 每家能一问一答的核心 Harness：它的命令行用哪个参数说模型（"" 是不用命令行说：ACP 在会话里选）。
JUDGES = {"claude": "--model", "codex": "-m", "agy": "--model", "acp": ""}
# 一问一答的进程本该打印的东西，够让各家认作答完了。
ANSWERS = {"codex": [{"type": "item.completed", "item": {"type": "agent_message", "text": "好"}}, {"type": "turn.completed"}],
           "agy": [{"event": "result", "result": {"status": "SUCCESS", "response": "好"}}]}

LOGIN, SPENT, GONE, NO_PROGRAM = "authentication_error", "quota_exhausted", "model_unavailable", "spawn_failed"
NO_PLUGIN, NO_KEY, RETIRED = "模型网关插件没有安装或已停用", "还没准备好（缺密钥，或插件没有就绪）", "已下线的供应商「Magpie」"
NO_DSH_GATEWAY, SIGNED_OUT, NOT_FOUND = "没有配置给 dsh 用的模型网关", "模型后端尚未登录", "模型后端程序不可用"

FLUX = gateways.Gateway(name="flux", display="Flux", base_url="https://flux.invalid", key_env="FLUX_KEY", prefix="flux/",
                        harnesses=("agy", "claude", "codex"))
DEEP = gateways.Gateway(name="deep", display="Deep", base_url="https://deep.invalid", key_env="DEEP_KEY", harnesses=("dsh",))
# 插件带来的网关，密钥封存在插件里；和 Claude Code 自己的登录是同一个地址、同一把密钥（现场 ``folded``）。
SEALED_KEY = "fake-sealed-key"
SEALED_URL = "https://sealed.invalid/v1"


def sealed(home) -> gateways.Gateway:
    return gateways.parse("sealed", {"display": "Sealed", "prefix": "sealed/", "base_url": SEALED_URL,
                                     "protocols": ["anthropic-messages"], "auth_mode": "relay_lazy", "harnesses": ["claude"]},
                          "", plugin=plugin_gateways.PluginLink(plugin_id="sealed", secret_key="api_key", data_home=str(home)))


def relay(home) -> gateways.Gateway:
    """只有跑一次适配器命令才知道就绪没有的网关：热路径上一次都不该跑。"""
    return gateways.parse("relaypl", {"display": "RelayPl", "prefix": "relaypl/", "base_url": "https://relay.invalid",
                                      "protocols": ["anthropic-messages"], "auth_mode": "relay_lazy", "harnesses": ["claude"]},
                          "", plugin=plugin_gateways.PluginLink(plugin_id="relaypl", adapter=("/absolute/adapter",),
                                                                supports=("resolve",), data_home=str(home)))


@dataclasses.dataclass(frozen=True)
class Row:
    """一条线路。``start``：开工前拒它的错误码，"" 放行；``pick``：会挑线路的入口（辅助模型、备用、换个 Harness）拒它的错误码，
    不写就和 ``start`` 一样；``says``：拒发时给用户的话里必有的一段。"""
    harness: str
    model: str
    start: str = ""
    says: str = ""
    pick: str | None = None

    @property
    def picked(self) -> str:
        return self.start if self.pick is None else self.pick

    @property
    def at_dispatch(self) -> bool:
        """在起任务进程之前就拒了（登录或程序），不是这一轮开工时拒的。"""
        return self.says in (SIGNED_OUT, NOT_FOUND)


@dataclasses.dataclass(frozen=True)
class World:
    """一种现场。``signed_out``：Claude Code 没登录；``spent``：刚用完额度的原生线路；``keys``：网关的密钥都在；``installed``：
    网关插件都装着；``folded``：Sealed 网关和 Claude Code 的登录是同一个账号；``device``：话题在远端设备 gpu1 上。"""
    why: str
    rows: tuple
    signed_out: bool = False
    spent: tuple = ()
    keys: bool = True
    installed: bool = True
    folded: bool = False
    device: bool = False


CLAUDE, CODEX, AGY = ("claude", "claude-opus-5-5"), ("codex", "gpt-6"), ("agy", "gemini-4-neon")
AGY_3P = ("agy", "claude-sonnet-5")  # Antigravity 的另一组额度。
DSH, ACP = ("dsh", "deepseek-v4"), ("acp", "fake/m1")
ON_FLUX = (("claude", "flux/claude-opus-5-5"), ("codex", "flux/gpt-6"), ("agy", "flux/gemini-4-neon"))
ON_SEALED = ("claude", "sealed/claude-opus-5-5")
OWN_ONLY = ("claude", "claude-fable-5-2")  # Sealed 网关不供的模型：菜单把它列在 Sealed 下，跑的还是 Claude 自己的登录。

WORLDS = {
    "S1": (World("五家都正常", tuple(Row(*route) for route in (CLAUDE, CODEX, AGY, AGY_3P, DSH, ACP))),),
    "S2": (World("Claude 没登录，Codex 和 Antigravity 的 Gemini 组刚用完，Flux 可用", (
        Row(*CLAUDE, LOGIN, SIGNED_OUT),
        # 只是最近一轮说用完了：用户点名的任务照样开工（额度可能已经回来，由 Codex 自己说），会挑线路的入口绕开它。
        Row(*CODEX, pick=SPENT),
        Row(*AGY, SPENT, "额度"),
        Row(*AGY_3P),
        *(Row(*route) for route in ON_FLUX)), signed_out=True, spent=(CODEX, AGY)),),
    "S3": (World("插件没装", (*(Row(*route, GONE, NO_PLUGIN) for route in ON_FLUX), Row(*DSH, GONE, NO_DSH_GATEWAY),
                         Row("acp", "goneagent/m1", GONE, NO_PLUGIN)), installed=False),
           World("密钥没就绪", (*(Row(*route, LOGIN, NO_KEY) for route in ON_FLUX), Row(*DSH, LOGIN, NO_KEY)), keys=False)),
    "S4": (World("供应商已下线", tuple(Row(harness, "magpie/m1", GONE, RETIRED)
                                  for harness in ("claude", "codex", "agy", "dsh", "acp"))),),
    "S5": (World("同一个账号，没登录", (Row(*CLAUDE, LOGIN, SIGNED_OUT), Row(*ON_SEALED, LOGIN, SIGNED_OUT),
                                 Row(*OWN_ONLY, LOGIN, SIGNED_OUT), Row(*ON_FLUX[0])), folded=True, signed_out=True),
           World("同一个账号，刚用完额度", (Row(*CLAUDE, pick=SPENT), Row(*ON_SEALED, pick=SPENT), Row(*OWN_ONLY, pick=SPENT),
                                   Row(*ON_FLUX[0])), folded=True, spent=(CLAUDE,)),
           # 本机的 Claude 没登录、本机记的 Codex 额度和 Flux 额度都用完了，都和设备无关；设备上没有 codex，agy 没登录。
           World("话题在设备 gpu1 上", (Row(*CLAUDE), Row(*ON_FLUX[0]), Row(*CODEX, NO_PROGRAM, NOT_FOUND),
                                    Row(*AGY, LOGIN, SIGNED_OUT)), device=True, signed_out=True, spent=(CODEX, CLAUDE))),
}
# 同一时刻本机的样子，和设备说的正好相反：后台的一问一答只在本机跑，看的是这一份。
HERE = (Row(*CLAUDE, LOGIN, SIGNED_OUT), Row(*ON_FLUX[0], pick=SPENT), Row(*CODEX, pick=SPENT), Row(*AGY))
GPU1 = {"schema": 1, "devices": {"gpu1": {"ssh": {"host": "gpu1"}, "access": "write"}}}
HELLO = {"tools": {"claude": {"found": True, "login": "yes"}, "codex": {"found": False},
                   "agy": {"found": True, "login": "no"}}}
ON_GPU1 = "gpu1:/data/proj"


def asked_directly(backend, ctx, harness, model) -> list:
    """绕过 app/assist.py，直接用 ``harness`` 的一问一答问一句（设置里存的是 ``model``）：真要启动的命令行上写的模型。拒了的抛
    ``AskFailed`` 或 ``track_judge.Failed``。进程一个都不起。"""
    started = []

    def launched(argv):
        flag = JUDGES[harness]
        started.append(argv[argv.index(flag) + 1] if flag in argv else "")

    def run_lines(argv, words, **_):
        launched(argv)
        return ANSWERS[harness]

    def run(argv, *_):
        launched(argv)
        return json.dumps({"type": "result", "is_error": False, "result": "好"})

    def session(*_, **__):
        launched(())
        raise AskFailed("spawn_failed")  # ACP 的替身到此为止：能走到开会话就是放行了。
    folder = ctx.state_dir / "asked"
    folder.mkdir(parents=True, exist_ok=True)
    with mock.patch.object(one_shot, "run_lines", run_lines), mock.patch.object(track_judge, "run", run), \
            mock.patch("covey.backends.acp.client.Session.start", session):
        try:
            if harness == "claude":
                track_judge.claude_once(backend, ctx, "{}", folder, 5, model=model)
            else:
                backend.ask_once(ctx, "s", "{}", limit=5, cwd=folder, follow=model)
        except AskFailed as exc:
            if not started:
                raise
            if exc.reason != "spawn_failed":
                raise AssertionError(f"{harness} 起了进程才失败：{exc.reason}") from exc
    return started


class MatrixCase(HarnessCellsCase):
    """五家核心 Harness 的 Bridge，管家和专项都开着；``world`` 摆出一种现场，``cell`` 核对一格。"""

    def bridge(self):
        app, ctx = super().bridge()
        config = json.loads((self.root / "harnesses.json").read_text())
        config["acp_agents"]["fake"]["verified"] = ["read_only", "ask_once", "bridge_tools"]
        acp_agents.configure(config["acp_agents"])
        self.addCleanup(acp_agents.configure, None)
        return app, ctx

    def setUp(self):
        super().setUp()
        home = self.root / "home"
        (home / "claude").mkdir(parents=True)
        (home / "codex").mkdir()
        write_json(home / "devices.json", GPU1)
        self.home = home
        patch = mock.patch.dict(os.environ, {
            "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / "claude"), "CODEX_HOME": str(home / "codex"),
            projects.ENV: "1", "COVEY_DEVICES": "1", "COVEY_DEVICES_FILE": str(home / "devices.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(devices._CACHE.clear)
        devices._CACHE.clear()
        self.app.runtime.access.remember_owner_chat(self.chat)
        write_json(home / "codex" / "models_cache.json", {"models": [{"slug": CODEX[1], "visibility": "list"}]})
        self.ran, self.numbers = [], itertools.count(1)
        for harness, app in self.apps.items():
            app.backend.run = self.runs(harness)

    def runs(self, harness):
        def run(request):
            self.ran.append((harness, request.context.model, request.context.device))
            return RunResult("好了", None)
        return run

    # 现场 ------------------------------------------------------------------------------------------------------

    def catalogs(self):
        """各家存着的模型目录：现场里出现过的模型都在，名字照网关目录的写法（“模型 (网关)”）。"""
        named = {gateway.prefix: gateway.display for gateway in (FLUX, sealed(self.home))}
        for harness in self.apps:
            models = {}
            for row in itertools.chain(*(world.rows for world in itertools.chain(*WORLDS.values()))):
                if row.harness == harness:
                    head, slash, tail = row.model.partition("/")
                    display = readable_model(tail if head + slash in named else row.model).removeprefix("Claude ")
                    display += f" ({named[head + slash]})" if head + slash in named else ""
                    models[row.model] = {"levels": ["low", "high"], "default": "high", "display_name": display}
            write_private_text(local_paths.state_cache_file(self.state, "launch-models", f"{harness}.json", for_write=True),
                               json.dumps({"updated_at": time.time(), "models": models}))

    @contextlib.contextmanager
    def world(self, found: World):
        """摆出现场 ``found``：先忘掉上一种现场留下的记录和缓存，再像 Bridge 每分钟那样巡查一次。"""
        assist.forget()
        plugin_gateways.forget_resolved()
        same_account.forget()
        for path in (self.state / "backend-health").glob("*.json"):
            path.unlink()
        self.catalogs()
        butler_settings.update(self.state, **{field.name: getattr(butler_settings.Settings(), field.name)
                                              for field in dataclasses.fields(butler_settings.Settings)})
        self.adapter = mock.Mock(return_value={"ready": True, "base_url": "https://relay.invalid", "key": "fake"})
        self.commands = []  # 查登录跑过的命令。
        self.refusals = mock.Mock(wraps=agy_accounts.holding)  # 查 Google 账号额度的次数。

        def auth_status(argv, **_):
            self.commands.append(argv)
            return SimpleNamespace(stdout=json.dumps({"loggedIn": not found.signed_out}))
        env = {"FLUX_KEY": "fake-flux", "DEEP_KEY": "fake-deep"} if found.keys else {"FLUX_KEY": "", "DEEP_KEY": ""}
        installed = (FLUX, DEEP, relay(self.home), *((sealed(self.home),) if found.folded else ()))
        write_json(self.home / "claude" / "settings.json", {"env": {
            "ANTHROPIC_BASE_URL": SEALED_URL, "ANTHROPIC_AUTH_TOKEN": SEALED_KEY}} if found.folded else {})
        with contextlib.ExitStack() as stack:
            for patch in (
                    mock.patch.dict(os.environ, env),
                    mock.patch.object(gateways, "all_gateways", return_value=installed if found.installed else ()),
                    mock.patch.object(plugin_gateways, "turn_relays", return_value=()),
                    mock.patch.object(plugin_gateways, "plugin_secret", return_value=SEALED_KEY),
                    mock.patch.object(plugin_gateways, "run_adapter", self.adapter),
                    mock.patch.object(availability, "shutil", SimpleNamespace(which=lambda command: f"/bin/{command}")),
                    mock.patch.object(availability, "subprocess", SimpleNamespace(run=auth_status, SubprocessError=OSError)),
                    mock.patch.object(agy_accounts, "load", return_value=[]),
                    mock.patch.object(agy_accounts, "holding", self.refusals),
                    mock.patch("covey.core.agy_home.signed_in", return_value=True),
                    mock.patch("covey.backends.agy.judge.signed_in", return_value=True),
                    mock.patch.object(devices, "check_dir", return_value=("ok", "")),
                    FakeCardKit()):
                stack.enter_context(patch)
            leave_out_side_work(stack)
            agy_accounts.Records(self.state).change(lambda state: state.clear())
            for harness, model in found.spent:
                if harness == "agy":
                    agy_accounts.hold(self.state, model, time.time() + 3600)
                else:
                    availability.observe(self.ctx, harness, model, status="failed", error=SPENT)
            if found.device:
                devices.write_hello(self.state, "gpu1", HELLO)
                quota_hold.note(self.state, FLUX, "quota exceeded. Resets at 2099-01-01T00:00:00Z")
            else:
                quota_hold.clear(self.state, FLUX, time.time() + 1)
            availability.sample(self.app, self.ctx)
            self.adapter.reset_mock()
            self.commands.clear()
            self.refusals.reset_mock()
            yield
        assist.forget()

    # 核对 ------------------------------------------------------------------------------------------------------

    def cells(self, entry, check):
        """入口 ``entry`` 的五格：``check(scenario, world)`` 核对一种现场。"""
        for scenario, worlds in WORLDS.items():
            for world in worlds:
                with self.subTest(entry=ENTRIES[entry], scenario=SCENARIOS[scenario], world=world.why), self.world(world):
                    if (entry, scenario) not in KNOWN_GAPS:
                        check(scenario, world)
                        continue
                    with self.assertRaises(AssertionError, msg=f"{entry}×{scenario} 已经成立：从 KNOWN_GAPS 去掉"):
                        check(scenario, world)

    def both_ways(self, rows, ask):
        """``rows`` 正着、倒着各问一遍：前面问过的线路（缓存的答案）不影响后面的。"""
        for row in (*rows, *reversed(rows)):
            with self.subTest(route=f"{row.harness}:{row.model}"):
                ask(row)

    def on_app(self, row):
        """``row`` 的 Harness 的 (app, 换成这个模型的上下文)。"""
        app = self.apps[row.harness]
        return app, dataclasses.replace(app.harness.context, model=row.model)

    def dispatched(self, row, topic_id, workdir=None, **fields):
        """在绑定了 ``row`` 的话题 ``topic_id`` 里真的派一轮，核对它跑没跑、跑在哪、怎么说：任务记录。"""
        number, before = next(self.numbers), len(self.commands)
        write_topic(self.state, topic_id=topic_id, chat_id=self.chat, harness_id=row.harness, model=row.model, effort="high",
                    binding_revision=1, workspace_name="home", workdir=workdir or str(self.work), workspace_locked=True, **fields)
        app = self.apps[row.harness]
        ctx = topic_target(app, self.chat, {**load_topic(self.state, topic_id), "topic_id": topic_id})
        job = carry_device(make_job(
            job_id=number, message_id=f"om_{number}", chat_id=self.chat, topic_id=topic_id, harness_id=row.harness,
            model=row.model, effort="high", model_settings_snapshot=True, workspace_name="home", workdir=ctx.workdir,
            history_path=ctx.history_path, session_path=ctx.session_path, sessions_dir=ctx.sessions_dir, binding_revision=1), ctx)
        self.ran.clear()
        self.app.process_reply_job(job, self.ctx)
        record = find_job_record(self.state, job_key(job.message_id, number))
        said = " ".join(str(record.get(name) or "") for name in ("status_message", "failure_detail", "final_text"))
        if not row.start:
            self.assertEqual((record["status"], self.ran), ("done", [(row.harness, row.model, ctx.device)]), said)
        else:
            self.assertEqual((record["status"], self.ran), ("failed", []), said)
            self.assertIn(row.says, said)
            # 派发前拒的只写进原因（core/failure.py STARTUP_FAILED），错误码问那次检查本身。
            code = (availability.evaluate(self.state, row.harness, row.model, ctx=ctx, mode="preflight", caller="dispatch").code
                    if row.at_dispatch else failure.failure_code(record))
            self.assertEqual(code, row.start, said)
            self.assertEqual(said.startswith(failure.STARTUP_FAILED), row.at_dispatch, said)
        if ctx.device:
            self.assertEqual(self.commands[before:], [], "设备上的话题不查本机的登录")
        return record

    def backups_agree(self, rows, tools):
        """备用（管家和负责人的、普通话题的）怎么看 ``rows``：能用的正是 ``pick`` 放行的，不能用的说得出中文原因。在派发之前
        问：派出去的一轮答成了，会把“刚用完额度”的记录清掉（本来就该清）。"""
        def ask(row):
            backup = {"harness": row.harness, "model": row.model, "effort": "high"}
            ok, why = scheduler_failover.backup_usable(self.state, self.apps[row.harness], backup, runtime=self.app.runtime,
                                                       tools=tools, other=True)
            self.assertEqual(ok, not row.picked, why)
            if not ok:
                words = worker_failover.trouble_words(why)
                self.assertRegex(words, "[一-龥]")
                self.assertNotIn(why, words)
        self.both_ways(rows, ask)


class ButlerRowTest(MatrixCase):
    """E1 管家：设置里选的 Harness 和模型 → 派发 → 开工，以及它的备用。"""

    def test_the_five_cells(self):
        self.cells("E1", self.check)

    def check(self, scenario, world):
        if world.device:  # 管家的工具和主目录都在本机：设备上的工作区不会是它的，它派出去的话题才在设备上（E3）。
            config = {"default_workspace": "home", "workspaces": {"home": str(self.work), "gpu1-proj": ON_GPU1}}
            with mock.patch.object(butler_harness, "load_config", return_value=config):
                butler_settings.update(self.state, workspace="gpu1-proj")
                found = butler_harness.workspace_of(self.state, self.work, butler_settings.load(self.state))
                self.assertEqual(found, ("home", str(self.work.resolve())))
            return
        self.backups_agree([row for row in world.rows if row.harness != "acp"], tools=True)
        for row in world.rows:
            with self.subTest(route=f"{row.harness}:{row.model}"):
                butler_settings.update(self.state, harness=row.harness, model=row.model, model_harness=row.harness)
                now = butler_harness.current(self.state, self.apps)
                if butler_harness.takes_tools(self.apps[row.harness], model=row.model, state_dir=self.state):
                    self.assertEqual((now["harness"], now["model"]), (row.harness, row.model), "设置里选的就是它，不换别的")
                    self.assertIs(butler_harness.chosen(self.state, self.apps)[1], self.apps[row.harness])
                else:  # 接不了 Bridge 工具的 ACP 代理当不了管家：说自己用不了，不换到别的模型上。
                    self.assertEqual((row.harness, now), ("acp", {}))
                self.dispatched(row, butler.butler_topic_id(self.chat), main_thread=True)


class LeadRowTest(MatrixCase):
    """E2 负责人：派发 → 开工；失败的唤醒不空转；网关自己的额度锁着才歇；给组员派活前看的额度。"""

    def test_the_five_cells(self):
        self.cells("E2", self.check)

    def lead(self, row) -> dict:
        """一个新专项的负责人，绑在 ``row`` 上：专项记录。"""
        pid = f"{next(self.numbers):012x}"
        return projects.create(self.state, projects.new_record(chat_id=self.chat, name=f"专项 {pid}", goal="目标",
                                                               project_id=pid, now=time.time()))[0]

    def check(self, scenario, world):
        env = SimpleNamespace(state_dir=self.state)
        if world.device:  # 负责人的工具在本机，它不在设备上；它派活的组员可以在。
            for row in world.rows:
                with self.subTest(route=f"{row.harness}:{row.model}"):
                    there = {"harness_id": row.harness, "model": row.model, "workdir": ON_GPU1}
                    self.assertEqual(project_tools.spent_quota(env, "t" * 32, there), "", "本机网关的额度管不到设备上的话题")
            flux = {"harness_id": "codex", "model": ON_FLUX[1][1], "workdir": str(self.work)}
            self.assertIn("额度", project_tools.spent_quota(env, "t" * 32, flux))
            return
        self.backups_agree([row for row in world.rows if row.harness != "acp"], tools=True)
        for row in world.rows:
            if row.harness == "acp":  # 当不了负责人，先按这个说，不看它的模型还在不在。
                row = Row(*dataclasses.astuple(row)[:2], "read_only_refused", "ACP 不能当专项负责人")
            with self.subTest(route=f"{row.harness}:{row.model}"):
                record = self.lead(row)
                field = projects.project_field(record["id"], projects.LEAD)
                waits = lambda: project_loop.limit_wait(self.state, record, [], time.time())[0]  # noqa: E731
                self.dispatched(row, record["lead_topic_id"], project=field)
                # 开不了工的负责人隔一阵再唤醒，不会每十秒起一次（Harness 当不了负责人的，连着两次才歇）；开得了的马上能再唤醒。
                self.assertEqual(bool(waits()), row.start not in ("", "read_only_refused"), waits())
                self.assertEqual(project_tools.spent_quota(env, record["lead_topic_id"], {
                    "harness_id": row.harness, "model": row.model, "workdir": str(self.work)}), "")
        if scenario == "S2":  # 原生账号用完不让 Flux 上的负责人歇着；Flux 自己的额度锁着才歇。
            row = Row(*ON_FLUX[1])
            record = self.lead(row)
            write_topic(self.state, topic_id=record["lead_topic_id"], chat_id=self.chat, harness_id=row.harness, model=row.model,
                        project=projects.project_field(record["id"], projects.LEAD))
            self.assertEqual(project_loop.limit_wait(self.state, record, [], time.time())[0], "")
            quota_hold.note(self.state, FLUX, "quota exceeded. Resets at 2099-01-01T00:00:00Z")
            self.assertEqual(project_loop.limit_wait(self.state, record, [], time.time())[0], "quota")


class TopicRowTest(MatrixCase):
    """E3 普通话题：派发 → 开工（本机和设备上），换个 Harness 的预选，交接摘要，备用池，渠道里 ``/agent`` 的默认模型。"""

    TOPIC = "7" * 32

    def test_the_five_cells(self):
        self.cells("E3", self.check)

    def check(self, scenario, world):
        workdir = ON_GPU1 if world.device else None
        self.switch_hint(world, workdir)
        if not world.device:
            self.picking(world)
            self.agent_binding(world)
        before = self.kept()
        self.both_ways(world.rows, lambda row: self.dispatched(row, self.TOPIC, workdir=workdir))
        if world.device:
            self.assertEqual(self.kept(), before, "设备上答成的一轮，清不掉本机“刚用完额度”的记录，也不添新的")

    def kept(self) -> dict:
        return {path.name: json.loads(path.read_text()) for path in (self.state / "backend-health").glob("*.json")}

    def picking(self, world):
        """备用池挑哪个，换配置时要不要写交接摘要。"""
        self.backups_agree(world.rows, tools=False)
        topic = {"job_id": 1, "backend": "none", "topic_id": self.TOPIC, "chat_id": self.chat}
        candidates = [butler_settings.WorkerRoute(row.harness, row.model) for row in world.rows]
        first = next((row for row in world.rows if not row.picked), None)
        picked, why = worker_failover.pick_candidate(self.app.topics, self.state, topic, candidates)
        self.assertEqual((picked and (picked.harness, picked.model), bool(why)),
                         (first and (first.harness, first.model), first is None))
        for row in world.rows:
            with self.subTest(route=f"{row.harness}:{row.model}", asks="交接摘要"):
                # 只看路由和最近的失败：登录、密钥是新一轮自己会说的，摘要写不成不挡换配置。
                stops = row.start == GONE or row.pick == SPENT
                self.assertEqual(bool(switch_handoff.unfit(self.state, row.harness, row.model)), stops)
                if row.start == SPENT:  # Antigravity 自己记着的额度，由写摘要前再问它的那一次说。
                    self.assertTrue(switch_handoff.start_refused(self.apps[row.harness].backend, self.on_app(row)[1]))

    def switch_hint(self, world, workdir):
        """换个 Harness：预选列表里第一个现在能用的，本机话题看本机，设备上的话题只看设备说的。"""
        for shown in (world.rows, world.rows[::-1]):
            choices = {f"{row.harness}:{row.model}": {"harness": row.harness, "model": row.model} for row in shown}
            with self.subTest(asks="换个 Harness", order=list(choices)):
                self.commands.clear()
                self.adapter.reset_mock()
                picked = harness_switch.other_harness_key(self.app.topics, self.state, SimpleNamespace(choices=choices),
                                                          {"harness_id": "none", "workdir": workdir or str(self.work)})
                self.assertEqual(picked, next((f"{row.harness}:{row.model}" for row in shown if not row.picked), ""))
                self.assertEqual((self.commands, self.adapter.call_count), ([], 0), "点开卡片时不起任何进程")

    def agent_binding(self, world):
        """渠道插件设置页存的四级绑定（Harness、供应商、模型、预算）读回来正是菜单上的那一项，供应商键不会被当成网关前缀：
        刚启动、缓存还空着时一样；存的时候在菜单上、后来插件停了或供应商下线的，也还是原来的模型，由开工前的检查去拒。"""
        choices = launch_models.available_models(self.app.topics, self.ctx)
        own = {"claude": "anthropic", "codex": "openai", "agy": "google", "dsh": DEEP.name}  # 模型名不带前缀的，菜单上归谁。
        if world.folded:
            self.assertEqual(choices[f"{OWN_ONLY[0]}:{OWN_ONLY[1]}"]["provider"], "sealed", "同一个账号在菜单上只有一个供应商")
        for row in world.rows:
            entry = choices.get(f"{row.harness}:{row.model}")
            head, slash, _ = row.model.partition("/")
            provider = entry["provider"] if entry else head if slash else own[row.harness]
            saved = {"harness": row.harness, "provider": provider, "model": row.model, "effort": "high"}
            for cache in ("空着", "读过了"):
                with self.subTest(route=f"{row.harness}:{row.model}", asks="/agent 的默认模型", same_account=cache):
                    if cache == "空着":
                        same_account.forget()
                    self.assertEqual(parse_model_binding(saved), (row.harness, row.model, "high"))


class AssistRowTest(MatrixCase):
    """E4 辅助模型：路由、经出口问一句、绕过出口直接问每家 Harness。"""

    def test_the_five_cells(self):
        self.cells("E4", self.check)

    def check(self, scenario, world):
        if world.device:  # 后台的一问一答只在本机：看本机的登录和额度，不听设备说的。
            with mock.patch.object(availability, "device_check", side_effect=AssertionError("问了设备")):
                self.both_ways(HERE, self.asked)
            return
        rows = [row for row in world.rows if row.harness in JUDGES]
        self.assertTrue(rows)
        self.both_ways(rows, self.asked)
        self.assertEqual((self.commands, self.adapter.call_count), ([], 0), "热路径上不查登录、不跑适配器")
        if scenario == "S2":  # 主轮的一次限流或服务端抖动过几分钟就好，不让辅助模型停下来。
            for error in ("rate_limited", "server_fault"):
                availability.observe(self.ctx, *ON_FLUX[2], status="failed", error=error)
                availability.sample(self.app, self.ctx)
                assist.forget()
                self.asked(Row(*ON_FLUX[2]))

    def asked(self, row):
        choice = butler_settings.AssistChoice(harness=row.harness, model=row.model, effort="high")
        butler_settings.update(self.state, assist=choice)
        assist.forget()
        found = assist.route(self.app.topics, assist.TRACK)
        backend, ctx = self.apps[row.harness].backend, self.on_app(row)[1]
        bare = row.model.partition("/")[2] or row.model
        if row.picked:
            self.assertEqual((found.first, found.about), (None, row.harness))
            # 没了的 ACP 代理连一问一答的能力也没有，先按这个说。
            self.assertIn((found.why, found.detail), [("unusable", row.picked)]
                          + ([("not_one_shot", "")] if row.harness == "acp" else []))
            with self.assertRaises(track_judge.Failed):
                assist.ask(assist.TRACK, "s", "{}", topics=self.app.topics, limit=5, cwd=self.state, log=lambda line: None)
        else:
            self.assertEqual((found.first.name, found.first.follow), (row.harness, row.model), found)
        if row.start != GONE:
            if not row.picked:
                self.assertEqual(asked_directly(backend, ctx, row.harness, row.model),
                                 ["" if not JUDGES[row.harness] else bare], "问的正是设置里的那个模型")
            return
        with self.assertRaises((AskFailed, track_judge.Failed)) as refused:
            asked_directly(backend, ctx, row.harness, row.model)
        self.assertEqual(refused.exception.reason, GONE)
        if row.harness != "acp":
            self.assertIn(row.says, refused.exception.detail)


class SettingsRowTest(MatrixCase):
    """E5 设置页与网页：模型目录、管家一段的行、辅助模型的现状、备用链的保存、欢迎页的 Harness 状态。"""

    def test_the_five_cells(self):
        self.cells("E5", self.check)

    def page(self):
        page = web_settings.WebSettings(SimpleNamespace(settings=None))
        choices = launch_models.available_models(self.app.topics, self.ctx)
        return page, choices, mock.patch.multiple(page, apps=mock.Mock(return_value=self.apps),
                                                  choices=mock.Mock(return_value=choices))

    def check(self, scenario, world):
        if world.device:  # 网页上设备话题的配置：说得出在哪台设备，本机才有的动作不亮。
            for row in world.rows:
                topic = {"harness_id": row.harness, "model": row.model, "effort": "high", "workdir": ON_GPU1}
                self.assertEqual(web_switch.topic_config(topic)["device"], "gpu1")
                here, there = (web_switch.harness_fields(self.apps, row.harness, row.model, workdir)["actions"]
                               for workdir in (str(self.work), ON_GPU1))
                self.assertLess(set(there), set(here))
            self.assertEqual((self.commands, self.adapter.call_count), ([], 0))
            return
        page, choices, settings_page = self.page()
        rules = web_rules.SettingsRules(self.app.topics)
        for row in world.rows:
            with self.subTest(route=f"{row.harness}:{row.model}"), settings_page:
                gone = web_settings.gone_of(self.ctx, row.harness, row.model)
                self.assertEqual(bool(gone), row.start == GONE)
                listed = f"{row.harness}:{row.model}" in choices
                chain = [butler_settings.WorkerRoute(row.harness, row.model, "high")]
                saved = butler_settings.Settings(harness=row.harness, model=row.model)
                shown = next(web_settings.row(found) for found in settings_rows.butler_setting_list(
                    saved, choices, 20, (), self.state) if found.key == "model")
                if gone:
                    self.assertFalse(listed, "目录不列发不出去的模型")
                    self.assertIn(f"已失效：{gone}", shown["text"])
                    self.assertRegex(shown["notice"], "[一-龥]")
                    with self.assertRaisesRegex(ValueError, "已失效"):
                        page.check_worker_chain(self.ctx, chain)
                else:
                    self.assertNotIn("已失效", shown["text"])
                    self.assertEqual(listed, not (world.folded and row.model == CLAUDE[1]), "同一个账号的同一个模型只列一次")
                    if listed:
                        self.assertEqual([found.model for found in page.check_worker_chain(self.ctx, chain)], [row.model])
                if row.harness in JUDGES and row.harness != "acp":
                    butler_settings.update(self.state, assist=butler_settings.AssistChoice(harness=row.harness, model=row.model))
                    assist.forget()
                    words = rules.assist_row(self.ctx, butler_settings.load(self.state))["words"]
                    self.assertEqual("现在用不了" in words, bool(row.picked), words)
                    self.assertTrue(row.picked or row.model.partition("/")[2] in words or row.model in words, words)
        # 欢迎页：Claude 没登录但有自己的网关能跑时不算用不了，dsh 的网关没就绪才说。
        down = dict(welcome.harnesses(self.apps, self.app.runtime)[1])
        self.assertEqual(set(down), {self.apps["dsh"].spec.title} if scenario == "S3" else set(), down)
        self.assertEqual((self.commands, self.adapter.call_count), ([], 0), "画设置页不查登录、不跑适配器")
        if scenario == "S3" and not world.installed:
            self.unplugged(world)

    def unplugged(self, world):
        """插件停用的那一下：目录文件、菜单当场就没有它的模型，就绪的旧答案也不再用，不等下一次刷新。"""
        kept = relay(self.home)
        with mock.patch.object(gateways, "all_gateways", return_value=(FLUX, DEEP, kept)):
            self.assertIn("codex:flux/gpt-6", launch_models.available_models(self.app.topics, self.ctx))
            self.assertEqual([availability.gateway_ready(kept, mode) for mode in ("preflight", "fast")], [True, True])
        launch_models.on_gateway_plugins_changed(self.state, "flux")
        launch_models.on_gateway_plugins_changed(self.state, kept.plugin.plugin_id)
        self.assertIsNone(availability.gateway_ready(kept), "以前问来的“就绪”不再算数")
        menu = launch_models.available_models(self.app.topics, self.ctx)
        for row in world.rows:
            self.assertNotIn(f"{row.harness}:{row.model}", menu)
            if row.harness not in ("dsh", "acp"):
                self.assertNotIn(row.model, self.saved(row.harness), "存着的目录里也没有它了")
        self.assertIn("codex:gpt-6", menu)
        self.assertIn("gpt-6", self.saved("codex"))

    def saved(self, harness) -> dict:
        return read_json(local_paths.state_cache_file(self.state, "launch-models", f"{harness}.json"))["models"]


class MatrixTest(unittest.TestCase):
    """矩阵本身：五个入口各有一组、25 格都有现场，每行写全了该写的。"""

    def test_there_are_twenty_five_cells_and_every_gap_says_why(self):
        rows = {"E1": ButlerRowTest, "E2": LeadRowTest, "E3": TopicRowTest, "E4": AssistRowTest, "E5": SettingsRowTest}
        self.assertEqual((set(rows), set(WORLDS)), (set(ENTRIES), set(SCENARIOS)))
        self.assertEqual(len(rows) * len(WORLDS), 25)
        for (entry, scenario), why in KNOWN_GAPS.items():
            self.assertTrue(entry in ENTRIES and scenario in SCENARIOS and why.strip(), (entry, scenario))
        for scenario, worlds in WORLDS.items():
            for row in itertools.chain(*(world.rows for world in worlds)):
                with self.subTest(scenario=scenario, route=f"{row.harness}:{row.model}"):
                    self.assertEqual(bool(row.start), bool(row.says), "拒发的线路要写明给用户的话")
                    self.assertTrue(row.picked or not row.start, "开工前拒的，挑线路时也不该挑它")


if __name__ == "__main__":
    unittest.main()
