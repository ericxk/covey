"""Structure tests: they read the package source and the setup script, or start the entry
scripts in bin/ as real processes. scripts/test_map.py runs this module for every change.

- Every card action kind the code emits is in the one accepted table, and each one a topic's click
  can carry names one BridgeApp component method that takes it; every kind and form-button name
  prefix has exactly one taker (a click controller of app/unified.py or that method).
- Every CardKit write takes its sequence from card_sequence.reserve.
- Services, boot.json, setup scripts, Codex (workspace reader) and an extension's isolated
  interpreter start bin/ files by path, so unit imports alone cannot show that a moved
  module still runs.
- The backend table matches what is registered and what setup probes.
- Every repo path the docs name in backticks or link to exists (names the code lacks are only printed).
- Every environment variable and command-line option the code reads has its row in docs/configuration.md.
- The entries that broke in use behind a replaced function each have a test that replaces nothing of this repository.
"""

import ast
import importlib
import importlib.util
import inspect
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from concurrent.futures import ThreadPoolExecutor
from operator import attrgetter
from pathlib import Path
from unittest import mock

from support import REPO, routed_scan
from support.checkout import local_checkout
from support.source_cache import parse, read, walk
from support.source_imports import imported_modules, imports, load_time_imports, module_name
from support.stand_ins import stand_ins
from support.world import UnifiedCase
import test_availability_matrix as availability_matrix

from covey.app import app as bridge_app, availability
from covey.app.butler import track_judge
from covey.app.card_actions import ACTIONS, MOVED_CARDS, card_object
from covey.app.launch.harness_switch import KINDS as SWITCH_KINDS
from covey.app.harnesses import components
from covey.cards.directory import DIRECTORY_FORM_PREFIX
from covey.app.card_actions import GROUP_KINDS  # The retired 群聊 card's kinds: a click only gets one sentence (T987).
from covey.app.panels.group_menu import KIND as GROUP_MENU_KIND
from covey.cards.answer_card import MEMORY_ACCEPT_KIND
from covey.cards.digest import MEMORY_KIND, WORKTREE_KIND
from covey.cards.project_proposal import KINDS as TIDY_KINDS
from covey.cards.topic_promote import KINDS as PROMOTE_KINDS
from covey.cards.quick_ask import KINDS as QUICK_KINDS
from covey.cards.overview import DISMISS as OVERVIEW_DISMISS, UNDO as OVERVIEW_UNDO
from covey.cards.board import KINDS as BOARD_KINDS
from covey.cards.app_setup import SKIP as APP_SETUP_SKIP, START as APP_SETUP_START
from covey.cards.welcome import KIND as WELCOME_KIND
from covey.cards.batch_switch import KINDS as BATCH_SWITCH_KINDS
from covey.cards.first_import import KINDS as IMPORT_KINDS
from covey.cards.web_login import KINDS as WEB_LOGIN_KINDS
from covey.cards import launch_config
from covey.cards.rewind import KINDS as REWIND_KINDS
from covey.cards.workspace_manager import MANAGER_PREFIX
from covey.cards.held_note import NOTE_KIND
from covey.cards.proxy_panel import KINDS as PROXY_PANEL_KINDS
from covey.cards.proxy_resend import RESEND as PROXY_RESEND, SUGGEST as PROXY_SUGGEST
from covey.cards.owner_send import (ASK as OWNER_SEND_ASK, DROP as OWNER_SEND_DROP, PICK as OWNER_SEND_PICK,
                                    SEND as OWNER_SEND)
from covey.cards.steer_receipts import CHECK_KIND, REQUEUE_KIND, WITHDRAW_KIND
from covey.core import extensions, one_shot, providers
from covey.core.harness import AskFailed, HARNESS_REGISTRY, backend_capability_contexts
from covey.core.jobs import JOB_STOP_ACTION_KIND
from covey.cards.collab_card import KIND as COLLAB_STOP
from covey.cards.project_card import TALK_KIND as PROJECT_TALK, TALK_SEND_KIND as PROJECT_TALK_SEND
from covey.cards.project_slash import KINDS as PROJECT_SLASH_KINDS
from covey.cards.review import FOLD_CLOSE_KIND
from covey.cards.rich_body import FIGURE_KIND
from covey.cards.ui_card import UI_KIND
from covey.cards.daily_briefing import KIND as BRIEFING_KIND
from covey.core.paths import BIN_DIR, entry_script, tool_root
from covey.core.roster import CORE_HARNESSES, CORE_RETIRED, HARNESSES, LIVE_QUESTIONS, NAMES, PAUSED_QUESTIONS, RETIRED


PACKAGE = REPO / "covey"
BIN = REPO / "bin"
# Not task-card buttons: the directory picker matches its own clicks first; bridge_restarted is a runner inbox message.
OTHER_ROUTES = {"bridge_directory", "bridge_restarted"}


class CardActionTableTest(unittest.TestCase):
    def test_every_emitted_kind_is_accepted(self):
        literal = re.compile(r"""["']kind["']\s*:\s*["'](bridge_[a-z_]+)["']""")
        emitted = {kind for path in PACKAGE.rglob("*.py") for kind in literal.findall(read(path))}
        constants = {JOB_STOP_ACTION_KIND, NOTE_KIND, CHECK_KIND, REQUEUE_KIND, WITHDRAW_KIND,
                     *PROXY_PANEL_KINDS}
        self.assertEqual((emitted | constants) - OTHER_ROUTES - set(ACTIONS), set())

    def test_every_topic_kind_names_one_component_method(self):
        # The reverse: BridgeApp hands a topic's click to the method its kind names (card_handler), which takes
        # (ctx, event). The owner's cards the Bridge takes before topic routing name none (app/unified.py).
        before_routing = PROXY_PANEL_KINDS | set(GROUP_KINDS) | {PROXY_RESEND, PROXY_SUGGEST}
        before_routing |= set(extensions.card_kinds())  # An enabled extension's cards (its features claim them).
        before_routing |= {OVERVIEW_DISMISS, OVERVIEW_UNDO}  # 手上的事's 这些都不用回答了 and its 撤销 (app/panels/overview.py).
        before_routing |= BOARD_KINDS  # The 看板's 刷新 and 记为看过 (app/panels/digest.py).
        before_routing |= {MEMORY_KIND}  # 整理记忆's 撤销 on the evening digest (app/panels/digest.py).
        before_routing |= {WORKTREE_KIND}  # 话题 worktree's 清掉 on the evening digest (app/panels/digest.py).
        before_routing |= {APP_SETUP_START, APP_SETUP_SKIP}  # 飞书应用待补 (app/panels/app_setup.py).
        before_routing |= WEB_LOGIN_KINDS  # 网页登录确认 (app/web/web_login.py).
        before_routing |= {WELCOME_KIND}  # 发这句 on the welcome card (app/panels/welcome.py).
        before_routing |= {GROUP_MENU_KIND}  # A personal group's menu card (app/panels/group_menu.py).
        before_routing |= {MEMORY_ACCEPT_KIND}  # 采纳 under an answer card's line (app/memory/memory_collect.py AcceptLine).
        before_routing |= set(TIDY_KINDS)  # 整理专项's cards (app/project/project_tidy.py).
        before_routing |= set(PROMOTE_KINDS)  # 转成专项提醒's card (app/project/topic_promote.py).
        before_routing |= set(QUICK_KINDS)  # 交给它补充 on 忙时快问's card (app/steer/quick_ask.py).
        before_routing |= {COLLAB_STOP}  # 停止这次协作 on the 协作卡 (app/collab/collab_cards.py).
        before_routing |= {FOLD_CLOSE_KIND}  # A click on the text of 这一轮中途的汇报 under a relay (app/clicks/fold_close.py).
        before_routing |= {FIGURE_KIND}  # A figure's state button (app/clicks/figure_flip.py).
        before_routing |= {UI_KIND}  # A choice on a ui block's input (app/clicks/ui_input.py).
        before_routing |= {OWNER_SEND, OWNER_SEND_DROP, OWNER_SEND_PICK,
                           OWNER_SEND_ASK}  # The 代发草稿 card (app/proxy/owner_send.py).
        before_routing |= BATCH_SWITCH_KINDS  # The 批量换配置 card (app/butler/batch_switch.py).
        before_routing |= IMPORT_KINDS  # The 首次导入 card (app/panels/first_import.py).
        before_routing |= {PROJECT_TALK, PROJECT_TALK_SEND}  # Direct talk to a project's lead (app/project/project_talk.py).
        before_routing |= set(PROJECT_SLASH_KINDS)  # /p picker & disambiguation card clicks (app/project/project_slash.py).
        before_routing |= {BRIEFING_KIND}  # 确认开工选中项 on the 群日报 card (app/panels/daily_briefing.py).
        init = next(node for node in walk(parse(read(PACKAGE / "app" / "app.py")))
                    if isinstance(node, ast.FunctionDef) and node.name == "__init__")
        components = {node.targets[0].attr: getattr(bridge_app, node.value.func.id) for node in walk(init)
                      if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Attribute)
                      and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)}
        for kind, action in ACTIONS.items():
            with self.subTest(kind=kind):
                if kind in before_routing:
                    self.assertEqual(action.handler, "")
                    continue
                component, method = action.handler.split(".")
                handler = getattr(components[component], method)
                self.assertEqual(list(inspect.signature(handler).parameters), ["self", "ctx", "event"])


# The kinds the launch card's choices carry (app/launch/model_picker.py), matched before the closed set.
LAUNCH_KINDS = {launch_config.HARNESS_ACTION, launch_config.PROVIDER_ACTION, launch_config.MODEL_ACTION,
                launch_config.BUDGET_ACTION, launch_config.WORK_MODE_ACTION,
                launch_config.WORKSPACE_ACTION, launch_config.MODE_ACTION, launch_config.PAGE_ACTION,
                launch_config.DEVICE_ACTION}
# Form buttons carry no kind: their name's prefix says whose they are. 开始任务 goes on to its topic's
# BridgeApp (submit_launch_form in app/launch/launch_submit.py); the others to a controller.
FORM_PREFIXES = {MANAGER_PREFIX: None, launch_config.PICKER_PREFIX: None, DIRECTORY_FORM_PREFIX: None,
                 launch_config.SUBMIT_PREFIX: "launch.submit_launch_form"}


class ClickControllerTest(UnifiedCase):
    """Rule 8: a click the Bridge knows has exactly one taker. app/unified.py walks EARLY (by the
    event), then the closed set of kinds, then PANELS (by the value); what none claims goes on to its
    topic's BridgeApp, which takes it by the method ACTIONS names (or a launch form's 开始任务)."""

    def takers(self, event, form_handler=None):
        raw = card_object(event, "action_value")
        action = ACTIONS.get(raw.get("kind"))
        return ([name for name in self.app.EARLY if attrgetter(name)(self.app).matches(event)]
                + [type(f).__name__ for f in self.app.extension_features if hasattr(f, "matches") and f.matches(event)]
                + [name for name in self.app.PANELS if attrgetter(name)(self.app).matches(raw)]
                + [taker for taker in (action and action.handler, form_handler) if taker])

    def test_every_kind_has_one_taker(self):
        kinds = set(ACTIONS) | LAUNCH_KINDS | SWITCH_KINDS | REWIND_KINDS | OTHER_ROUTES - {"bridge_restarted"}
        for kind in sorted(kinds):
            with self.subTest(kind=kind):
                self.assertEqual(len(self.takers({"action_value": {"kind": kind}})), 1)

    def test_every_form_button_prefix_has_one_taker(self):
        for prefix, handler in FORM_PREFIXES.items():
            with self.subTest(prefix=prefix):
                self.assertEqual(len(self.takers({"action_name": prefix + "0" * 24}, handler)), 1)

    def test_every_emitted_name_prefix_is_listed(self):
        # What the test above walks is typed by hand: a prefix the code starts emitting has to be in it. Whole
        # literals and an f-string's head, as a *_PREFIX constant or inline. Other names ("submit", "find")
        # carry a kind in their value, which test_every_emitted_kind_is_accepted reads.
        emitted = set()
        for path in PACKAGE.rglob("*.py"):
            for node in walk(parse(read(path))):
                head = node.values[0] if isinstance(node, ast.JoinedStr) and node.values else node
                if isinstance(head, ast.Constant) and isinstance(head.value, str):
                    emitted.add(head.value)
        moved = {prefix for _, prefix in MOVED_CARDS}  # card_actions.py: what a feature that was taken out once emitted.
        self.assertEqual({text for text in emitted if re.fullmatch(r"bridge_[a-z_]+_", text)} - moved, set(FORM_PREFIXES))

    def test_the_managers_choice_on_the_launch_card_is_the_managers(self):
        # 管理工作区 is an option of the launch card's workspace choice: the earlier controller takes it.
        event = {"action_value": {"kind": launch_config.WORKSPACE_ACTION}, "option": launch_config.MANAGE_OPTION}
        self.assertEqual(self.takers(event), ["workspace_manager", "launch_model_picker"])

    def test_every_table_entry_claims_with_the_same_arguments(self):
        for name in self.app.EARLY + self.app.PANELS:
            with self.subTest(controller=name):
                claim = attrgetter(name)(self.app).claim
                self.assertEqual(list(inspect.signature(claim).parameters), ["ctx", "event", "raw", "owner"])


class CardSequenceScanTest(unittest.TestCase):
    def test_every_cardkit_write_takes_its_sequence_from_reserve(self):
        computed = re.compile(r"sequence\s*\+=|sequence['\"]?\]?\s*=\s*max\(|max\(int\(time\.time\(\)\)")
        found = [f'{path.relative_to(PACKAGE)}:{n}' for path in PACKAGE.rglob('*.py')
                 if 'backends' not in path.parts and path.name != 'card_sequence.py'
                 for n, line in enumerate(read(path).splitlines(), 1) if computed.search(line)]
        self.assertEqual(found, [])


ENTRIES = {
    "covey_app_setup.py": "covey.service.app_check",
    "covey_doctor.py": "covey.service.doctor",
    "covey_butler_mcp.py": "covey.core.butler_mcp",
    "covey_browser.py": "covey.service.browser_host",
    "covey_browser_mcp.py": "covey.core.browser_mcp",
    "covey_mcp_tap.py": "covey.core.mcp_tap",
    "covey_memguard.py": "covey.service.memguard",
    "covey_pairing.py": "covey.service.pairing",
    "covey_service.py": "covey.service.manager",
    "covey_service_install.py": "covey.service.install",
    "covey_install.py": "covey.service.installer",
    "covey_install_browser.py": "covey.feishu.install_browser",
    "covey_maintenance.py": "covey.core.maintenance",
    "covey_paths.py": "covey.core.paths",
    "covey_app_console.py": "covey.feishu.app_console",
    "covey_workspaces.py": "covey.core.workspaces",
    "covey_memory.py": "covey.core.memory_search",
    "covey_repo.py": "covey.core.repomap",
    "covey_history.py": "covey.core.history_index",
    "covey_figure.py": "covey.core.figure",
    "covey_ui.py": "covey.core.ui_command",
    "covey_import.py": "covey.core.first_import",
    "agy_as.py": "covey.backends.agy.account_homes",
    "covey_ledger.py": "covey.app.panels.owner_ledger",
    "covey_briefing.py": "covey.app.panels.daily_briefing",
    "covey_inbound.py": "covey.core.inbound_ledger",
    "covey_devices.py": "covey.service.device_check",
    "covey_device.py": "covey.core.device_cli",
    "covey_bg.py": "covey.core.bg_cli",
    "covey_checkpoint.py": "covey.core.checkpoint_cli",
    "covey_plugins.py": "covey.service.plugins",
    "covey_web.py": "covey.service.web_cli",
    "covey_feishu_web.py": "covey.feishu.web_client",
    "covey_workspace_reader.py": "covey.backends.codex.workspace_reader",
    "covey_codex_quota.py": "covey.backends.codex.quota",
    "covey_tool_guard.py": "covey.backends.claude.tool_guard",
    "covey_git_guard.py": "covey.core.git_guard",
    "covey_danger_guard.py": "covey.core.danger_guard",
    "covey_state.py": "covey.state.cli",
    "covey_state_migrate.py": "covey.service.state_verify",
    "covey_hub.py": "covey.service.hub_host",
}


# The entries an enabled extension brings in its bin/: a release puts them in bin/ (scripts/assemble_release.py), over a
# core forwarder of the same name; they are that extension's to test, never named here.
EXTENSION_ENTRIES = {path.name for directory in extensions.package_dirs() for path in (directory / "bin").glob("*.py")}


def present(table):
    """The entries of ``table`` this checkout has (an extension's own, EXTENSION_ENTRIES, are left to it)."""
    return {k: v for k, v in table.items() if k not in EXTENSION_ENTRIES}


# Packages a layer of covey/ must not import (repo review R3; service since round 2 B1). state/ is the 状态服务, below them
# all: its process runs a release's covey/state alone, whatever release the rest of its callers run (StateServiceTest).
LAYERS = {"backends": {"app", "feishu", "cards", "hub", "service"}, "cards": {"app", "feishu", "hub", "service"},
          "core": {"app", "cards", "feishu", "hub", "service"}, "feishu": {"app", "cards", "hub"},
          "hub": {"app", "backends", "cards", "feishu", "service"}, "service": {"app", "cards"},
          "state": {"app", "backends", "cards", "core", "feishu", "hub", "service"}}

def foreign_backends(source, package):
    """What a module of backends/<X> (``package``) imports from covey besides backends/<X>,
    backends/gateway and core."""
    own = package.split(".")[2]
    return [(module, line) for module, line in imported_modules(source, package)
            if module.split(".")[0] == "covey" and not (module.split(".")[1:2] == ["core"] or (
                module.split(".")[1:2] == ["backends"] and module.split(".")[2:3] in ([own], ["gateway"])))]


def above_its_layer(source, package):
    """What a module of ``package`` imports from a layer LAYERS bars its own layer from."""
    barred = LAYERS.get("".join(package.split(".")[1:2]), ())
    return [(module, line) for module, line in imported_modules(source, package)
            if module.split(".")[0] == "covey" and "".join(module.split(".")[1:2]) in barred]


def run_entry(name, *args, python=sys.executable, env=None):
    # A foreign cwd and no PYTHONPATH: only the script's own directory may make
    # the package importable, exactly as for services and backend launchers.
    with tempfile.TemporaryDirectory() as cwd:
        return subprocess.run([python, "-B", str(local_checkout() / "bin" / name), *args], cwd=cwd, capture_output=True, text=True,
                              timeout=60, env=env or {"PATH": os.environ.get("PATH", ""), "HOME": cwd})


class EntrypointTests(unittest.TestCase):
    def test_every_entry_runs_its_module_as_main(self):
        shims = {}
        for path in BIN.glob("*.py"):
            calls = [n for n in walk(parse(read(path))) if isinstance(n, ast.Call)
                     and getattr(n.func, "attr", "") == "run_module"]
            if calls:
                self.assertEqual([kw.arg for kw in calls[0].keywords], ["run_name", "alter_sys"], path.name)
                shims[path.name] = calls[0].args[0].value
        # An extension's entries in a release's bin/ are its own files (its tests check them).
        for name in EXTENSION_ENTRIES & shims.keys():
            shims.pop(name)
        self.assertEqual(shims, present(ENTRIES))
        # The bridge starts task runners itself; neither is a module shim. The entry names from before the rename
        # (2026-11-14) went after 0.2.0 (CHANGELOG): no forwarder is left.
        self.assertEqual({p.name for p in BIN.glob("*.py")} - EXTENSION_ENTRIES,
                         {*present(ENTRIES), "covey_bridge.py", "covey_runner.py"})
        for module in present(ENTRIES).values():
            if module.split(".")[0] != "covey" and not extensions.enabled():
                continue  # An extension's compat shim; the extension is off.
            self.assertIsNotNone(importlib.util.find_spec(module), module)

    def test_importing_an_entry_does_not_run_it(self):
        # Deployment helpers used to import names such as covey_service.register by module name.
        result = subprocess.run([sys.executable, "-B", "-c", "import covey_service; print('ok')"],
                                cwd=local_checkout() / "bin", capture_output=True, text=True, timeout=60)
        self.assertEqual((result.returncode, result.stdout), (0, "ok\n"), result.stderr[-2000:])

    def test_entries_start_from_their_paths(self):
        # Each entry is a process of its own; started a few at a time, they take a fraction of the time one by one did.
        entries = [(name, ("--help",)) for name in sorted(present(ENTRIES))]
        runs = [*entries, ("covey_bridge.py", ("--harness", "unified", "--help"))]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda run: run_entry(run[0], *run[1]), runs))
        done = dict(zip(range(len(runs)), results))
        for i, (name, _) in enumerate(entries):
            with self.subTest(name):
                self.assertEqual(done[i].returncode, 0, done[i].stderr[-2000:])
                self.assertTrue(done[i].stdout.startswith("usage: " + name), done[i].stdout[:200])
        result = done[len(entries)]
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("--harness-config", result.stdout)

    def test_entries_import_their_own_package_not_the_cwd_one(self):
        # The service runs with PYTHONPATH=":..." (an empty entry is the cwd) and its
        # cwd is a checkout that has its own covey.
        with tempfile.TemporaryDirectory() as cwd:
            decoy = Path(cwd) / "covey"
            decoy.mkdir()
            (decoy / "__init__.py").write_text("raise SystemExit('imported the cwd package')\n")
            env = {"PATH": os.environ.get("PATH", ""), "HOME": cwd, "PYTHONPATH": ":"}
            for name, args in (("covey_paths.py", ["--help"]),
                               ("covey_bridge.py", ["--harness", "unified", "--help"])):
                result = subprocess.run([sys.executable, "-B", str(local_checkout() / "bin" / name), *args], cwd=cwd, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, name + ": " + result.stderr[-500:])

    def test_launchers_resolve_entry_paths(self):
        self.assertEqual(BIN_DIR, BIN.resolve())
        self.assertEqual(tool_root(), REPO.resolve())
        for name in ("covey_workspace_reader.py", "covey_service.py"):
            self.assertTrue(entry_script(name).is_file(), name)
        for bad in ("covey/core/paths.py", "../bin/covey_service.py", "covey_service"):
            with self.assertRaises(ValueError):
                entry_script(bad)

    def test_package_inits_stay_empty(self):
        # An extension's isolated interpreter imports a handful of modules; an __init__ must not pull in the rest.
        for init in (REPO / "covey").rglob("__init__.py"):
            self.assertEqual(read(init), "", init)

    def test_layers_import_only_downwards(self):
        # Not even inside a function: the Manager and the maintenance command load core alone, the
        # backends run in task runners (rule 7), cards/ only renders. Nor under TYPE_CHECKING (round 2 D):
        # those do not run, but a type a layer names from above it is a dependency all the same.
        found = [f"{path.relative_to(PACKAGE)}:{line} {module}" for path in sorted(PACKAGE.rglob("*.py"))
                 for module, line in above_its_layer(read(path), module_name(path.parent))]
        self.assertEqual(found, [])

    def test_above_its_layer_sees_every_import_form(self):
        source = "\n".join(("import covey", "from covey import app, core", "import json",
                            "from covey.app import runtime", "from covey.feishu.sdk import call",
                            "import covey.service.doctor", "from ..app import card_actions",
                            "from ..core import state", "from . import elements",
                            "def f():\n    from covey import feishu",
                            "if TYPE_CHECKING:\n    from covey.app.runtime import Runtime"))
        self.assertCountEqual([module for module, _ in above_its_layer(source, "covey.cards")], [
            "covey.app", "covey.app.runtime", "covey.feishu.sdk",
            "covey.service.doctor", "covey.app.card_actions", "covey.feishu",
            "covey.app.runtime"])

    def test_a_backend_imports_only_its_own_modules_the_gateway_and_core(self):
        # One Harness's code does not reach into another's (round 2 B took a backend off Codex's gateway catalog and
        # UUID pattern); what they share is in backends/gateway (the model gateway) or core. Relative imports,
        # imports inside functions and under TYPE_CHECKING count too.
        found = [f"{path.relative_to(PACKAGE)}:{line} {module}" for path in sorted((PACKAGE / "backends").rglob("*.py"))
                 if path.parent != PACKAGE / "backends"
                 for module, line in foreign_backends(read(path), module_name(path.parent))]
        self.assertEqual(found, [])

    def test_foreign_backends_sees_every_import_form(self):
        source = "\n".join(("import covey.backends.codex.gateway", "from covey.backends import codex",
                            "from covey.backends.codex.sessions import UUID_RE", "from ..claude import models",
                            "from . import home", "from covey.backends import gateway, dsh",
                            "from covey.core import harness", "import covey.core.state",
                            "def f():\n    from covey.app import runner_ipc",
                            "if TYPE_CHECKING:\n    from covey.cards.streaming import CardRuntime",
                            "from ...core import roster", "from ...app.unified import x", "import json"))
        self.assertCountEqual([module for module, _ in foreign_backends(source, "covey.backends.dsh")], [
            "covey.backends.codex.gateway", "covey.backends.codex",
            "covey.backends.codex.sessions", "covey.backends.claude", "covey.app.runner_ipc",
            "covey.cards.streaming", "covey.app.unified"])

    @staticmethod
    def import_cycles(prefix=""):
        """The groups of modules that import each other, ``prefix`` limiting the graph to a package; inside
        functions too."""
        graph = {}
        for path in PACKAGE.rglob("*.py"):
            graph[module_name(path)] = {
                f"{module}.{name}" if name and (PACKAGE.parent / module.replace(".", "/") / f"{name}.py").exists()
                else module for module, name, _ in imports(path) if module.startswith("covey.")}
        graph = {name: {dep for dep in deps if dep.startswith(prefix)} for name, deps in graph.items()
                 if name.startswith(prefix)}
        reach = {}
        for start in graph:
            seen, todo = set(), [start]
            while todo:
                todo += [dep for dep in graph.get(todo.pop(), ()) if dep not in seen and not seen.add(dep)]
            reach[start] = seen
        return sorted({tuple(sorted(other for other in reach[name] if name in reach.get(other, ())))
                       for name in graph if name in reach[name]})

    def test_the_only_import_cycles_are_the_known_ones(self):
        # Inside functions too. Round 2 B1 broke app.detached <-> app.policy_guard; a new cycle fails here.
        self.assertEqual(self.import_cycles(), [
            ("covey.core.state", "covey.core.store"),
            ("covey.feishu.web_client", "covey.feishu.web_service")])

    def test_app_has_no_import_cycle(self):
        # The app's modules, function-level imports counted: every strongly connected group is one module.
        self.assertEqual(self.import_cycles("covey.app."), [])

    def test_no_module_imports_another_ones_private_names(self):
        # Repo review R3: app/ took feishu.media's and launch's underscored helpers; they are public now.
        found = [f"{path.relative_to(PACKAGE)}:{line} {module}.{name}" for path in sorted(PACKAGE.rglob("*.py"))
                 for module, name, line in imports(path) if name and name.startswith("_")
                 and module.startswith("covey.") and module != module_name(path)]
        self.assertEqual(found, [])

    def test_app_builds_no_card_json(self):
        # Repo review R8: card JSON is drawn in cards/, so a diff outside it does not change a card
        # (rule 9). Reading one (e.get("tag")) is fine.
        found = [f"{path.relative_to(PACKAGE)}:{n}" for path in sorted((PACKAGE / "app").rglob("*.py"))
                 for n, line in enumerate(read(path).splitlines(), 1) if re.search(r"""["']tag["']\s*:""", line)]
        self.assertEqual(found, [])

    def test_no_object_calls_a_private_method_of_the_questions_facade(self):
        # Repo review R5: its parts call each other (questions.native, .checkpoints, .display) and its
        # public methods; the private forwarding methods are gone.
        found = [f"{path.relative_to(PACKAGE)}:{n}" for path in sorted(PACKAGE.rglob("*.py"))
                 for n, line in enumerate(read(path).splitlines(), 1) if re.search(r"\bquestions\._[a-z]", line)]
        self.assertEqual(found, [])

    def test_topic_number_lookup_scans_stay_unified_in_core_topics(self):
        # T-number lookups across topics/ must share core/topics.py's incremental index instead of scanning folders.
        scan_funcs = {"topic_files", "scandir", "listdir"}
        scan_attrs = {"topic_files", "scandir", "listdir", "iterdir", "glob", "rglob"}

        def _own_nodes(fn_node):
            """Yield AST nodes belonging directly to ``fn_node`` without descending into nested defs/classes."""
            stack = list(fn_node.body)
            while stack:
                cur = stack.pop()
                yield cur
                for child in ast.iter_child_nodes(cur):
                    if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        stack.append(child)

        def _contains_const(node, value: str) -> bool:
            return any(isinstance(sub, ast.Constant) and sub.value == value for sub in ast.walk(node))

        def _contains_name(node, names: set[str]) -> bool:
            return any(isinstance(sub, ast.Name) and sub.id in names for sub in ast.walk(node))

        def _is_topic_number_scan(fn_node) -> bool:
            nodes = list(_own_nodes(fn_node))
            has_scan = any(
                isinstance(n, ast.Call) and (
                    (isinstance(n.func, ast.Name) and n.func.id in scan_funcs)
                    or (isinstance(n.func, ast.Attribute) and n.func.attr in scan_attrs)
                )
                for n in nodes
            )
            if not has_scan:
                return False
            has_topic_number_read = any(
                (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
                 and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == "topic_number")
                or (isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
                    and n.slice.value == "topic_number")
                for n in nodes
            )
            if not has_topic_number_read:
                return False
            num_vars: set[str] = set()
            for n in nodes:
                if isinstance(n, ast.Assign) and _contains_const(n.value, "topic_number"):
                    for target in n.targets:
                        if isinstance(target, ast.Name):
                            num_vars.add(target.id)
                elif isinstance(n, ast.AnnAssign) and n.value is not None and _contains_const(n.value, "topic_number"):
                    if isinstance(n.target, ast.Name):
                        num_vars.add(n.target.id)
                elif isinstance(n, ast.NamedExpr) and _contains_const(n.value, "topic_number"):
                    num_vars.add(n.target.id)
            for n in nodes:
                if isinstance(n, ast.Compare):
                    ops = tuple(type(op) for op in n.ops)
                    if any(op in (ast.Eq, ast.NotEq, ast.In, ast.NotIn) for op in ops):
                        sides = [n.left, *n.comparators]
                        refs_num = any(
                            _contains_const(s, "topic_number") or (num_vars and _contains_name(s, num_vars))
                            for s in sides
                        )
                        non_trivial = any(
                            not (isinstance(s, ast.Constant) and s.value in (None, 0, "", True, False))
                            and not (isinstance(s, ast.Call) and isinstance(s.func, ast.Name) and s.func.id == "type")
                            and not (isinstance(s, ast.Name) and s.id in {"int", "str", "bool"})
                            and not _contains_const(s, "topic_number")
                            and not (isinstance(s, ast.Name) and s.id in num_vars)
                            for s in sides
                        )
                        if refs_num and non_trivial:
                            return True
                elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store):
                    if _contains_const(n.slice, "topic_number") or (num_vars and _contains_name(n.slice, num_vars)):
                        return True
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "setdefault":
                    if n.args and (_contains_const(n.args[0], "topic_number")
                                   or (num_vars and _contains_name(n.args[0], num_vars))):
                        return True
            return False

        # Self-check the AST detector against synthetic regressions and benign patterns.
        bad_eq = ast.parse(
            "def f(s, want):\n    for p in topic_files(s):\n        n = read_object(p).get('topic_number')\n        if n == want: return p\n"
        ).body[0]
        bad_idx = ast.parse(
            "def g(s):\n    out = {}\n    for e in os.scandir(s):\n        x = read_object(e)['topic_number']\n        out[x] = e.name\n"
        ).body[0]
        benign = ast.parse(
            "def h(s):\n    '''topic_number == x'''\n    rows = []\n    for p in topic_files(s):\n        n = read_object(p).get('topic_number')\n        if type(n) is int and n > 0:\n            rows.append({'number': n})\n    return rows\n"
        ).body[0]
        self.assertTrue(_is_topic_number_scan(bad_eq))
        self.assertTrue(_is_topic_number_scan(bad_idx))
        self.assertFalse(_is_topic_number_scan(benign))

        offenders = []
        # core/topics.py owns the shared cache; service/state_verify.py audits raw disk files against SQLite bypassing caches.
        allowed = {"core/topics.py", "service/state_verify.py"}
        for path in sorted(PACKAGE.rglob("*.py")):
            rel = str(path.relative_to(PACKAGE))
            if rel in allowed:
                continue
            source = read(path)
            if "topic_number" not in source:
                continue
            tree = ast.parse(source, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_topic_number_scan(node):
                    offenders.append(f"{rel}:{node.lineno} {node.name}")
        self.assertEqual(offenders, [], "按 T 号查话题必须统一走 covey.core.topics.topic_number_index / find_topic_by_number")

    def test_command_guard_env_parsing_stays_unified_in_shell_words(self):
        # Local danger_guard and device_access G4 must both parse POSIX/GNU env options via shell_words.parse_env.
        for rel in ("core/danger_guard.py", "core/device_access.py"):
            source = read(PACKAGE / rel)
            self.assertIn("parse_env", source, f"{rel} 必须复用 covey.core.shell_words.parse_env")
            self.assertNotIn("--split-string", source, f"{rel} 不得私自拷贝 env --split-string 解析逻辑")

    def test_the_proxy_parts_import_only_downwards_and_the_web_side_takes_no_record_lock(self):
        # Repo review R9: Proxy holds its parts; the web side (sending as the owner, the tool's login) imports
        # none of the others but the send side, the commands and the take-in only its reads, the topics none,
        # and the web side runs the tool outside Proxy.lock (rule 1).
        app = PACKAGE / "app" / "proxy"
        parts = {f"covey.app.proxy.{name}" for name in ("proxy", "proxy_commands", "proxy_send", "proxy_panel",
                                                           "proxy_resend", "proxy_intake", "proxy_topics")}
        send = {"covey.app.proxy.proxy_send"}
        allowed = {"proxy_send": set(), "proxy_commands": send, "proxy_intake": send,
                   "proxy_topics": set()}
        for name, may in allowed.items():
            found = {module for module, _, _ in imports(app / f"{name}.py") if module in parts}
            self.assertEqual(found, may, name)
        sender_files = [d / name for d in extensions.package_dirs() for name in ("proxy_sender.py", "proxy_login.py")
                        if (d / name).exists()]
        for path in (app / "proxy_send.py", *sender_files):  # No extension, no sender files (the public export).
            self.assertNotRegex(read(path), r"\bself\.proxy\.lock\b", path.name)


class RosterTest(unittest.TestCase):
    def test_every_backend_module_defines_its_spec_store_and_registration(self):
        for name, harness in HARNESSES.items():
            module = importlib.import_module(harness.module)
            spec = getattr(module, name.upper().replace("-", "_") + "_SPEC")
            self.assertEqual(spec.name, name)
            self.assertTrue(callable(getattr(importlib.import_module(harness.store_module or harness.module),
                                             harness.store)))
            HARNESS_REGISTRY.create(name)  # Raises for a backend that never registered.

    def test_the_harnesses_with_uuid_sessions_share_core_s_pattern(self):
        # Round 2 D: claude/sessions.py compiled a copy of it (the same object only through re's cache).
        # Round 3: the backends import it from core/harness.py, no alias in between. The expression is written once.
        from covey.backends.claude import completion
        from covey.core.harness import UUID_RE
        uuids = {name for name, harness in HARNESSES.items() if getattr(importlib.import_module(harness.module),
                 name.upper().replace("-", "_") + "_SPEC").session_pattern is UUID_RE}
        self.assertEqual(uuids, {"claude", "codex", "agy"})
        self.assertIs(completion.UUID_RE, UUID_RE)
        self.assertEqual([str(path.relative_to(PACKAGE)) for path in sorted(PACKAGE.rglob("*.py"))
                          if UUID_RE.pattern in read(path)], ["core/harness.py"])

    def test_question_modes_do_not_overlap(self):
        self.assertEqual(LIVE_QUESTIONS & PAUSED_QUESTIONS, set())
        self.assertEqual(NAMES[0], "codex")

    def test_retired_harnesses_are_out_of_the_roster(self):
        self.assertEqual(set(RETIRED) & set(HARNESSES), set())
        # Their old topics and records keep the name they showed. The core's own table only: an enabled extension
        # adds the Harnesses it retired to the merged one (core/extensions.py RETIRED_HARNESSES), the core's kept as they are.
        self.assertEqual(CORE_RETIRED, {"neeko": "Neeko", "codex-w": "Codex-W", "claude-w": "Claude-W", "neeko-next": "Neeko Next",
                                        "doubao": "豆包", "kiro": "Kiro", "pi": "Pi"})
        self.assertLessEqual(CORE_RETIRED.items(), RETIRED.items())
        self.assertFalse((BIN / "acme_bridge_exec.sh").exists())  # The Acme wrappers' launcher is gone.
        self.assertFalse((PACKAGE / "backends" / "neeko_next").exists())  # 2026-11-02.
        self.assertFalse((PACKAGE / "backends" / "pi").exists())  # T766: the owner, 2026-11-25: Pi 没啥用了.
        # TRAE and 豆包 went for good (the owner, 2026-11-05: 后续没有这个供应商了), and with them what only they used.
        for gone in ("backends/traex", "backends/doubao", "backends/messages", "backends/claude/traex.py",
                     "backends/claude/doubao.py", "backends/claude/gateways.py"):
            self.assertFalse((PACKAGE / gone).exists(), gone)
        self.assertFalse(list(BIN.glob("lark_doubao_*")) + list(BIN.glob("lark_trae_*")))

    def test_providers_are_not_harnesses_and_each_runs_in_one(self):
        # The owner (2026-11-03): Acme is where models come from, never a Harness of its own.
        from covey.core.providers import PROVIDERS, RETIRED_PREFIXES, providers
        all_providers = providers()
        explicit_own = {p.harness for p in PROVIDERS if not p.prefix}
        synthesized_own = (set(NAMES) - {"dsh", "acp"}) - explicit_own
        dynamic_harnesses = {p.harness for p in all_providers} - {p.harness for p in PROVIDERS}
        # Gateways (codex/claude/agy/dsh), ACP agents (acp) and synthesized built-in providers for pure Harness extensions.
        self.assertLessEqual(dynamic_harnesses, {"codex", "claude", "agy", "dsh", "acp"} | synthesized_own)
        self.assertLessEqual({p.harness for p in all_providers}, set(NAMES))
        # A removed provider's prefix is no live provider's.
        self.assertFalse([p for p in all_providers if p.prefix and p.prefix in RETIRED_PREFIXES])
        for harness in set(NAMES) - {"dsh", "acp"}:  # One own provider a Harness, its models without a prefix (ACP's are its agents').
            self.assertEqual(len([p for p in all_providers if p.harness == harness and not p.prefix]), 1, harness)


# 环境变量与选项一览 (docs/configuration.md): what the code reads from the environment and its command lines.
INVENTORY_DOC, INVENTORY_HEADING = "docs/configuration.md", "## 环境变量与选项一览"
# The system's own variables, read only to pass them on or to find a home: not listed.
SYSTEM_ENV = {"HOME", "PATH", "PYTHONPATH", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "NO_PROXY", "no_proxy"}
# Reads whose name is not in the code: (file, the name's expression).
DYNAMIC_ENV = {
    ("covey/core/listen.py", "name"),  # COVEY_NODE_LISTEN's $NAME: a variable the owner names.
    ("covey/core/app_manifest.py", "name"),  # on_unless_off(env, name): its callers' literals.
    ("covey/app/turns/runner.py", "spelling"),  # Pops both spellings of RUNNER_PYTHONPATH, read just above.
    ("covey/core/process_env.py", "name"),  # env_flag's own read; its callers are collected.
    ("covey/feishu/sdk.py", "n"), ("covey/feishu/sdk.py", "name"),  # no_proxy and NO_PROXY.
    ("covey/core/extensions.py", "name"),  # unused_env: RETIRED_ENV's, read only to name them.
    ("covey/core/ignored_env.py", "name"),  # ignored_env: IGNORED_ENV's, read only to name them.
    ("covey/service/manager.py", "spelling"),  # adopt_service_lock_root: COVEY_LOCK_ROOT's spellings it put there, taken out.
    ("covey/core/home.py", "name"),  # own_environment: the spellings of TURN_ENV (each has its row), taken out.
    ("covey/core/switches.py", "spelling"),  # shown: the spellings of KNOWN's names (each has its row), read from a manifest's environment.
    # A model gateway's variables are named by its configuration (core/gateways.py), not by the code.
    ("covey/core/gateways.py", "self.base_url_env"), ("covey/core/gateways.py", "variable"),
    ("covey/core/gateways.py", "self.key_file_env"),
    ("covey/core/gateways.py", "gateway.key_env"),  # api_key, which backends/gateway/connection.py imports.
    ("covey/core/gateways.py", "gateway.base_url_env"),  # upstream_url: the override wins over an adapter's address.
    ("covey/core/gateways.py", "name"),  # Gateway.env_value: the variable a gateway's configuration names.
    ("covey/core/plugin_gateways.py", "answer.token_env"),  # The variable a plugin gateway's adapter names for its key.
    ("covey/core/same_account.py", "gateway.base_url_env"),
    ("covey/core/same_account.py", "variable"),  # Codex's config.toml names its key's variable (env_key).
    ("covey/core/dropped_config.py", "name"),  # dropped: IGNORED_ENV's, read only to name them.
}


def module_constants(tree):
    """{name: value} of the module-level string constants in ``tree``."""
    return {target.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
            for target in node.targets if isinstance(target, ast.Name)}


def read_inventory():
    """({variable: {file}}, {option: {file}}, [unresolved reads]) of covey/ and bin/.

    Variables: os.environ.get/pop/setdefault/[...]/in, os.getenv, env_flag, cenv.get/has (core/env.py), and .get/.setdefault/[...] of a
    copy named ``env`` or ``environ``; the name a literal, a constant of the module or a unique one of another,
    ``HarnessSpec.env(SUFFIX)`` or Voice's f"{env_prefix}_SUFFIX" (each Harness's prefix). Options: every
    ``--name`` given to add_argument."""
    trees = {path: parse(read(path)) for path in sorted([*PACKAGE.rglob("*.py"), *BIN.glob("*.py")])
             if path != PACKAGE / "core" / "env.py" and path.name not in EXTENSION_ENTRIES}  # An extension's entry (a release's bin/) is its README's.  # core/env.py is the reader itself: it names no variable.
    everywhere = {}
    for tree in trees.values():
        for name, value in module_constants(tree).items():
            everywhere.setdefault(name, set()).add(value)
    unique = {name: values.pop() for name, values in everywhere.items() if len(values) == 1}
    prefixes = sorted(components(name)[0].env_prefix for name in CORE_HARNESSES)  # An extension's variables are its README's.
    variables, options, unresolved = {}, {}, []

    def environ(node, copies=False):
        if isinstance(node, ast.IfExp):
            return environ(node.body, copies) or environ(node.orelse, copies)
        if isinstance(node, ast.Attribute):
            return node.attr == "environ"
        return isinstance(node, ast.Name) and (node.id == "environ" or copies and node.id == "env")

    for path, tree in trees.items():
        rel, local = str(path.relative_to(REPO)), module_constants(tree)

        def names(arg):
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return [arg.value]
            key = arg.id if isinstance(arg, ast.Name) else arg.attr if isinstance(arg, ast.Attribute) else None
            if key in local or key in unique:
                return [local.get(key, unique.get(key))]
            if (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute) and arg.func.attr == "env"
                    and len(arg.args) == 1 and isinstance(arg.args[0], ast.Constant)):
                return [f"{prefix}_{arg.args[0].value}" for prefix in prefixes]
            if (isinstance(arg, ast.JoinedStr) and len(arg.values) == 2 and isinstance(arg.values[1], ast.Constant)
                    and isinstance(arg.values[0], ast.FormattedValue) and ast.unparse(arg.values[0].value) == "self.env_prefix"):
                return [prefix + arg.values[1].value for prefix in prefixes]
            return None

        for node in walk(tree):
            arg, strict = None, True
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "add_argument":
                    for each in node.args:
                        if isinstance(each, ast.Constant) and str(each.value).startswith("--"):
                            options.setdefault(each.value, set()).add(rel)
                    continue
                if isinstance(func, ast.Attribute) and func.attr in ("get", "pop", "setdefault") and environ(func.value, True):
                    arg, strict = node.args[0], environ(func.value)
                elif isinstance(func, ast.Attribute) and func.attr == "getenv" or getattr(func, "id", "") == "env_flag":
                    arg = node.args[0]
                elif (isinstance(func, ast.Attribute) and func.attr in ("get", "has") and isinstance(func.value, ast.Name)
                      and func.value.id == "cenv"):  # core/env.py: COVEY_<X>, else the old LARK_BRIDGE_<X>.
                    arg = node.args[0]
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and environ(node.value, True):
                arg, strict = node.slice, environ(node.value)
            elif (isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn))
                  and environ(node.comparators[0])):
                arg = node.left
            if arg is None:
                continue
            found = names(arg)
            if found is None:
                if strict and (rel, ast.unparse(arg)) not in DYNAMIC_ENV:
                    unresolved.append(f"{rel}:{node.lineno}: {ast.unparse(node)}")
                continue
            for name in found:
                variables.setdefault(name, set()).add(rel)
    return variables, options, unresolved


def inventory_rows():
    """{name in a first cell's backticks: the text of its rows} of the table under INVENTORY_HEADING."""
    lines = read(REPO / INVENTORY_DOC).splitlines()
    rows = {}
    for line in lines[lines.index(INVENTORY_HEADING) + 1:]:
        if line.startswith("#"):
            break
        if line.startswith("| ") and not line.startswith("| ---"):
            for name in re.findall(r"`([^`]+)`", line.split(" | ")[0]):
                rows[name] = rows.get(name, "") + line
    return rows


# Core modules the MCP server (bin/covey_butler_mcp.py) loads, with what they import: rule 7, only the standard library
# and core modules that are themselves only that. The project's memory and library are not loaded there yet; they are kept to
# the same rule so a lead's tool can be (core/project_memory.py, core/project_library.py).
MCP_CORE = ("covey.core.butler_mcp", "covey.core.butler", "covey.core.projects", "covey.core.project_memory",
            "covey.core.project_library")


class McpCoreTest(unittest.TestCase):
    def _walk(self, roots):
        seen, todo, found = set(), list(roots), []
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            for module, imported, line in imports(PACKAGE.parent / (name.replace(".", "/") + ".py")):
                if module in ("covey", "covey.core", "covey.state") and imported:
                    module = f"{module}.{imported}"
                if module.startswith("covey."):
                    if module.startswith(("covey.core.", "covey.state.")):  # The 状态服务's client: the standard library only.
                        todo.append(module)
                    else:
                        found.append(f"{name}:{line} {module}")
                elif module.split(".")[0] not in sys.stdlib_module_names:
                    found.append(f"{name}:{line} {module}")
        return seen, found

    def test_what_the_mcp_server_imports_is_the_standard_library_and_core(self):
        seen, found = self._walk(MCP_CORE)
        self.assertEqual(found, [])
        self.assertLessEqual(set(MCP_CORE), seen)
        self.assertIn("covey.core.projects", seen)

    def test_state_client_walks_cleanly_as_mcp_core(self):
        seen, found = self._walk(["covey.state.client"])
        self.assertEqual(found, [])
        self.assertLessEqual({"covey.state.client", "covey.state.version", "covey.state.wire"}, seen)


STATE = PACKAGE / "state"
# The modules of covey/state that are not the service: what they change takes no new SERVICE_VERSION.
STATE_NOT_SERVICE = {"__init__.py", "client.py", "cli.py"}
STATE_ENV_NAMES = frozenset({"environ", "environb", "getenv", "getenvb"})


def _state_env_reads(source: str) -> list[int]:
    """Line numbers in ``source`` that touch os environment via os.environ/getenv, aliased os, or ``from os import``."""
    tree = parse(source)
    os_names = {"os"}
    lines = []
    for node in walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    os_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            if any(alias.name == "*" or alias.name in STATE_ENV_NAMES for alias in node.names):
                lines.append(node.lineno)
    for node in walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in STATE_ENV_NAMES and isinstance(node.value, ast.Name) and node.value.id in os_names:
            lines.append(node.lineno)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
              and len(node.args) >= 2 and isinstance(node.args[0], ast.Name) and node.args[0].id in os_names
              and isinstance(node.args[1], ast.Constant) and node.args[1].value in STATE_ENV_NAMES):
            lines.append(node.lineno)
    return sorted(set(lines))


class StateServiceTest(unittest.TestCase):
    """The 状态服务 (covey/state, docs/state-service.md) runs as a process of its own from a release's covey/state alone, and
    its client in processes of any release, an extension's isolated interpreter too: the standard library and covey/state
    only, no environment read (what it needs comes as arguments: InventoryTest's rule), and SERVICE_VERSION goes up with
    the service's code, since a launcher replaces a running service only by a larger number."""

    def test_it_imports_the_standard_library_and_itself_alone(self):
        found = [f"{path.relative_to(REPO)}:{line} {module}" for path in sorted(STATE.glob("*.py"))
                 for module, _, line in imports(path, type_checking=True)
                 if not (module.startswith("covey.state") or module.split(".")[0] in sys.stdlib_module_names)]
        self.assertEqual(found, [])

    def test_it_reads_no_environment(self):
        self.assertEqual(_state_env_reads("from os import environ\n"), [1])
        self.assertEqual(_state_env_reads("import os as _os\n_os.getenv('X')\n"), [2])
        self.assertEqual(_state_env_reads("import os\ngetattr(os, 'environ')\n"), [2])
        found = [f"{path.relative_to(REPO)}:{lineno}" for path in sorted(STATE.glob("*.py"))
                 for lineno in _state_env_reads(read(path))]
        self.assertEqual(found, [])

    def test_the_service_version_goes_up_with_its_code(self):
        import hashlib
        import json
        from covey.state import version
        self.assertEqual({path.name for path in STATE.glob("*.py")}, set(version.SOURCES) | STATE_NOT_SERVICE,
                         "a new module of covey/state is the service's (version.SOURCES) or listed in STATE_NOT_SERVICE")
        digest = hashlib.sha256()
        for name in version.SOURCES:
            digest.update(name.encode() + b"\0" + (STATE / name).read_bytes())
        versions = json.loads(read(REPO / "tests" / "golden" / "state_service.json"))["versions"]
        self.assertEqual(max(int(number) for number in versions), version.SERVICE_VERSION,
                         "SERVICE_VERSION 只升不降，每个版本在 tests/golden/state_service.json 里有一行")
        self.assertEqual(versions[str(version.SERVICE_VERSION)], digest.hexdigest()[:16],
                         f"covey/state 的服务端代码（version.SOURCES）变了：SERVICE_VERSION 加一，再在 "
                         f"tests/golden/state_service.json 的 versions 里加一行 "
                         f"\"{version.SERVICE_VERSION + 1}\": \"{digest.hexdigest()[:16]}\"")


class BrowserHostVersionFreezeTest(unittest.TestCase):
    """常驻浏览器的历史哈希清单必须永久冻结：部署不换 Manager，扩容已发布的清单会让旧 Manager
    持续判定代码不一致而反复停启 browser_host。新增需感知文件只能另起新版本字段（如 code_v3）。"""

    FROZEN_SOURCES = ("service/browser_host.py", "core/browser_drive.py", "core/browser_client.py")
    FROZEN_CODE_SOURCES = (
        "service/browser_host.py",
        "core/browser_drive.py",
        "core/browser_client.py",
        "service/browser_live.py",
    )
    FROZEN_CODE_V2_SOURCES = FROZEN_CODE_SOURCES + ("hub/ws_proto.py",)

    def test_frozen_browser_hash_lists_never_expand(self):
        from covey.service import browser_host

        self.assertEqual(
            browser_host.SOURCES,
            self.FROZEN_SOURCES,
            "browser_host.SOURCES 已冻结不可修改；新增需感知文件必须另起新版本字段（如 code_v3）",
        )
        self.assertEqual(
            browser_host.CODE_SOURCES,
            self.FROZEN_CODE_SOURCES,
            "browser_host.CODE_SOURCES 已冻结不可扩容（会破坏运行中旧 Manager 的哈希匹配）；"
            "新增需感知文件必须另起新版本字段（如 code_v3）",
        )
        self.assertEqual(
            browser_host.CODE_V2_SOURCES,
            self.FROZEN_CODE_V2_SOURCES,
            "browser_host.CODE_V2_SOURCES 发布后同样不可原地扩容；再新增需感知文件请另建 code_v3 与 CODE_V3_SOURCES",
        )
        seen_fields = set()
        for field, sources in browser_host.CODE_TIERS:
            self.assertNotIn(field, seen_fields)
            seen_fields.add(field)
            for rel in sources:
                self.assertTrue((PACKAGE / rel).is_file(), f"browser_host tracked file missing: covey/{rel}")
        self.assertEqual(
            browser_host.CODE_TIERS[-3:],
            (
                ("code_v2", browser_host.CODE_V2_SOURCES),
                ("code", browser_host.CODE_SOURCES),
                ("version", browser_host.SOURCES),
            ),
        )


class InventoryTest(unittest.TestCase):
    def test_every_variable_and_option_the_code_reads_has_its_row_naming_who_reads_it(self):
        variables, options, unresolved = read_inventory()
        self.assertEqual(unresolved, [], "a read whose name the inventory cannot tell: name it or add it to DYNAMIC_ENV")
        rows = inventory_rows()
        missing = []
        for name, files in sorted({**{k: v for k, v in variables.items() if k not in SYSTEM_ENV}, **options}.items()):
            row = rows.get(name)
            if row is None:
                missing.append(f"{name}: no row")
                continue
            missing += [f"{name}: its row does not name {f}" for f in sorted(files)
                        if f.removeprefix("covey/") not in row]
        self.assertEqual(missing, [])

    def test_every_name_in_the_table_is_read(self):
        variables, options, _ = read_inventory()
        self.assertEqual(sorted(set(inventory_rows()) - set(variables) - set(options)), [])

    def test_settings_are_read_through_core_env_so_the_old_names_work_too(self):
        """T778: core/memory.py read COVEY_MEMORY from os.environ alone, and a service whose Manager starts it with the
        manifest's names (LARK_BRIDGE_MEMORY) had no memory at all. A setting is read through core/env.py get, which knows
        both spellings; these are not a manifest's (set by the node's own hook, or by Covey for the Harness process) or read both names themselves."""
        direct = re.compile(r"""(?:(?:os\.environ|environ)\)?(?:\.get\(|\[)|os\.getenv\()\s*(?:["']COVEY_|[A-Z_]*ENV\b)""")
        allowed = {("covey/core/node_agent.py", "COVEY_NODE_AUTOSTART"), ("covey/service/browser_setup.py", "COVEY_BROWSER_EXECUTABLE"),
                   ("covey/core/home_search.py", "COVEY_HOME")}  # Set by core/home.py env for the process itself.
        found = []
        for path in sorted(PACKAGE.rglob("*.py")):
            name = str(path.relative_to(REPO))
            if name == "covey/core/env.py":
                continue
            for number, line in enumerate(read(path).splitlines(), 1):
                if direct.search(line) and not any(name == where and word in line for where, word in allowed):
                    found.append(f"{name}:{number}: {line.strip()}")
        self.assertEqual(found, [], "read it with core/env.py get (cenv.get(NAME, default, environ))")

# What the docs name in backticks (AGENTS.md, README.md, docs/**/*.md; not docs/history/, which records the past).
DOC_FILES = [
    "AGENTS.md",
    "README.md",
    *sorted(
        str(p.relative_to(REPO))
        for p in (REPO / "docs").rglob("*.md")
        if "history" not in p.relative_to(REPO).parts
    ),
]
# A backticked path whose first part is one of these is the repo's; others (`proxy/web/profile`, `jobs/`,
# `harnesses.json`) are under a deployer's data root.
DOC_ROOTS = {"covey", "bin", "docs", "scripts", "tests", "integrations", "skills"}
# The module table (docs/code-map.md) and AGENTS.md's code map name paths under covey/ and covey/backends/ without
# the prefix; these
# also start data-root paths (`cards/.locks`) and model IDs (`claude/claude-opus-5`), so only a file name with a
# code suffix or a directory with its trailing / counts.
DOC_SHORT_ROOTS = {"app", "core", "cards", "feishu", "hub", "service", "backends", "claude", "codex", "dsh", "gateway"}
CODE_SUFFIXES = (".py", ".sh", ".json", ".js", ".html", ".css", ".md")
# Paths the docs name on purpose that are not in this repo.
DOC_UNTRACKED_PATHS = {
    "lark_bridge_boot_hook.py",  # Written into the user's site-packages by the service install.
}
# Removed after 0.2.0 (docs/compat.md 弃用预告): the docs name them so a deployment still naming one finds what to do.
DOC_REMOVED_PATHS = {"harness_bridge.py", "scripts/setup_harness_bridge.sh", "bin/lark_harness_bridge.py",
                     *(f"{name}.py" for name in (
                         "bridge_app_setup", "bridge_doctor", "bridge_main_mcp", "bridge_memguard", "bridge_pairing",
                         "bridge_service", "bridge_service_install", "covey_main_mcp", "lark_app_console",
                         "lark_bridge_maintenance", "lark_bridge_paths", "lark_bridge_workspaces", "lark_feishu_web",
                         "lark_harness_bridge", "lark_install_browser", "lark_task_runner", "lark_workspace_reader"))}
# Backticked names from outside this repo (Feishu, CardKit, Claude Code, the environment) or defined in the docs.
DOC_EXTERNAL_NAMES = {"SERVICE_ROOT", "partial_update_setting", "stream_idle_timeout_ms", "DEEPSEEK_API_KEY",
                      "offline_access", "OnP2CardActionTrigger", "card_content", "LARK_SEND_AS_USER_CHAT_NAME"}
FENCE = re.compile(r"^\s*(```|~~~)")
CODE_SPAN = re.compile(r"(`+)(.+?)\1")
LINK = re.compile(r"\]\(([^)\s]+)\)")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*(?:\(\))?")


def doc_lines(name):
    """(line number, text) of a doc's lines outside fenced code blocks."""
    fenced = False
    for number, line in enumerate(read(REPO / name).splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            yield number, line


def doc_path(token):
    """The repo path a backticked word names, or None: a word with a / under DOC_ROOTS or DOC_SHORT_ROOTS, or
    a bare *.py or *.sh; without its trailing /, #anchor or :line, and never a template (<…>, *, $…) or an
    absolute path."""
    token = re.sub(r":\d+(-\d+)?$", "", token.strip("\"'()[],;:。，、").split("#")[0])
    if not token or re.search(r"[<>*$~{}…|=]|://", token) or token.startswith(("/", ".", "-")):
        return None
    first = token.split("/")[0]
    if "/." in token:  # A hidden directory (`cards/.locks/`) is a data root's.
        return None
    if "/" not in token:
        return token if token.endswith((".py", ".sh")) else None
    if first in DOC_ROOTS or first in DOC_SHORT_ROOTS and (token.endswith("/") or token.endswith(CODE_SUFFIXES)):
        return token.rstrip("/")
    return None


DOC_EXPORT_PACKED = {"tests/golden/cards.json"}


def doc_path_exists(doc, path, basenames):
    if path in DOC_UNTRACKED_PATHS:
        return True
    if path in DOC_REMOVED_PATHS:
        return not (REPO / path).exists() and not (BIN / path).exists()  # Named as removed: it must be gone.
    if any((base / path).exists() for base in (REPO, PACKAGE, PACKAGE / "backends", (REPO / doc).parent)):
        return True
    if path in DOC_EXPORT_PACKED and (REPO / (path + ".xz")).exists():
        return True  # The public export packs the 1 MB golden file.
    if path == "docs/history" or path.startswith("docs/history/"):
        return (REPO / "LICENSE").exists()  # The public export (it has LICENSE) leaves out the dated design records.
    return "/" not in path and path in basenames  # A code-map file named under its package's line.


def heading_anchor(heading):
    """GitHub's anchor of a Markdown heading: lower case, punctuation dropped, spaces as hyphens."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def doc_anchors(path):
    anchors, seen = set(), {}
    for _, line in doc_lines(str(path.relative_to(REPO))):
        if heading := re.match(r"#{1,6}\s+(.*)", line):
            anchor = heading_anchor(heading.group(1))
            anchors.add(f"{anchor}-{seen[anchor]}" if anchor in seen else anchor)
            seen[anchor] = seen.get(anchor, 0) + 1
    return anchors


class DocReferenceTest(unittest.TestCase):
    """A file the docs name in backticks or link to exists, and a linked heading too, so a moved or deleted
    module fails here instead of leaving AGENTS.md's code map or docs/code-map.md stale. A backticked name the code does not have
    is only printed: about half of such hits are words from outside (DOC_EXTERNAL_NAMES)."""

    def test_every_path_the_docs_name_exists(self):
        tracked = [p for sub in ("covey", "bin", "scripts", "tests") for p in (REPO / sub).rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts]
        basenames = {p.name for p in tracked}
        missing, checked = [], 0
        for doc in DOC_FILES:
            for number, line in doc_lines(doc):
                for span in CODE_SPAN.finditer(line):
                    for word in span.group(2).split():
                        path = doc_path(word)
                        checked += bool(path)
                        if path and not doc_path_exists(doc, path, basenames):
                            missing.append(f"{doc}:{number} {path}")
                for target in LINK.findall(line):
                    if "://" in target or target.startswith("mailto:"):
                        continue
                    checked += 1
                    file, _, anchor = target.partition("#")
                    linked = ((REPO / doc).parent / file) if file else REPO / doc
                    if not linked.exists():
                        missing.append(f"{doc}:{number} {target}")
                    elif anchor and linked.suffix == ".md" and anchor not in doc_anchors(linked.resolve()):
                        missing.append(f"{doc}:{number} {target} (no such heading)")
        self.assertEqual(missing, [], "\n".join(missing))
        self.assertGreater(checked, 500)  # The docs' paths were found at all (2026-11-05: 872).

    def test_names_the_docs_give_are_reported_when_the_code_lacks_them(self):
        tracked = [p for sub in ("covey", "bin", "scripts", "tests") for p in (REPO / sub).rglob("*")
                   if p.is_file() and p.suffix in (".py", ".sh", ".json", ".js", ".html", ".css", "")
                   and "__pycache__" not in p.parts]
        words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", "\n".join(p.read_text(errors="replace") for p in tracked)))

        def checked(part):  # snake_case of five or more characters, or CamelCase: an identifier, not prose.
            return ("_" in part and len(part) >= 5) or re.match(r"[A-Z][a-z]+[A-Z]", part)

        unknown = []
        for doc in DOC_FILES:
            for number, line in doc_lines(doc):
                for span in CODE_SPAN.finditer(line):
                    name = span.group(2).strip()
                    if not IDENTIFIER.fullmatch(name):
                        continue
                    parts = name.removesuffix("()").split(".")
                    lacking = [p for p in parts if checked(p) and p not in DOC_EXTERNAL_NAMES and p not in words
                               and not (p.endswith("_") and any(w.startswith(p) for w in words))]
                    if lacking:
                        unknown.append(f"{doc}:{number} {name}")
        if unknown:
            print("\nnames in the docs the code does not have (not a failure):\n  " + "\n  ".join(unknown))


class CodeMapTest(unittest.TestCase):
    """docs/code-map.md's module table is what scripts/code_map.py generates from the modules' docstrings, so every
    covey module has its row and a moved or deleted one leaves none behind; AGENTS.md points to it and holds no copy."""

    def test_the_module_table_matches_the_docstrings(self):
        spec = importlib.util.spec_from_file_location("code_map", REPO / "scripts/code_map.py")
        code_map = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(code_map)
        text = read(REPO / "docs/code-map.md")
        self.assertIn(code_map.BEGIN, text)
        self.assertEqual(code_map.current(text), code_map.generate(),
                         "docs/code-map.md is stale: python3 -B scripts/code_map.py --write")
        agents = read(REPO / "AGENTS.md")
        self.assertNotIn(code_map.BEGIN, agents)
        self.assertIn("(docs/code-map.md)", agents)
        listed = set(re.findall(r"^\| `([^`]+\.py)` \|", code_map.generate(), re.M))
        modules = {str(p.relative_to(PACKAGE)) for p in PACKAGE.rglob("*.py")
                   if p.name != "__init__.py" and "__pycache__" not in p.parts}
        self.assertEqual(sorted(modules - listed), [])



def load_concepts():
    spec = importlib.util.spec_from_file_location("concepts", REPO / "scripts/concepts.py")
    concepts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(concepts)
    return concepts


# Legacy feature-switch environment variables retained only during the step-2 test migration:
# this set may only shrink, never grow.
LEGACY_TEST_ONLY_ENV = frozenset({
    "COVEY_BUTLER",
    "COVEY_BUTLER_RULES",
    "COVEY_BUTLER_TRACKS",
    "COVEY_COLLAB",
    "COVEY_DEVICES",
    "COVEY_DISPATCH_CARD",
    "COVEY_GROUP_CONTEXT",
    "COVEY_KNOWLEDGE",
    "COVEY_MEMORY",
    "COVEY_PINNED_OVERVIEW",
    "COVEY_PROJECTS",
    "COVEY_PROJECT_ASK",
    "COVEY_PROJECT_AUTOWAKE",
    "COVEY_PROJECT_MEMORY",
    "COVEY_PROJECT_TIDY",
    "COVEY_PROJECT_UPGRADE",
    "COVEY_REVISIT",
    "COVEY_SCHEDULES",
    "COVEY_TOPIC_FIRST",
    "COVEY_WORKSPACE_GISTS",
})


class ConceptFreezeTest(unittest.TestCase):
    """AGENTS.md 概念清单: every setting, card button kind, Bridge tool, Harness, provider and glossary word of the core is
    on tests/golden/concepts.json (scripts/concepts.py), and every non-system environment variable is classified in
    ``env_categories`` so feature switches cannot creep back in."""

    def test_the_core_has_the_concepts_the_list_keeps_and_no_other(self):
        concepts = load_concepts()
        listed = concepts.load()
        text = concepts.report(listed, concepts.compare(listed, concepts.current()), concepts.frozen(listed))
        self.assertEqual(text, "", "\n" + text)

    def test_legacy_test_only_env_list_never_grows(self):
        concepts = load_concepts()
        legacy = set(concepts.load().get("env_categories", {}).get("legacy_test_only", ()))
        self.assertLessEqual(legacy, LEGACY_TEST_ONLY_ENV, f"do not add new legacy_test_only envs: {sorted(legacy - LEGACY_TEST_ONLY_ENV)}")

    def test_every_approved_concept_says_who_allowed_it_and_why(self):
        concepts = load_concepts()
        for entry in concepts.load()["approved"]:
            self.assertIn(entry.get("kind"), concepts.KINDS, entry)
            for field in ("name", "by", "why"):
                self.assertTrue(str(entry.get(field) or "").strip(), (field, entry))

    def test_in_the_freeze_write_refuses_a_new_concept_and_after_it_takes_it(self):
        concepts = load_concepts()
        listed = {"freeze": {"since": "2026-11-25", "until": "2026-12-09"},
                  "concepts": {kind: ["--old"] if kind == "settings" else ["old"] for kind in concepts.KINDS},
                  "env_categories": {cat: [] for cat in concepts.ENV_CATEGORIES},
                  "approved": [{"kind": "tools", "name": "allowed", "by": "T1", "why": "w"}]}
        now = ({kind: ["--old"] if kind == "settings" else ["old"] for kind in concepts.KINDS}
               | {"tools": ["allowed", "new", "old"], "terms": []})
        self.assertTrue(concepts.frozen(listed, concepts.datetime.date(2026, 12, 9)))
        self.assertFalse(concepts.frozen(listed, concepts.datetime.date(2026, 12, 10)))
        diff = concepts.compare(listed, now)
        self.assertEqual(diff["added"], {"tools": ["new"]})
        self.assertEqual(diff["removed"], {"terms": ["old"]})
        self.assertIn("先问用户", concepts.report(listed, diff, True))
        out, refused = concepts.written(listed, now, True)
        self.assertEqual(refused, ["tools:new"])
        self.assertEqual((out["concepts"]["tools"], out["concepts"]["terms"]), (["old"], []))
        self.assertEqual([entry["name"] for entry in out["approved"]], ["allowed"])
        out, refused = concepts.written(listed, now, False)
        self.assertEqual((refused, out["concepts"]["tools"], out["approved"]), ([], ["allowed", "new", "old"], []))

    def test_unclassified_env_var_is_refused_even_outside_freeze(self):
        concepts = load_concepts()
        listed = {
            "concepts": {kind: ["COVEY_KEEP", "COVEY_OLD", "--flag"] if kind == "settings" else [] for kind in concepts.KINDS},
            "env_categories": {cat: (["COVEY_KEEP", "COVEY_OLD"] if cat == "deploy" else []) for cat in concepts.ENV_CATEGORIES},
            "approved": [],
        }
        now = {kind: ["COVEY_KEEP", "COVEY_NEW_SWITCH", "--flag", "--new-flag"] if kind == "settings" else [] for kind in concepts.KINDS}
        diff = concepts.compare(listed, now)
        self.assertEqual(diff["env_categories"]["unclassified"], ["COVEY_NEW_SWITCH"])
        self.assertEqual(diff["env_categories"]["stale"], ["COVEY_OLD"])
        msg = concepts.report(listed, diff, False)
        self.assertIn("COVEY_NEW_SWITCH", msg)
        self.assertIn("不要为功能新增环境变量开关", msg)
        out, refused = concepts.written(listed, now, False)
        self.assertEqual(refused, ["env:COVEY_NEW_SWITCH"])
        self.assertNotIn("COVEY_NEW_SWITCH", out["concepts"]["settings"])
        self.assertIn("--new-flag", out["concepts"]["settings"])
        self.assertEqual(out["env_categories"]["deploy"], ["COVEY_KEEP"])

class StandardLibraryTest(unittest.TestCase):
    """The core needs nothing but Python (pyproject.toml lists no dependencies), and CI installs only the tests' own
    (pyflakes, and hypothesis for tests/test_formal_*.py): what a module of the core, its scripts or its tests imports
    as it loads is the standard library or this tree's own.
    A test module that imported Pillow at its top failed to import on CI, and its one stand-in case made every
    full run refuse a "stale map" (4754 cases there, 4769 here)."""

    OWN = {"covey", "support", "__future__"}

    def test_a_package_from_elsewhere_is_imported_where_its_absence_is_handled(self):
        found = []
        scripts = {path.stem for path in (REPO / "scripts").glob("*.py")}  # A script may build on another one beside it.
        for path in sorted(p for root in (PACKAGE, BIN, REPO / "scripts", REPO / "tests") for p in root.rglob("*.py")):
            gated = path.parent == REPO / "tests" and re.search(r"^require_extension\(", read(path), re.M)
            for module, line in load_time_imports(path):
                top = module.split(".")[0]
                sibling = path.parent == REPO / "scripts" and top in scripts
                if top in self.OWN or top in sys.stdlib_module_names or top.startswith("test_") or gated or sibling:
                    continue  # A module that skips whole without the extension imports it after require_extension().
                found.append(f"{path.relative_to(REPO)}:{line} {module}")
        self.assertEqual(found, [], "import it in a try that catches ImportError (and skip the tests that need it: "
                                    "unittest.skipUnless), or inside the function that uses it")

    def test_an_import_that_handles_its_absence_is_not_named(self):
        source = textwrap.dedent("""\
            import json
            import PIL
            from lark_oapi import Client
            try:
                from PIL import Image
            except ImportError:
                Image = None
            if TYPE_CHECKING:
                import yaml
            def draw():
                import playwright
            """)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample.py"
            path.write_text(source)
            self.assertEqual(load_time_imports(path), [("json", 1), ("PIL", 2), ("lark_oapi", 3)])


class TestCaseMethodsTest(unittest.TestCase):
    def test_no_test_class_has_a_method_named_as_one_of_unittests_own_checks(self):
        """assertIn, assertLessEqual and the comparison of tuples, lists and sets end in ``self.fail``: a helper of that name in a
        test's base class took the call, and none of them could fail (tests/test_scheduler_backup_chain.py)."""
        own = {name for name in dir(unittest.TestCase) if name == "fail" or name.startswith("assert")}
        taken = []
        for path in sorted((REPO / "tests").glob("test_*.py")):
            if not re.search(r"^    (async )?def (fail|assert\w+)\(self", read(path), re.M):
                continue
            taken += [f"{path.name}: {node.name}.{item.name}" for node in walk(parse(read(path))) if isinstance(node, ast.ClassDef)
                      for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name in own]
        self.assertEqual(taken, [])


class OldestPythonTest(unittest.TestCase):
    """pyproject.toml asks for Python 3.10; the tests run on a newer one, which parses more."""

    def test_no_f_string_reuses_an_enclosing_quote(self):
        # T444 A1: f"…{name or "本" + noun}…" parses only from Python 3.12 (PEP 701); on 3.10 and 3.11 importing
        # app/butler/butler_topics.py failed and with it every butler tool.
        import io
        import tokenize
        if not hasattr(tokenize, "FSTRING_START"):
            self.skipTest("this Python's own parser rejects them")
        prefix = "rRbBuUfF"
        found = []
        for path in sorted(p for root in (PACKAGE, BIN, REPO / "scripts", REPO / "tests") for p in root.rglob("*.py")):
            enclosing = []
            for token in tokenize.generate_tokens(io.StringIO(read(path)).readline):
                if token.type == tokenize.FSTRING_END:
                    enclosing.pop()
                    continue
                if token.type not in (tokenize.STRING, tokenize.FSTRING_START):
                    continue
                body = token.string.lstrip(prefix)
                quote = body[:3] if body[:3] in ('"""', "'''") else body[:1]
                if any(quote[0] == outer[0] and (len(outer) == 1 or quote == outer) for outer in enclosing):
                    found.append(f"{path.relative_to(REPO)}:{token.start[0]}")
                if token.type == tokenize.FSTRING_START:
                    enclosing.append(quote)
        self.assertEqual(found, [])


class TidyPartsTest(unittest.TestCase):
    """ProjectTidy (app/project/project_tidy.py) is made of parts it builds in ``__init__`` (docs: app/project/project_tidy.py): none inherits from
    another, and each part imports only the parts below it, so reading one never needs the ones above."""

    ORDER = ("tidy_facts", "tidy_state", "tidy_words", "tidy_apply", "tidy_proposals", "tidy_run", "tidy_clicks",
             "tidy_web", "project_tidy")  # Bottom to top.
    BELOW = {"tidy_facts": (), "tidy_state": (), "tidy_words": ("tidy_facts",), "tidy_apply": ("tidy_facts",),
             "tidy_proposals": ("tidy_facts", "tidy_words", "tidy_apply"),
             "tidy_run": ("tidy_facts", "tidy_state", "tidy_words", "tidy_apply", "tidy_proposals"),
             "tidy_clicks": ("tidy_facts", "tidy_state", "tidy_words", "tidy_apply", "tidy_proposals", "tidy_run"),
             "tidy_web": ("tidy_facts", "tidy_state", "tidy_words", "tidy_clicks"),
             "project_tidy": ("tidy_facts", "tidy_state", "tidy_words", "tidy_apply", "tidy_proposals",
                              "tidy_run", "tidy_clicks", "tidy_web")}

    def tidy_imports(self, name):
        found = set()
        for module, imported, _ in imports(PACKAGE / "app" / "project" / f"{name}.py"):
            for candidate in (module, f"{module}.{imported}" if imported else module):
                parts = candidate.split(".")
                if parts[:3] == ["covey", "app", "project"] and len(parts) > 3 and parts[3] in self.ORDER:
                    found.add(parts[3])
        return found

    def test_the_parts_import_only_the_parts_below_them(self):
        self.assertEqual(set(self.BELOW), set(self.ORDER))
        for name, below in self.BELOW.items():
            self.assertEqual(self.tidy_imports(name) - set(below), set(), name)

    def test_no_part_inherits_from_another_and_none_is_a_mixin(self):
        import ast
        for name in self.ORDER:
            tree = parse(read(PACKAGE / "app" / "project" / f"{name}.py"))
            for node in walk(tree):
                if isinstance(node, ast.ClassDef):
                    self.assertEqual([ast.unparse(base) for base in node.bases if ast.unparse(base) != "Exception"], [],
                                     f"{name}.{node.name}")


class AssistExitTest(unittest.TestCase):
    """辅助模型 (app/assist.py): the Bridge's background model calls have one way out. No other module picks a Harness for
    them or starts one: none calls app/butler/track_judge.py's ``tools`` (gone), ``ask``, ``judge`` or its process helpers (it
    may import its ``Failed``), and nothing but app/butler/track_judge.py (and a backend wrapping its own one-question module)
    calls a backend's ``ask_once``. So 不用模型 and a named Harness hold everywhere. The standby of 分流
    (app/track_standby.py) is gone (T898): no module may bring it back under that name."""

    EXIT = {"app/assist.py", "app/butler/track_judge.py"}
    JUDGE = {"tools", "available", "ask", "ask_native", "judge", "warm", "run", "claude_once", "standby_target"}

    def sources(self):
        for path in sorted(PACKAGE.rglob("*.py")):
            rel = path.relative_to(PACKAGE).as_posix()
            if rel in self.EXIT:
                continue
            yield rel, parse(read(path), filename=str(path))

    def test_no_module_but_the_exit_calls_the_judge_or_the_standby(self):
        found = []
        for rel, tree in self.sources():
            for node in walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id == "track_judge" and node.attr in self.JUDGE:
                        found.append(f"{rel}:{node.lineno} track_judge.{node.attr}")
                    if node.value.id == "track_standby" and node.attr != "Failed":
                        found.append(f"{rel}:{node.lineno} track_standby.{node.attr}")
                if isinstance(node, ast.ImportFrom) and node.module in ("covey.app.butler.track_judge", "covey.app.track_standby"):
                    for alias in node.names:
                        if alias.name != "Failed" and (node.module.endswith("standby") or alias.name in self.JUDGE):
                            found.append(f"{rel}:{node.lineno} from {node.module} import {alias.name}")
                if isinstance(node, ast.ImportFrom) and node.module == "covey.app":
                    for alias in node.names:
                        if alias.name == "track_standby":
                            found.append(f"{rel}:{node.lineno} imports track_standby")
        self.assertEqual(found, [], "后台模型调用只能经 app/assist.py（docs/configuration.md 辅助模型）")

    def test_only_the_judge_and_a_backend_s_own_wrapper_call_ask_once(self):
        found = []
        for rel, tree in self.sources():
            if rel.startswith("backends/"):
                continue  # A backend's ask_once method hands the question to its own judge module.
            for node in walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "ask_once":
                    found.append(f"{rel}:{node.lineno}")
        self.assertEqual(found, [])

    def test_the_features_taken_out_stay_out(self):
        """T898: the standby, the real-time merge and the patrol are gone; 看看 and 整理记忆 ask no model. T914: the evening
        candidates, the nightly harvest and the Harnesses' memory import are gone."""
        from covey.app import assist
        for rel in ("app/track_standby.py", "app/tidy_realtime.py", "app/patrol.py", "app/patrol_judge.py",
                    "app/patrol_rules.py", "core/patrol.py", "app/memory_candidates.py", "app/memory_harvest.py",
                    "core/harness_memory.py"):
            self.assertFalse((PACKAGE / rel).exists(), rel)
        self.assertEqual(set(assist.FEATURES), {"track", "tidy", "backfill", "learn", "correction", "import",
                                                 "reply_polish", "im_assist", "report_quip", "group_gate", "branch_distill"})
        self.assertEqual(assist.SHOWN, ("track", "tidy", "learn"))
        for rel in ("app/turns/stuck_check.py", "app/memory/memory_tidy.py"):
            with self.subTest(rel=rel):
                self.assertNotIn("assist.ask(", read(PACKAGE / rel))

    def test_the_exit_checks_the_harness_again_before_it_starts_one(self):
        source = read(PACKAGE / "app" / "assist.py")
        self.assertIn("assist refused harness=", source)
        self.assertIn("def allowed(", source)

    def test_availability_and_external_provider_rules_have_one_source_of_truth(self):
        """The 辅助模型 asks app/availability.py ``evaluate`` instead of keeping a second copy of preflight, observation
        and readiness rules; external-provider and route checks go through core/model_route.py resolve_route."""
        assist_src = read(PACKAGE / "app" / "assist.py")
        self.assertIn("availability.evaluate(", assist_src)
        for gone in ("NOT_NOW_SECONDS", "own_login", "def unusable(", "def ready(", "ask_ready"):
            self.assertNotIn(gone, assist_src)
        avail_src = read(PACKAGE / "app" / "availability.py")
        self.assertIn("def evaluate(", avail_src)
        self.assertIn("resolve_route(", avail_src)

    def test_a_backups_reason_is_worded_in_one_place(self):
        """Why a backup cannot take a topic reaches the owner (the topic's line, the click's answer, the web page's error)
        through app/turns/worker_failover.py ``trouble_words`` alone: a reason none of them knows, or a backend's own
        refusal (``backup_refused:<code>``), is never shown as its code."""
        for relative in ("app/turns/worker_failover.py", "app/web/web_ops.py"):
            source = read(PACKAGE / relative)
            self.assertNotIn("TROUBLE.get(why", source, relative)
        self.assertIn("worker_failover.trouble_words(", read(PACKAGE / "app" / "web" / "web_ops.py"))

    def test_every_feature_is_asked_through_the_exit(self):
        from covey.app import assist
        users = {"track": "app/butler/butler_tracks.py", "tidy": "app/project/tidy_run.py", "backfill": "app/project/project_sorter.py",
                 "learn": "app/memory/memory_learn.py", "correction": "app/project/corrections.py",
                 "import": "app/panels/first_import.py",
                 "reply_polish": "app/turns/reply_polish.py", "im_assist": "app/web/web_im_assist.py",
                 "report_quip": "app/panels/report_view.py", "group_gate": "app/panels/group_gate.py",
                 "branch_distill": "app/web/web_branch.py"}
        self.assertEqual(set(users), set(assist.FEATURES))
        for feature, rel in users.items():
            with self.subTest(feature=feature):
                self.assertIn("assist", read(PACKAGE / rel))

    # Every background question goes out through ``assist.ask`` (read as the AST of the package and of the extensions a
    # release carries, ``gated_sources``, through any alias of the module or of the function). The old ``redacted`` keyword
    # (a redacting topic's words never went out, WAVE12 W2-D 包 D) is gone with 敏感词脱敏 (T947).
    ASK = {"covey.app.assist": {"ask"}}

    def test_the_callers_of_the_exit_are_seen_and_it_takes_no_redacted(self):
        from covey.app import assist
        callers = {rel for rel, source in gated_sources() if module_calls(source, self.ASK)}
        self.assertLessEqual({"covey/app/project/project_sorter.py", "covey/app/memory/memory_learn.py"}, callers)  # The scan sees them.
        self.assertNotIn("redacted", inspect.signature(assist.ask).parameters)
        self.assertNotIn("redacted", inspect.signature(assist.judge).parameters)
        from covey.core import assist as records
        self.assertNotIn("redacted", records.NOT_ASKED)
        self.assertNotIn("redacted", records.WORDS)

    def test_assist_health_structured_contract_single_source(self):
        """辅助模型健康口径单一出口：后端 app/assist.py 统一计算 attention/current_gate/last_result，
        前端 assistRecent.ts 直接消费结构化字段且不再拼写或反解“现在用不了”。"""
        assist_src = read(PACKAGE / "app" / "assist.py")
        for token in ("def attention_of(", '"last_result":', '"current_gate":', '"attention":'):
            self.assertIn(token, assist_src)
        web_recent = REPO / "web" / "client" / "src" / "cv" / "assistRecent.ts"
        if web_recent.is_file():
            web_code = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", read(web_recent))
            for token in ("r.attention", "r.current_gate", "r.last_result"):
                self.assertIn(token, web_code)
            self.assertNotIn("现在用不了", web_code)


# WAVE12 C11 gates G6 and G9 (W1-0 sets them up with every caller of today listed; W1-D and W1-B take the lists down). A
# source of the package, and of the extensions a release carries beside it (extensions/), is read as its AST: an alias of
# a module (``from covey.core import memstore as ms``) or of a function (``from covey.core.memstore import add as put``)
# is still found. A listed caller that is gone fails too, so a list only shrinks.
def gated_sources():
    roots = [PACKAGE] + ([REPO / "extensions"] if (REPO / "extensions").is_dir() else [])
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            yield path.relative_to(REPO).as_posix(), read(path)


class _Calls(ast.NodeVisitor):
    """The calls of one module to the functions of ``modules`` ({dotted module: {function, …}}) and to the names of
    ``classes`` ({dotted module: {class, …}}), each as (qualified name of the enclosing def or class, "module.function",
    the Call node), through whatever alias the module gave them."""

    def __init__(self, modules, classes=None):
        self.targets = {**{m: set(f) for m, f in modules.items()}}
        for module, names in (classes or {}).items():
            self.targets.setdefault(module, set()).update(names)
        self.module_alias = {}  # Local name → dotted module.
        self.name_alias = {}  # Local name → (dotted module, function).
        self.stack = []
        self.found = []

    def visit_Import(self, node):
        for alias in node.names:
            if alias.name in self.targets and alias.asname:
                self.module_alias[alias.asname] = alias.name

    def visit_ImportFrom(self, node):
        for alias in node.names:
            dotted = f"{node.module}.{alias.name}"
            if dotted in self.targets:
                self.module_alias[alias.asname or alias.name] = dotted
            elif node.module in self.targets and alias.name in self.targets[node.module]:
                self.name_alias[alias.asname or alias.name] = (node.module, alias.name)

    def visit_Assign(self, node):
        if isinstance(node.value, ast.Name) and node.value.id in self.module_alias:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.module_alias[target.id] = self.module_alias[node.value.id]
        self.generic_visit(node)

    def _scoped(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

    def _target(self, func):
        if isinstance(func, ast.Name) and func.id in self.name_alias:
            return self.name_alias[func.id]
        if isinstance(func, ast.Attribute):
            owner = func.value
            dotted = self.module_alias.get(owner.id) if isinstance(owner, ast.Name) else None
            if dotted is None and isinstance(owner, (ast.Attribute, ast.Name)):
                dotted = ast.unparse(owner) if ast.unparse(owner) in self.targets else None
            if dotted and func.attr in self.targets[dotted]:
                return dotted, func.attr
        return None

    def visit_Call(self, node):
        target = self._target(node.func)
        if target:
            self.found.append((".".join(self.stack) or "<module>", f"{target[0].rsplit('.', 1)[-1]}.{target[1]}", node))
        self.generic_visit(node)


def module_calls(source, modules, classes=None):
    visitor = _Calls(modules, classes)
    visitor.visit(parse(source))
    return visitor.found


def counted(keys):
    found = {}
    for key in keys:
        found[key] = found.get(key, 0) + 1
    return found


def against(found, listed):
    """(new callers, listed callers that are gone or fewer): both empty when the list says what the code does."""
    new = {key: count for key, count in found.items() if count > listed.get(key, 0)}
    stale = {key: count for key, count in listed.items() if found.get(key, 0) < count}
    return new, stale


class MemoryWriteTest(unittest.TestCase):
    """G6 (WAVE12 C11): core/memstore.py's writes and principles.save are called only by core/memory_gate.py and the store's
    own modules; core/memory_gate.py's Proven is made only by app/memory/memory_proof.py. The owner's words of a turn (记忆自己长,
    a checkpoint's memory, the butler's memory_save) go through core/memory_gate.py write alone (T908 M3a); the callers
    still writing on their own are listed (``WRITES``) until their packages move them behind it."""

    STORE = {"covey.core.memstore": {"add", "put", "add_decision", "supersede", "archive", "settle", "set_status"},
             "covey.core.principles": {"save"}}
    PROOF = {"covey.core.memory_gate": {"Proven"}}
    OWN = {"covey/core/memory_gate.py", "covey/core/memstore.py", "covey/core/memory_review.py", "covey/core/migrate.py"}
    MAKER = "covey/app/memory/memory_proof.py"
    WRITES = {  # "<file>::<enclosing def>::<module>.<function>": calls.
        "covey/app/butler/butler_knowledge.py::memory_revise::memstore.add": 1,
        "covey/app/butler/butler_knowledge.py::memory_revise::memstore.add_decision": 1,
        "covey/app/butler/butler_knowledge.py::memory_revise::memstore.supersede": 1,
        "covey/app/butler/butler_tools.py::principle_save::principles.save": 1,
        "covey/app/project/project_context.py::remember_answer::memstore.add_decision": 1,
        "covey/app/project/project_tools.py::revise_decision::memstore.settle": 1,
        "covey/app/project/project_tools.py::revise_decision::memstore.supersede": 1,
        "covey/app/web/web_memory.py::edit_v43::memstore.add": 1,
        "covey/app/web/web_memory.py::edit_v43::memstore.add_decision": 1,
        "covey/app/web/web_memory.py::_batch_step::memstore.put": 1,  # 记忆画布一批里新写的一条：同 edit_v43 的 add，用户在网页上自己写的
    }

    @classmethod
    def writes(cls, sources):
        keys = []
        for rel, source in sources:
            if rel not in cls.OWN:
                keys += [f"{rel}::{scope}::{name}" for scope, name, _ in module_calls(source, cls.STORE)]
        return counted(keys)

    @classmethod
    def proofs(cls, sources):
        return [f"{rel}:{node.lineno}" for rel, source in sources if rel != cls.MAKER
                for _, _, node in module_calls(source, {}, cls.PROOF)]

    def test_only_the_gate_and_the_store_write_memory_and_the_callers_of_today_are_listed(self):
        new, stale = against(self.writes(gated_sources()), self.WRITES)
        self.assertEqual(new, {}, "记忆写入走 core/memory_gate.py write / revise（WAVE12 C8），不要直接调 core/memstore.py")
        self.assertEqual(stale, {}, "这几处已经不直接写了：把它们从 WRITES 里删掉")

    def test_only_memory_proof_makes_a_proven(self):
        self.assertEqual(self.proofs(gated_sources()), [], "Proven 只由 app/memory/memory_proof.py 核对后构造")

    def test_an_alias_a_new_caller_and_a_stale_listing_are_caught(self):
        sources = [("covey/app/a.py", "from covey.core import memstore as ms\ndef f():\n    ms.add(1)\n    ms.find(1)\n"),
                   ("covey/app/b.py", "from covey.core.memstore import settle as done\ndone(1)\n"),
                   ("covey/app/c.py", "import covey.core.principles as p\nclass K:\n    def g(self):\n        p.save(1)\n"),
                   ("covey/app/d.py", "from covey.core import memstore\nstore = memstore\nstore.archive(1)\n"),
                   ("covey/core/memstore.py", "def add():\n    pass\nadd()\n"),
                   ("covey/app/e.py", "from covey.core.memory_gate import Proven as P\nP(1, 'owner')\n"),
                   ("covey/app/memory/memory_proof.py", "from covey.core import memory_gate\nmemory_gate.Proven(1, 'owner')\n")]
        found = self.writes(sources)
        self.assertEqual(found, {"covey/app/a.py::f::memstore.add": 1, "covey/app/b.py::<module>::memstore.settle": 1,
                                 "covey/app/c.py::K.g::principles.save": 1, "covey/app/d.py::<module>::memstore.archive": 1})
        new, stale = against(found, {"covey/app/a.py::f::memstore.add": 1, "covey/app/gone.py::f::memstore.add": 1})
        self.assertEqual(set(new), {"covey/app/b.py::<module>::memstore.settle", "covey/app/c.py::K.g::principles.save",
                                    "covey/app/d.py::<module>::memstore.archive"})
        self.assertEqual(stale, {"covey/app/gone.py::f::memstore.add": 1})
        self.assertEqual(self.proofs(sources), ["covey/app/e.py:2"])


class AnswerSourceTest(unittest.TestCase):
    """G9 (WAVE12 C11): every call of ``submit_answer`` or ``submit_question_feedback`` says who answered (keyword ``by``:
    an app/answers.py AnswerBy, or as before an open_id), and a core/memory_gate.py write of a decision carries its
    ``proof``. Today's calls without ``by`` are listed (``UNSAID``) until W1-B gives each its AnswerBy."""

    METHODS = {"submit_answer", "submit_question_feedback"}
    GATE = {"covey.core.memory_gate": {"write"}}
    UNSAID = {}  # "<file>::<enclosing def>::<method>": calls without ``by`` (W1-B gave each its AnswerBy: none left).

    @classmethod
    def unsaid(cls, sources):
        keys = []
        for rel, source in sources:
            stack = []

            def visit(node):
                scoped = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                if scoped:
                    stack.append(node.name)
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in cls.METHODS
                        and not any(keyword.arg == "by" for keyword in node.keywords)):
                    keys.append(f"{rel}::{'.'.join(stack) or '<module>'}::{node.func.attr}")
                for child in ast.iter_child_nodes(node):
                    visit(child)
                if scoped:
                    stack.pop()

            visit(parse(source))
        return counted(keys)

    @classmethod
    def unproven(cls, sources):
        return [f"{rel}:{node.lineno}" for rel, source in sources for _, _, node in module_calls(source, cls.GATE)
                if any(k.arg == "decision" for k in node.keywords) and not any(k.arg == "proof" for k in node.keywords)]

    def test_every_answer_says_who_gave_it_and_the_calls_of_today_are_listed(self):
        new, stale = against(self.unsaid(gated_sources()), self.UNSAID)
        self.assertEqual(new, {}, "submit_answer / submit_question_feedback 要带 by=（app/answers.py AnswerBy，WAVE12 C2）")
        self.assertEqual(stale, {}, "这几处已经带上 by 了：把它们从 UNSAID 里删掉")

    def test_a_decision_written_through_the_gate_carries_its_proof(self):
        self.assertEqual(self.unproven(gated_sources()), [], "带 decision= 的 memory_gate.write 要带 proof=")

    def test_a_call_without_by_a_written_decision_without_proof_and_a_stale_listing_are_caught(self):
        sources = [("covey/app/a.py", "class Q:\n    def f(self):\n        self.q.submit_answer(1, by=None)\n"
                                      "        self.q.submit_answer(1, **extra)\n        self.q.submit_question_feedback(1)\n"),
                   ("covey/app/b.py", "from covey.core import memory_gate as gate\ngate.write(1, decision={}, by='lead')\n"
                                      "gate.write(1, decision={}, proof=None)\ngate.write(1, by='lead')\n")]
        found = self.unsaid(sources)
        self.assertEqual(found, {"covey/app/a.py::Q.f::submit_answer": 1, "covey/app/a.py::Q.f::submit_question_feedback": 1})
        new, stale = against(found, {"covey/app/a.py::Q.f::submit_answer": 1, "covey/app/gone.py::f::submit_answer": 1})
        self.assertEqual(set(new), {"covey/app/a.py::Q.f::submit_question_feedback"})
        self.assertEqual(stale, {"covey/app/gone.py::f::submit_answer": 1})
        self.assertEqual(self.unproven(sources), ["covey/app/b.py:2"])


class CrossProjectSourceTest(unittest.TestCase):
    """The Feishu and web faces of a direct ask read the same structured source and continuation chain."""

    def test_the_shared_entry_and_chain_cannot_be_bypassed(self):
        handoff = (REPO / "covey/app/butler/butler_handoff.py").read_text()
        self.assertIn('record["cross_project_ask"]', handoff)
        self.assertIn('"owner_present"', handoff)
        for rel in ("covey/app/butler/butler_asks.py", "covey/app/turns/answer_cards.py",
                    "covey/app/web/web_turns.py", "covey/app/project/project_loop.py"):
            tree = parse((REPO / rel).read_text())
            reads = [node for node in walk(tree) if isinstance(node, ast.Subscript)
                     and isinstance(node.value, ast.Attribute) and node.value.attr == "get"
                     and isinstance(node.value.value, ast.Name) and node.value.value.id == "handoff"
                     and isinstance(node.slice, ast.Constant) and node.slice.value == "cross_project_ask"]
            self.assertEqual(reads, [], f"{rel} 必须经 cross_turn.anchor 读直连对象，不能另拷贝 handoff 解析")
        page = (REPO / "covey/app/web/web_turns.py").read_text()
        self.assertIn("butler_asks._lead_turn_chain", page)
        self.assertNotIn("source_project_name\"]", page.split("def cross_of", 1)[1].split("def put_source", 1)[0])


class PlainAskGateTest(unittest.TestCase):
    """Plain-text dangling-question detection has one definition in core/question_gate.py and one turn-level caller."""

    @staticmethod
    def _fold_str(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.FormattedValue):
            return PlainAskGateTest._fold_str(node.value) if node.conversion == -1 and node.format_spec is None else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = PlainAskGateTest._fold_str(node.left), PlainAskGateTest._fold_str(node.right)
            if left is not None and right is not None:
                return left + right
        if isinstance(node, ast.JoinedStr):
            parts = [PlainAskGateTest._fold_str(val) for val in node.values]
            if all(part is not None for part in parts):
                return "".join(parts)
        return None

    @classmethod
    def _scan_detector(cls, files):
        definers, callers, extra_refs, raw_reason = [], [], [], []
        for rel, source in files:
            tree = parse(source)
            call_funcs = set()
            alias_names = set()
            for node in walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "check_plain_reply":
                    definers.append(rel)
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == "check_plain_reply":
                            alias_names.add(alias.asname or alias.name)
                            if alias.asname or rel != "covey/app/turns/question_bounce.py":
                                extra_refs.append(f"{rel}:import")
                if isinstance(node, ast.Call):
                    func = node.func
                    name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
                    if name == "check_plain_reply" or (isinstance(func, ast.Name) and func.id in alias_names):
                        callers.append(rel)
                        call_funcs.add(id(func))
                if rel != "covey/core/question_gate.py" and cls._fold_str(node) in ("plain_ask", "check_plain_reply"):
                    raw_reason.append(rel)
            for node in walk(tree):
                if id(node) in call_funcs:
                    continue
                if isinstance(node, ast.Attribute) and node.attr == "check_plain_reply":
                    extra_refs.append(f"{rel}:attr")
                elif isinstance(node, ast.Name) and node.id == "check_plain_reply":
                    extra_refs.append(f"{rel}:name")
        return definers, callers, extra_refs, raw_reason

    @staticmethod
    def _scan_non_stdlib_imports(source):
        tree = parse(source)
        allowed = (sys.stdlib_module_names | {"__future__"}) - {"importlib"}
        bad = []
        for node in walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top not in allowed:
                        bad.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    bad.append("." * node.level + (node.module or ""))
                elif node.module:
                    top = node.module.split(".", 1)[0]
                    if top not in allowed:
                        bad.append(node.module)
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "__import__":
                    bad.append("__import__")
                elif (isinstance(func, ast.Attribute) and func.attr == "import_module"
                      and isinstance(func.value, ast.Name) and func.value.id == "importlib"):
                    bad.append("importlib.import_module")
        return bad

    def test_single_detector_and_single_turn_caller(self):
        gate_path = REPO / "covey/core/question_gate.py"
        gate_tree = parse(gate_path.read_text())
        gate_defs = {node.name for node in gate_tree.body if isinstance(node, ast.FunctionDef)}
        self.assertIn("check_plain_reply", gate_defs)
        self.assertIn("strip_code", gate_path.read_text())

        files = [(path.relative_to(REPO).as_posix(), path.read_text()) for path in sorted((REPO / "covey").rglob("*.py"))]
        definers, callers, extra_refs, raw_reason = self._scan_detector(files)
        self.assertEqual(definers, ["covey/core/question_gate.py"])
        self.assertEqual(callers, ["covey/app/turns/question_bounce.py"])
        self.assertEqual(extra_refs, [], f"不要对 check_plain_reply 做别名引用或额外导入：{extra_refs}")
        self.assertEqual(raw_reason, [], f"不要在 core/question_gate.py 之外硬编码或拼接 plain_ask：{raw_reason}")

    def test_question_stats_script_stays_stdlib_only(self):
        source = (REPO / "scripts/question_stats.py").read_text()
        self.assertIn("def plain_ask_stats(", source)
        bad = self._scan_non_stdlib_imports(source)
        self.assertEqual(bad, [], f"scripts/question_stats.py 必须纯标准库且禁用动态导入：{bad}")

    def test_gate_catches_aliases_async_duplicates_split_literals_and_non_stdlib(self):
        gate = ("covey/core/question_gate.py", "def check_plain_reply(): pass\n")
        caller = ("covey/app/turns/question_bounce.py", "question_gate.check_plain_reply('x')\n")
        self.assertEqual(self._scan_detector([gate, caller]),
                         (["covey/core/question_gate.py"], ["covey/app/turns/question_bounce.py"], [], []))
        self.assertEqual(
            self._scan_detector([gate, caller, ("covey/fake.py", "async def check_plain_reply(): pass\n")])[0],
            ["covey/core/question_gate.py", "covey/fake.py"],
        )
        self.assertEqual(
            self._scan_detector([gate, ("covey/app/turns/question_bounce.py",
                                        "check_plain_reply('x')\ncheck_plain_reply('y')\n")])[1],
            ["covey/app/turns/question_bounce.py", "covey/app/turns/question_bounce.py"],
        )
        self.assertTrue(self._scan_detector([gate, caller, ("covey/fake.py", "f = question_gate.check_plain_reply\nf('x')\n")])[2])
        self.assertTrue(self._scan_detector([gate, caller,
                                             ("covey/fake.py", "from covey.core.question_gate import check_plain_reply as detect\ndetect('x')\n")])[1].count("covey/fake.py"))
        self.assertTrue(self._scan_detector([
            gate, ("covey/app/turns/question_bounce.py",
                   "from covey.core.question_gate import check_plain_reply as detect\ndetect('x')\n"),
        ])[2])
        self.assertEqual(self._scan_detector([gate, caller, ("covey/fake.py", "r = 'plain_' + 'ask'\n")])[3], ["covey/fake.py"])
        self.assertEqual(self._scan_detector([gate, caller, ("covey/fake.py", "r = f'plain_{\"ask\"}'\n")])[3], ["covey/fake.py"])
        for bad_src in ("import covey\n", "import requests\n", "x = __import__('covey')\n",
                        "import importlib\nimportlib.import_module('covey')\n"):
            self.assertTrue(self._scan_non_stdlib_imports(bad_src), bad_src)


class TurnSourceStampTest(unittest.TestCase):
    """WAVE12 W1-0 read the five new kinds of core/turn_source.py and stamped none; W1-B stamps ``relay``, ``lead``, ``answer``
    and ``answer_for`` (W1-A ``wake``): each place that makes a field of one (``make`` or a ``stamp`` with it) is listed
    (``STAMPED``), so a new one is seen."""

    NEW = {"relay", "lead", "wake", "answer", "answer_for"}
    NAMES = {"RELAY", "LEAD", "WAKE", "ANSWER", "ANSWER_FOR"}
    STAMPED = {  # "<file>::<enclosing def>::<kind>": calls (W1-B, W1-A).
        # W1-B: the continuations of answers (app/questions/questions.py _queue_continuation queues them so).
        "covey/app/answers.py::continuation_source::answer": 1,
        "covey/app/answers.py::continuation_source::answer_for": 2,  # A lead's answer, and 夜间自动推进's (the Bridge's).
        # W1-B: the butler's hand-on to a project's lead (project_send's work, ``_send`` since W2-B's once-a-turn), and to a
        # topic (topic_start, topic_send, topic_fork; a lead's too).
        "covey/app/butler/butler_projects.py::_send::relay": 2,
        "covey/app/butler/butler_topics.py::source_of::lead": 1,
        "covey/app/butler/butler_topics.py::source_of::relay": 2,
        # 负责人直连: a lead's hand-on to another project's lead (project_peer_send), the lead's words.
        "covey/app/project/project_peers.py::send::relay": 1,
        # W1-A: the Bridge's wake-up of a project's lead (ProjectLoop.enqueue).
        "covey/app/project/project_loop.py::ProjectLoop.enqueue::wake": 1,
    }

    @classmethod
    def stamps(cls, sources):
        keys = []
        for rel, source in sources:
            if rel == "covey/core/turn_source.py":
                continue
            for scope, name, node in module_calls(source, {"covey.core.turn_source": {"make", "stamp"}}):
                first = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "kind_"), None)
                kind = (first.value if isinstance(first, ast.Constant) else
                        first.attr if isinstance(first, ast.Attribute) else first.id if isinstance(first, ast.Name) else "")
                kind = {name.lower(): name.lower() for name in cls.NAMES}.get(str(kind).lower(), str(kind))
                if name.endswith(".stamp") or kind in cls.NEW:
                    keys.append(f"{rel}::{scope}::{kind}")
        return counted(keys)

    def test_each_stamp_of_a_new_kind_is_listed(self):
        new, stale = against(self.stamps(gated_sources()), self.STAMPED)
        self.assertEqual(new, {}, "新 kind 的盖章归 W1-B / W1-A：盖的那个包在 STAMPED 里登记")
        self.assertEqual(stale, {})

    def test_a_stamp_by_constant_by_name_or_by_stamp_is_caught(self):
        sources = [("covey/app/a.py", "from covey.core import turn_source\nturn_source.make(turn_source.RELAY, asserted_by='butler')\n"
                                      "turn_source.make('answer_for', asserted_by='lead')\nturn_source.make(turn_source.ASK, asserted_by='topic')\n"
                                      "def f():\n    turn_source.stamp('owner')\n")]
        self.assertEqual(self.stamps(sources), {"covey/app/a.py::<module>::relay": 1, "covey/app/a.py::<module>::answer_for": 1,
                                                "covey/app/a.py::f::owner": 1})


# G7 (WAVE12 C11, W1-A): the rules a turn reads agree with what the Bridge gives it. The short codes they show as examples are
# codes (core/memstore.py CODE_RE); a Bridge tool a role's rules or tool descriptions name is on that role's list; a value they
# tell the model to write for an enumerated argument is one of that argument's values; a list of the five kinds the owner is
# always asked is core/ask_kinds.py's (SHORT, LONG), written nowhere else.
PROMPT_ON = {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": "1",
             "COVEY_BUTLER_RULES": "1", "COVEY_HISTORY_CMD": "/absolute/history", "COVEY_PROJECT_TIDY": "1"}
PROMPT_OFF = {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "0", "COVEY_COLLAB": "0", "COVEY_PROJECT_AUTOWAKE": "0",
              "COVEY_BUTLER_RULES": "0", "COVEY_HISTORY_CMD": "", "COVEY_PROJECT_TIDY": "0"}
EXAMPLE_CODE = re.compile(r"(?<![0-9A-Za-z_])[RDN][0-9][0-9A-Z]{2,6}(?![0-9A-Za-z_])")  # A code as a prompt shows one (R7K2M).
TOLD = r"\s*(?:写|填|为|是|=|：|:)\s*([a-z][a-z_]*)"  # "kind 写 ask", "scope：global".


def string_constants(source):
    """(line, text) of each string constant of ``source`` but its docstrings (an f-string's literal parts count)."""
    tree = parse(source)
    docs = {id(node.body[0].value) for node in walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
            and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    return [(node.lineno, node.value) for node in walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs]


def schema_texts(node):
    """Every description in a tool (its own and its arguments', at any depth)."""
    if isinstance(node, dict):
        return [text for key, value in node.items()
                for text in ([value] if key == "description" and isinstance(value, str) else schema_texts(value))]
    return [text for value in node for text in schema_texts(value)] if isinstance(node, (list, tuple)) else []


def schema_enums(node, found=None):
    """{argument name: its values} of every enumerated argument in ``node`` (a tool, a schema, a list of them), at any depth;
    an array argument's items count as the argument."""
    found = {} if found is None else found
    if isinstance(node, dict):
        for name, spec in (node.get("properties") or {}).items():
            for side in (spec, spec.get("items") if isinstance(spec, dict) else None):
                if isinstance(side, dict) and isinstance(side.get("enum"), list):
                    found.setdefault(name, set()).update(side["enum"])
        for value in node.values():
            schema_enums(value, found)
    elif isinstance(node, (list, tuple)):
        for value in node:
            schema_enums(value, found)
    return found


def tool_names_in(text, names):
    return {name for name in names if re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text)}


def told_values(text, enums):
    """(argument, value) for each "<argument> 写 <value>" in ``text`` of an argument in ``enums`` (true/false are not values)."""
    if not enums:
        return []
    pattern = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(map(re.escape, sorted(enums, key=len, reverse=True))) + r")" + TOLD)
    return [(m.group(1), m.group(2)) for m in pattern.finditer(text) if m.group(2) not in ("true", "false", "null")]


def five_kinds_lists(sources):
    """{"<file>": count} of the string constants outside core/ask_kinds.py that write a list of the five kinds by hand: two of
    their short names joined by 、, or the long form of one (core/ask_kinds.py LONG's parts)."""
    from covey.core import ask_kinds

    shorts = "|".join(map(re.escape, (kind.short for kind in ask_kinds.KINDS)))
    hand = [re.compile(rf"(?:{shorts})、(?:{shorts})"),
            *(re.compile(re.escape(kind.long)) for kind in ask_kinds.KINDS if kind.long != kind.short)]
    keys = [rel for rel, source in sources if rel != "covey/core/ask_kinds.py"
            for _, text in string_constants(source) for pattern in hand if pattern.search(text)]
    return counted(keys)


class PromptSchemaTest(unittest.TestCase):
    """G7 (WAVE12 C11): what the butler's and a lead's rules and tool descriptions say agrees with their tools' schemas, the
    example codes are codes, and the five kinds are written in one place. Today's hand-written lists of the five are listed
    (``FIVE_LISTED``, none left) and the list only shrinks."""

    FIVE_LISTED = {}  # "<file>": string constants writing the five kinds by hand (W1-A 主会话清零; none found at W1-A).

    @staticmethod
    def roles(environ):
        """(role, its tools, its rules and tool descriptions) for the butler and a lead under ``environ``. With everything on, a
        lead's also every string of app/project/project_lead.py (the lines of its state pack, which name tools too); with it off, only
        the rules as they are put together (the parts for 协作 and the question triage are left out then)."""
        from unittest import mock

        from covey.app import prompts
        from covey.app.project import project_lead, project_loop
        from covey.core import butler_tool_specs

        with mock.patch.dict(os.environ, environ):
            lead = butler_tool_specs.lead_tools(environ)
            constants = [value for value in vars(project_lead).values() if isinstance(value, str)]
            constants += [text for value in vars(project_lead).values() if isinstance(value, (tuple, list))
                          for text in value if isinstance(text, str)]
            constants = constants if environ is PROMPT_ON else []
            lead_text = "\n".join([project_lead.lead_rules(), project_loop.WAKE_TEXT, *constants, *schema_texts(lead)])
            butler = butler_tool_specs.listed(environ)
            butler_text = "\n".join([prompts.butler_rules(), *schema_texts(butler)])
        return (("负责人", lead, lead_text), ("管家", butler, butler_text))

    @staticmethod
    def known_tools():
        from covey.core import butler_tool_specs as specs

        return set(specs.ALL_NAMES) | set(specs.BUTLER_PROJECT_NAMES) | set(specs.PROJECT_NAMES) | set(specs.RENAMED_TOOLS)

    def test_every_example_code_is_a_code(self):
        from covey.core import memstore

        found = {(rel, line, code) for rel, source in gated_sources() for line, text in string_constants(source)
                 for code in EXAMPLE_CODE.findall(text)}
        self.assertTrue(any(code == "R7K2M" for _, _, code in found))
        self.assertEqual({f"{rel}:{line} {code}" for rel, line, code in found if not memstore.CODE_RE.match(code)}, set(),
                         "示例短码要过 core/memstore.py 的 CODE_RE（用 R7K2M 这类）")

    def test_a_tool_the_rules_name_is_on_the_roles_list(self):
        known = self.known_tools()
        for environ in (PROMPT_ON, PROMPT_OFF):
            for role, tools, text in self.roles(environ):
                with self.subTest(role=role, on=environ is PROMPT_ON):
                    listed = {tool["name"] for tool in tools}
                    self.assertEqual(tool_names_in(text, known) - listed, set(),
                                     f"{role}的规则或工具说明点名了它没有的工具（改规则，或把工具加进{role}的清单）")

    def test_a_value_the_rules_tell_is_one_of_the_arguments_values(self):
        for environ in (PROMPT_ON, PROMPT_OFF):
            for role, tools, text in self.roles(environ):
                enums = schema_enums(tools)
                with self.subTest(role=role, on=environ is PROMPT_ON):
                    self.assertEqual([f"{arg}={value}" for arg, value in told_values(text, enums) if value not in enums[arg]],
                                     [], f"{role}的规则让模型写的值不在工具 schema 的 enum 里")
                    for tool in tools:  # What follows a tool's name in the same sentence is told of that tool.
                        own = schema_enums(tool)
                        for match in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(tool['name'])}(?![A-Za-z0-9_])[^。；\n]{{0,60}}",
                                                 text):
                            wrong = [f"{tool['name']}.{arg}={value}" for arg, value in told_values(match.group(0), own)
                                     if value not in own[arg]]
                            self.assertEqual(wrong, [], match.group(0))

    def test_a_checkpoint_questions_kind_is_one_of_the_question_kinds(self):
        from covey.core import ask_kinds, butler_tool_specs, checkpoint, checkpoint_cli

        listed = re.search(r"（([a-z_、]+)）", checkpoint.KIND_RULE)
        self.assertEqual(tuple(listed.group(1).split("、")), ask_kinds.QUESTION_KINDS)
        self.assertIn(checkpoint.KIND_RULE, checkpoint_cli.help_text("ask"))  # A question's JSON is covey checkpoint's help.
        tools = (*butler_tool_specs.TOOLS, *butler_tool_specs.PROJECT_TOOLS, *butler_tool_specs.TRIAGE_TOOLS,
                 *butler_tool_specs.CHECKLIST_TOOLS, *butler_tool_specs.BUTLER_PROJECT_TOOLS)
        for tool in tools:  # A tool that asks the owner questions (a lead's question card) takes the same kinds.
            questions = tool["input_schema"].get("properties", {}).get("questions")
            kind = ((questions or {}).get("items") or {}).get("properties", {}).get("kind") if isinstance(questions, dict) else None
            if isinstance(kind, dict) and "enum" in kind:
                with self.subTest(tool=tool["name"]):
                    self.assertEqual(tuple(kind["enum"]), ask_kinds.QUESTION_KINDS)

    def test_the_five_kinds_are_written_only_in_ask_kinds(self):
        new, stale = against(five_kinds_lists(gated_sources()), self.FIVE_LISTED)
        self.assertEqual(new, {}, "五类（部署、删除…）的列表只写在 core/ask_kinds.py：引用 checkpoint.ASK_SHORT / ASK_KINDS")
        self.assertEqual(stale, {}, "这些文件已经不手写五类了：把它们从 FIVE_LISTED 里删掉")

    # What only a checkpoint contract says (core/checkpoint.py CHECKPOINT_RULES and checkpoint_note): a lead's turn has none.
    CONTRACT = ("requires_user", "本任务检查点文件", "next_step", "external_tasks", '"phase"')

    def test_lead_turn_has_no_checkpoint_contract(self):
        """WAVE12 C4 / G7: a lead's turn (held to LEAD, or in its topic) gets app/turns/runs.py LEAD_RULE in place of the checkpoint
        contract, and neither its rules, its wake-up text nor its tools' descriptions write one, under either switch setting."""
        from types import SimpleNamespace
        from unittest import mock

        from covey.app.turns.runs import LEAD_RULE, Runs
        from covey.core import checkpoint
        from covey.core.harness import LEAD, TOOL_LIMIT

        self.assertTrue(all(word in checkpoint.CHECKPOINT_RULES for word in self.CONTRACT[:1]))  # The markers are the contract's.
        runs = Runs.__new__(Runs)
        held = Runs.checkpoint_rules(runs, SimpleNamespace(options={TOOL_LIMIT: LEAD}, topic_id="t"), None)
        with mock.patch("covey.app.turns.runs.is_lead", return_value=True):
            topic = Runs.checkpoint_rules(runs, SimpleNamespace(options={}, topic_id="t"),
                                          SimpleNamespace(topic_id="t", chat_id="oc"))
        self.assertEqual((held, topic), (LEAD_RULE, LEAD_RULE))
        for environ in (PROMPT_ON, PROMPT_OFF):
            lead = self.roles(environ)[0][2]
            for text in (LEAD_RULE, lead):
                with self.subTest(on=environ is PROMPT_ON):
                    self.assertEqual([word for word in self.CONTRACT if word in text], [])

    def test_the_checks_catch_a_bad_code_an_unlisted_tool_a_wrong_value_and_a_hand_written_list(self):
        from covey.core import memstore

        self.assertFalse(memstore.CODE_RE.match(EXAMPLE_CODE.findall("比如 R1IO0 这条")[0]))
        self.assertEqual(tool_names_in("用 topic_start 开，再 project_note。project_notes 不是", {"topic_start", "project_note"}),
                         {"topic_start", "project_note"})
        self.assertEqual(told_values("project_note（kind 写 ask）；report 为 true；scope：global", {"kind": {"note"}, "scope": {"x"}}),
                         [("kind", "ask"), ("scope", "global")])
        self.assertEqual(schema_enums({"properties": {"a": {"enum": ["x"]}, "b": {"type": "array", "items": {"enum": ["y"]}}}}),
                         {"a": {"x"}, "b": {"y"}})
        source = ('"""部署、删除 in a docstring."""\nRULE = "要问：部署、删除、花钱"\nTAIL = f"{x}占机器（长时间占 GPU 或集群、起长期运行的服务、大量下载或写盘）"\n'
                  'OK = "不部署、不删东西"\n')
        self.assertEqual(five_kinds_lists([("covey/app/a.py", source), ("covey/core/ask_kinds.py", source)]), {"covey/app/a.py": 2})


# G1 (W1-F, C11): a read for a write. read_object hands back {} for a file that is there but cannot be read for a moment (a
# network disk's passing error, a torn file); a function that reads a record so and writes it back writes over all of it with
# only what it changed (settings reset to their defaults, a ledger emptied). Such a read is state.read_for_write (or
# state.update_json), which refuses: core/state.py Unreadable.
STATE_READS = {"read_object"}
STATE_WRITES = {"write_json", "write_private_text", "write_durable_json", "atomic_write_bytes"}
STATE_WRITES_FILE = REPO / "tests" / "golden" / "state_writes.json"


def _called(func):
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _record_read(call):
    """read_object(...), or read_json(path, default): a read that is {} (the default) when the file cannot be read."""
    name = _called(call.func)
    return name in STATE_READS or (name == "read_json" and (len(call.args) >= 2 or any(k.arg == "default" for k in call.keywords)))


def _names_in(node):
    return {n.id for n in walk(node) if isinstance(n, ast.Name)}


def state_writes(source, rel):
    """[(``rel:function``, line)] of the functions of ``source`` (methods as ``Class.method``; nested functions count as
    their outer one's) that read a record for a write: before a write in the same function, a record read
    (``_record_read``) of the path it writes, a call of a reader of this module (a top-level function with a record read
    and no write) on the names that path is made of, or ``{**read_object(...)}``. A writer of this module (a top-level
    function that writes the path one of its arguments gives, ``save(target, record)``) counts as a write of that path."""
    tree = parse(source)
    writers = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = [a.arg for a in node.args.args]
            for c in walk(node):
                if isinstance(c, ast.Call) and _called(c.func) in STATE_WRITES and c.args \
                        and isinstance(c.args[0], ast.Name) and c.args[0].id in params:
                    writers[node.name] = params.index(c.args[0].id)
    readers = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls = [n for n in walk(node) if isinstance(n, ast.Call)]
            if any(_record_read(c) for c in calls) and not any(_called(c.func) in STATE_WRITES for c in calls):
                readers.add(node.name)
    found = []

    def check(func, name):
        calls = [n for n in walk(func) if isinstance(n, ast.Call)]
        direct = [c for c in calls if _called(c.func) in STATE_WRITES and c.args]
        wrapped = [c for c in calls if isinstance(c.func, ast.Name) and c.func.id in writers and c.func.id != func.name
                   and len(c.args) > writers[c.func.id]]
        written = direct + wrapped
        if not written:
            return
        writes = [c.args[0] for c in direct] + [c.args[writers[c.func.id]] for c in wrapped]
        last = max(c.end_lineno for c in written)  # A read after every write (a fallback, a reply) writes nothing back.
        calls = [c for c in calls if c.lineno <= last]
        local = {}
        for n in walk(func):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                local.setdefault(n.targets[0].id, n.value)
        paths = {ast.dump(target) for target in writes}
        made_of = []
        for target in writes:
            names = _names_in(target)
            made_of.append(names.union(*(_names_in(local[n]) for n in names if n in local)))
        for c in calls:
            if _record_read(c) and c.args and ast.dump(c.args[0]) in paths:
                found.append((f"{rel}:{name}", c.lineno))
                return
            if isinstance(c.func, ast.Name) and c.func.id in readers and c.func.id != func.name and c.args:
                given = set().union(*(_names_in(a) for a in c.args))
                if given and any(given <= names for names in made_of):
                    found.append((f"{rel}:{name}", c.lineno))
                    return
        for d in walk(func):
            if isinstance(d, ast.Dict) and any(k is None and isinstance(v, ast.Call) and _called(v.func) in STATE_READS
                                               for k, v in zip(d.keys, d.values)):
                found.append((f"{rel}:{name}", d.lineno))
                return

    def visit(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                check(node, prefix + node.name)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + ".")
    visit(tree.body, "")
    return found


class CardWriteTest(unittest.TestCase):
    """G3 (WAVE12 C11, W2-D 包 C): a card write's outcome is never thrown away. A call of ``.patch_card(`` or ``.put_card(``
    whose result is a bare expression or is given to ``_`` leaves the card at its old state with nothing said: use
    feishu/messenger.py ``patch_or_tell`` (it says so under the card once), or look at what came back. Those that rightly
    do not care (a card that cuts itself and is written again at once) are listed (``LEFT``), and a listed one that is gone
    fails too. The package and the extensions a release carries are read (``gated_sources``)."""

    METHODS = {"patch_card", "put_card"}
    LEFT: dict = {}  # "<file>::<enclosing def>::<method>": calls whose outcome is rightly not looked at.

    @classmethod
    def dropped(cls, sources):
        keys = []
        for rel, source in sources:
            stack = []

            def visit(node, parent=None):
                scoped = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                if scoped:
                    stack.append(node.name)
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in cls.METHODS
                        and (isinstance(parent, ast.Expr) or (isinstance(parent, ast.Assign) and all(
                            isinstance(target, ast.Name) and target.id == "_" for target in parent.targets)))):
                    keys.append(f"{rel}::{'.'.join(stack) or '<module>'}::{node.func.attr}:{node.lineno}")
                for child in ast.iter_child_nodes(node):
                    visit(child, node)
                if scoped:
                    stack.pop()

            visit(parse(source))
        return counted(key.rsplit(":", 1)[0] for key in keys), keys

    def test_no_card_write_throws_its_outcome_away(self):
        found, lines = self.dropped(gated_sources())
        new, stale = against(found, self.LEFT)
        self.assertEqual(new, {}, "改卡的结果不能丢：用 Messenger.patch_or_tell，或看返回值（WAVE12 G3）\n" + "\n".join(lines))
        self.assertEqual(stale, {}, "这几处已经不丢结果了：把它们从 LEFT 里删掉")

    def test_a_bare_call_one_given_to_underscore_and_a_stale_listing_are_caught(self):
        sources = [("covey/app/a.py", textwrap.dedent('''
            class C:
                def paint(self, m):
                    m.patch_card(1, 2, {})
                    _ = m.put_card(1, 2, {}, sequence=1, key="k")
                    ok = m.patch_card(1, 2, {})
                    if not m.put_card(1, 2, {}, sequence=1, key="k"):
                        pass
                    m.patch_or_tell(1, 2, {}, voice=None)
                    return m.patch_card(1, 2, {})
        '''))]
        found, lines = self.dropped(sources)
        self.assertEqual(found, {"covey/app/a.py::C.paint::patch_card": 1, "covey/app/a.py::C.paint::put_card": 1})
        self.assertEqual(lines, ["covey/app/a.py::C.paint::patch_card:4", "covey/app/a.py::C.paint::put_card:5"])
        new, stale = against(found, {"covey/app/a.py::C.paint::patch_card": 1, "covey/app/gone.py::f::put_card": 1})
        self.assertEqual(set(new), {"covey/app/a.py::C.paint::put_card"})
        self.assertEqual(stale, {"covey/app/gone.py::f::put_card": 1})


class StateWriteTest(unittest.TestCase):
    """G1 (W1-F): no new read for a write through read_object; the functions found today are listed in
    tests/golden/state_writes.json, which only shrinks."""

    def allowed(self):
        import json
        return set(json.loads(read(STATE_WRITES_FILE))["allowed"])

    def found(self):
        rows = []
        for path in sorted(PACKAGE.rglob("*.py")):
            rows += state_writes(read(path), path.relative_to(PACKAGE).as_posix())
        return rows

    def test_a_record_written_back_is_read_with_read_for_write(self):
        allowed = self.allowed()
        found = self.found()
        new = [f"{name} (line {line})" for name, line in found if name not in allowed]
        self.assertEqual(new, [], "写回同一个文件前的读改用 core/state.py read_for_write（或 update_json），读不出就不写"
                                  "（tests/golden/state_writes.json 只减不增）")
        gone = sorted(allowed - {name for name, _ in found})
        self.assertEqual(gone, [], "这些函数已经不再这样读了：从 tests/golden/state_writes.json 去掉")

    def test_the_modules_this_package_fixed_stay_off_the_list(self):
        """W1-F step 3: the settings, the owner's ledger, the 专项 records and the 辅助模型's record."""
        fixed = ("core/butler_settings.py:", "core/owner_ledger.py:", "core/projects.py:", "core/assist.py:")
        self.assertEqual(sorted(name for name in self.allowed() if name.startswith(fixed)), [])

    def test_the_scan_finds_each_kind_of_read_for_a_write(self):
        bad = textwrap.dedent('''
            from covey.core.state import read_object, read_json, write_json
            def load(state_dir):
                return read_object(path(state_dir))
            def plain(state_dir):
                with lock():
                    data = read_object(path(state_dir))
                    write_json(path(state_dir), {**data, "a": 1})
            def by_name(state_dir):
                target = path(state_dir)
                data = read_json(target, {})
                write_json(target, data)
            def by_reader(state_dir):
                target = path(state_dir)
                data = load(state_dir)
                write_json(target, data)
            def spread(state_dir, other):
                write_json(other, {**read_object(somewhere()), "b": 2})
            class Panel:
                def save(self, path):
                    found = read_object(path)
                    def change():
                        write_json(path, found)
                    change()
            def store(target, record):
                write_json(target, record, indent=2)
            def by_writer(target):
                record = read_object(target)
                store(target, {**record, "c": 3})
        ''')
        self.assertEqual([name for name, _ in state_writes(bad, "x.py")],
                         ["x.py:plain", "x.py:by_name", "x.py:by_reader", "x.py:spread", "x.py:Panel.save", "x.py:by_writer"])
        good = textwrap.dedent('''
            from covey.core.state import read_for_write, read_json, read_object, update_json, write_json
            def plain(state_dir):
                with lock():
                    data = read_for_write(path(state_dir))
                    write_json(path(state_dir), {**data, "a": 1})
            def updated(state_dir):
                update_json(path(state_dir), lambda data: data.update(a=1))
            def raises(state_dir):
                write_json(path(state_dir), read_json(path(state_dir)))
            def reads_only(state_dir):
                return {**read_object(path(state_dir)), "b": 2}
            def other_file(state_dir):
                write_json(path(state_dir, "b"), read_object(path(state_dir, "a")))
            def load(state_dir):
                return read_object(path(state_dir))
            def falls_back(state_dir):
                try:
                    write_json(path(state_dir), read_for_write(path(state_dir)))
                except OSError:
                    return load(state_dir)
        ''')
        self.assertEqual(state_writes(good, "y.py"), [])

    def test_a_stale_or_new_entry_fails(self):
        allowed = self.allowed()
        found = {name for name, _ in self.found()}
        self.assertTrue(allowed, "G1 的白名单不该是空的：真清空了就把这条改掉")
        self.assertLessEqual(allowed, found)
        self.assertNotIn("x.py:plain", allowed)


# G4 (WAVE12 C11, T904): a mid-state a module writes, found in its source. MID_STATES are the states a restart can leave a record
# in; a write is one as the value (a branch of a conditional too) of key "state" or "status" in a dict, of keyword state= or status=
# of a call (not a read: MID_READS), or assigned to x["state"] / x["status"].
MID_STATES = frozenset({"sending", "creating", "running", "submitting", "uncertain"})
MID_KEYS = frozenset({"state", "status"})
MID_READS = frozenset({"query", "reply"})  # store queries by state; a tool's reply fields.
MIDSTATES = REPO / "tests" / "golden" / "midstates.json"
RESTART_SURFACES = ("飞书", "网页")


def mid_states_written(tree) -> set:
    """The MID_STATES ``tree`` (a module's AST) writes as a record's state or status."""
    def values(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.IfExp):
            yield from values(node.body)
            yield from values(node.orelse)

    def called(func):
        return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""

    found = set()
    for node in walk(tree):
        pairs = []
        if isinstance(node, ast.Dict):
            pairs = [(key.value, value) for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)]
        elif isinstance(node, ast.Call) and called(node.func) not in MID_READS:
            pairs = [(keyword.arg, keyword.value) for keyword in node.keywords]
        elif isinstance(node, ast.Assign):
            pairs = [(target.slice.value, node.value) for target in node.targets
                     if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)]
        for key, value in pairs:
            if key in MID_KEYS:
                found |= set(values(value)) & MID_STATES
    return found


def mid_state_problems(found, listed, cells) -> list:
    """What is wrong between ``found`` ({module: states its source writes}), ``listed`` (midstates.json's modules) and ``cells``
    (test_matrix.py RESTART_CELLS' modules -> their surfaces): each a line saying what to do."""
    problems = []
    for module, states in sorted(found.items()):
        entry = listed.get(module)
        if entry is None:
            problems.append(f"{module} 写中间态 {sorted(states)}：登记进 tests/golden/midstates.json，写明重启后怎么收尾")
        elif set(entry.get("states") or ()) != states:
            problems.append(f"{module} 写的中间态是 {sorted(states)}，登记的是 {sorted(entry.get('states') or ())}：改登记")
    for module, entry in sorted(listed.items()):
        if module not in found:
            problems.append(f"{module} 已不写中间态：从 tests/golden/midstates.json 去掉")
        if not str(entry.get("restart") or "").strip():
            problems.append(f"{module} 没写重启后怎么收尾（restart）")
        surfaces = cells.get(module)
        if surfaces is None:
            problems.append(f"{module} 在 tests/test_matrix.py RESTART_CELLS 没有「重启后再点一次」格")
        elif sorted(surfaces) != sorted(RESTART_SURFACES):
            problems.append(f"{module} 的「重启后再点一次」格要有 {'、'.join(RESTART_SURFACES)} 两格，现在是 {sorted(surfaces)}")
    for module in sorted(set(cells) - set(listed)):
        problems.append(f"{module} 在 RESTART_CELLS 里但没登记中间态：从 RESTART_CELLS 去掉")
    return problems


def restart_cells() -> dict:
    """tests/test_matrix.py RESTART_CELLS as {module: [its surfaces]}, read from its source (test_matrix builds a whole Bridge)."""
    tree = parse(read(REPO / "tests" / "test_matrix.py"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "RESTART_CELLS" for t in node.targets):
            return {ast.literal_eval(key): [ast.literal_eval(surface) for surface in value.keys]
                    for key, value in zip(node.value.keys, node.value.values) if isinstance(value, ast.Dict)}
    return {}


# A DB-mode state directory keeps these paths as database rows (core/state_codecs.py allowlist): only the routing layer,
# the service and the import with its check touch them as files.
ROUTED_FILE_OWNERS = ("core/state_router.py", "core/state_adapter.py", "state/", "service/state_import.py",
                      "service/state_verify.py")
def routed_file_calls(sources: dict[str, str]) -> list[str]:
    """``rel:line function call shape`` of each filesystem call of ``sources`` (path under covey/ -> text) on a path a
    DB-mode state directory keeps as a database row, the path seen through constants, path helpers and ``self``
    attributes of any of them, unless a routing answer guards the call or routed_scan.READERS names its function
    (tests/support/routed_scan.py)."""
    from covey.core import state_codecs

    def routed(shape):
        relpath = "/".join(part for part in shape.rsplit("^", 1)[-1].split("/") if part and part != ".")
        return bool(relpath) and (state_codecs.classify_state_relpath(relpath) is not None
                                  or state_codecs.classify_state_dir(relpath) is not None)

    def name_of(rel):
        return "covey." + rel[:-3].replace("/", ".").removesuffix(".__init__")

    shapes = routed_scan.Shapes({name_of(rel): routed_scan.Module(name_of(rel), rel, parse(text, rel))
                                 for rel, text in sources.items()}, routed)
    return [line for rel in sources if not rel.startswith(ROUTED_FILE_OWNERS)
            for line in routed_scan.scan(shapes, shapes.modules[name_of(rel)], routed_scan.READERS)]


class RoutedFileTest(unittest.TestCase):
    """A path a DB-mode state directory keeps as a database row is read, written, listed and checked through the routing
    layer (core/state_router.py): a bare filesystem call on it, in a function that never asks whether the directory is in
    DB mode, finds no file there. tests/support/state_db.py DiskGuard checks the same while the DB-mode tests run."""

    def test_no_bare_file_call_on_a_path_the_database_keeps(self):
        found = routed_file_calls({path.relative_to(PACKAGE).as_posix(): read(path) for path in sorted(PACKAGE.rglob("*.py"))})
        self.assertEqual(found, [], "DB 模式下这些路径是库里的行：改用 core/state_router.py 的 exists/read_text/json_paths/"
                                    "unlink/is_dir/mtime/secure_file（或放进 is_db_mode、is_routed 判断的分支）；helper 返回的"
                                    "路径同样算；确是盘上自己的文件（如 runs/<键>/ 下）就登记进 tests/support/routed_scan.py "
                                    "READERS 写明原因")

    def test_the_scan_finds_each_kind_of_bare_call(self):
        bad = textwrap.dedent('''
            import os
            from pathlib import Path
            def listed(state):
                return sorted((state / "jobs").glob("*.json"))
            def read(state_dir):
                with open(Path(state_dir) / "session_index.jsonl") as handle:
                    return handle.read()
            def named(state, key):
                folder = state / "questions"
                path = folder / f"{key}.json"
                return path.exists() and os.stat(path)
            def asked(state):
                from covey.core import state_router
                return (state / "jobs").is_dir() or state_router.exists(state / "jobs")
            def elsewhere(state):
                return (state / "topics" / "t1" / "history.jsonl").exists()
        ''')
        self.assertEqual([line.split(" ", 1)[1] for line in routed_file_calls({"core/x.py": bad})], [
            "listed glob ^/jobs", "read open ^/session_index.jsonl", "named exists ^/questions/x.json",
            "named stat ^/questions/x.json",
            "asked is_dir ^/jobs"])  # Naming state_router does not excuse a bare call that no routing answer guards.

    def test_recent_mode_of_is_a_string_answer_and_only_explicit_mode_comparisons_guard(self):
        # ``recent_mode_of`` returns "db"/"file", always truthy: a bare ``if not ...`` is a dead branch and must not
        # be accepted as a file-mode guard. Explicit == "db"/!= "file" comparisons are the real routing answers.
        bad = textwrap.dedent('''
            from pathlib import Path
            from covey.core import state_adapter
            def bare_truthiness(state):
                path = state / "jobs" / "k.json"
                if not state_adapter.recent_mode_of(state):
                    return path.read_text()
                return None
            def bare_if(state):
                path = state / "jobs" / "k.json"
                if state_adapter.mode_of(state):
                    return path.read_text()
                return None
        ''')
        self.assertEqual([line.split(" ", 1)[1] for line in routed_file_calls({"core/x.py": bad})], [
            "bare_truthiness read_text ^/jobs/k.json",
            "bare_if read_text ^/jobs/k.json"])
        good = textwrap.dedent('''
            from pathlib import Path
            from covey.core import state_adapter
            def eq_db(state):
                path = state / "jobs" / "k.json"
                if state_adapter.recent_mode_of(state) == "db":
                    return None
                return path.read_text()
            def ne_db(state):
                path = state / "jobs" / "k.json"
                if state_adapter.recent_mode_of(state) != "db":
                    return path.read_text()
                return None
            def eq_file(state):
                path = state / "jobs" / "k.json"
                if state_adapter.mode_of(state) == "file":
                    return path.read_text()
                return None
        ''')
        self.assertEqual(routed_file_calls({"core/x.py": good}), [])

    def test_a_guard_counts_only_on_its_file_side_for_its_path_and_a_wrapper_doing_a_bare_call_is_followed(self):
        caught = textwrap.dedent('''
            import os
            from pathlib import Path
            from covey.core import state_adapter, state_router
            from covey.core.state import read_json
            def there(path):
                try:
                    os.stat(path)
                except FileNotFoundError:
                    return False
                return True
            def settings(state):
                path = Path(state) / "daily-briefings" / "config.json"
                if not there(path):
                    return {}
                return read_json(path)
            def is_dir(path):
                return state_router.is_routed(path) or path.is_dir()
            def wrong_side(state):
                path = state / "jobs" / "k.json"
                if state_adapter.is_db_mode(state):
                    return path.read_text()
                return state_router.read_text(path)
            def other_path(state, path):
                jobs = state / "jobs" / "k.json"
                if state_router.is_routed(path):
                    return state_router.read_text(path)
                return jobs.read_text()
            def data_flag(state):
                path = state / "jobs" / "k.json"
                handled, raw = state_router.read_routed_json(path)
                if raw:
                    return path.read_text()
            def compound(state, fast):
                path = state / "jobs" / "k.json"
                if state_router.is_routed(path) and fast:
                    return None
                return path.read_text()
            def promoted(state):
                folder = state / "jobs"
                if is_dir(folder):
                    return list(folder.iterdir())
        ''')
        self.assertEqual([line.split(" ", 1)[1] for line in routed_file_calls({"core/x.py": caught})], [
            "settings there ^/daily-briefings/config.json", "wrong_side read_text ^/jobs/k.json",
            "other_path read_text ^/jobs/k.json", "data_flag read_text ^/jobs/k.json",
            "compound read_text ^/jobs/k.json", "promoted iterdir ^/jobs"])
        right = textwrap.dedent('''
            from covey.core import state_adapter, state_router
            def _db(state):
                return state_adapter.is_db_mode(state)
            def right(state):
                path = state / "jobs" / "k.json"
                if state_router.is_routed(path):
                    return state_router.read_text(path)
                return path.read_text()
            def right_mode(state):
                path = state / "jobs" / "k.json"
                if not _db(state):
                    return path.exists()
                return state_router.exists(path)
            def right_or(state):
                path = state / "jobs" / "k.json"
                if state_router.is_routed(path) or path.suffix != ".json":
                    return None
                return path.read_text()
            def right_none(state):
                folder = state / "jobs"
                routed = state_router.list_routed_directory(folder)
                if routed is not None:
                    return [p.name for p, _ in routed]
                return [p.read_text() for p in folder.iterdir()]
            def right_exists(state, key):
                path = state / "jobs" / f"{key}.json"
                routed = state_router.routed_path_exists(path) if key else False
                return key and (path.exists() if routed is None else routed)
        ''')
        self.assertEqual(routed_file_calls({"core/x.py": right}), [])

    def test_the_scan_follows_path_helpers_and_lets_be_only_guarded_calls(self):
        guards = textwrap.dedent('''
            import hashlib, json, os, shutil
            from pathlib import Path
            from covey.core import state_adapter, state_router
            OWNER_CHAT = "owner-chat.json"
            def _path(ctx, backend, sid):
                key = hashlib.sha256(json.dumps([backend, sid]).encode()).hexdigest()
                folder = Path(ctx.state_dir) / "native-session-guards"
                if folder.is_symlink():
                    raise ValueError("bad")
                return folder / (key + ".json")
            def blocked(ctx, backend, sid):
                return bool(sid) and _path(ctx, backend, sid).exists()
            def finish(ctx, backend, sid):
                path = _path(ctx, backend, sid)
                path.unlink()
            def owner(state_dir):
                base = Path(state_dir)
                for path in (base / "owner-identity.json", base / OWNER_CHAT):
                    path.stat()
            def commented(state, tid):
                # state_router.exists would be right here; the comment says so but the code does not.
                return (state / "topics" / tid / "topic.json").exists()
            def moved(state, tmp):
                os.replace(tmp, state / "jobs" / "k.json")
                shutil.copy2(state / "questions" / "q.json", tmp)
                return os.path.exists(state / "jobs" / "k.json")
            def guarded_if(state, path):
                if state_router.is_routed(path):
                    return state_router.read_text(path)
                return path.read_text()
            def guarded_branch(state):
                path = state / "jobs" / "k.json"
                if state_adapter.is_db_mode(state):
                    return state_router.exists(path)
                else:
                    return path.exists()
            def guarded_flag(state):
                db = state_adapter.is_db_mode(state)
                path = state / "jobs" / "k.json"
                return state_router.exists(path) if db else path.exists()
            def guarded_handled(state):
                path = state / "jobs" / "k.json"
                handled, raw = state_router.read_routed_json(path)
                if not handled:
                    raw = json.loads(path.read_text())
                if not state_router.delete_routed_path(path):
                    path.unlink()
                return raw
            def half_asked(state):
                path = state / "jobs" / "k.json"
                if state_adapter.is_db_mode(state):
                    state_router.unlink(path)
                path.exists()
            def listed_rows(state):
                for path in state_router.json_paths(state / "questions"):
                    path.read_text()
            class Store:
                def __init__(self, state):
                    self.folder = Path(state) / "native-session-guards"
                def file(self, sid):
                    return self.folder / f"{sid}.json"
                def gone(self, sid):
                    self.file(sid).unlink()
        ''')
        other = textwrap.dedent('''
            from covey.core import guards
            from covey.core.guards import _path
            def elsewhere(ctx):
                return guards._path(ctx, "b", "s").exists() or _path(ctx, "b", "s").is_file()
        ''')
        found = routed_file_calls({"core/guards.py": guards, "core/other.py": other})
        self.assertEqual([line.split(" ", 1)[1] for line in found], [
            "blocked exists ^/native-session-guards/x.json", "finish unlink ^/native-session-guards/x.json",
            "owner stat ^/owner-identity.json", "commented exists ^/topics/x/topic.json",
            "moved replace ^/jobs/k.json", "moved copy2 ^/questions/q.json", "moved exists ^/jobs/k.json",
            "half_asked exists ^/jobs/k.json", "listed_rows read_text ^/questions/x.json",
            "gone unlink ^/native-session-guards/x.json",
            "elsewhere exists ^/native-session-guards/x.json", "elsewhere is_file ^/native-session-guards/x.json"])


class MidStateTest(unittest.TestCase):
    """G4 (WAVE12 C11, T904): a module that writes sending, creating, running, submitting or uncertain is in
    tests/golden/midstates.json with what a restart leaves of it, and has its 重启后再点一次 cells in tests/test_matrix.py."""

    def found(self) -> dict:
        found = {}
        for path in sorted(PACKAGE.rglob("*.py")):
            states = mid_states_written(parse(read(path)))
            if states:
                found[path.relative_to(REPO).as_posix()] = states
        return found

    def test_every_module_writing_a_mid_state_is_listed_with_its_restart_cells(self):
        import json
        listed = json.loads(read(MIDSTATES))["modules"]
        self.assertEqual(mid_state_problems(self.found(), listed, restart_cells()), [])

    def test_the_check_finds_writes_and_leaves_reads_and_says_what_is_stale(self):
        source = textwrap.dedent('''
            record = {"state": "sending", "other": "running"}
            save(path, {**record, "status": "done" if ok else "uncertain"})
            row["status"] = "creating"
            update(path, state="submitting")
            store.query(status="running")
            reply(False, "x", status="uncertain")
            if record.get("state") == "running":
                pass
        ''')
        self.assertEqual(mid_states_written(parse(source)), {"sending", "uncertain", "creating", "submitting"})
        cells = {"covey/a.py": ["飞书", "网页"], "covey/gone.py": ["飞书", "网页"], "covey/half.py": ["飞书"]}
        listed = {"covey/a.py": {"states": ["sending"], "restart": "x"}, "covey/gone.py": {"states": ["running"], "restart": "y"},
                  "covey/half.py": {"states": ["running"], "restart": ""}}
        problems = mid_state_problems({"covey/a.py": {"sending", "uncertain"}, "covey/new.py": {"running"},
                                       "covey/half.py": {"running"}}, listed, {**cells, "covey/extra.py": ["飞书", "网页"]})
        self.assertEqual(len(problems), 6, problems)
        for words in ("covey/new.py 写中间态", "covey/a.py 写的中间态是", "covey/gone.py 已不写中间态", "covey/half.py 没写重启后",
                      "covey/half.py 的「重启后再点一次」格", "covey/extra.py 在 RESTART_CELLS 里但没登记"):
            self.assertTrue(any(line.startswith(words) for line in problems), words)
        self.assertEqual(mid_state_problems({}, {}, {}), [])


# app/'s subpackages from the top down (docs/architecture.md 分层与包职责): a module imports, as it loads, from its own
# subpackage, from those below it and from app/'s root, never from one above. app/'s root is the base under them all:
# what every subpackage uses, and the composition roots app/unified.py and app/app.py, which build the Bridge from all
# of them and stand outside the order. A new module goes into the subpackage it belongs to.
APP_LAYERS = ("web", "clicks", "steer", "turns", "collab", "launch", "panels", "proxy", "project", "butler", "memory",
              "questions", "nodes", "channels", "plugins")
APP_COMPOSITION = frozenset({"unified", "app"})
APP_ROOT = APP_COMPOSITION | {
    "access", "answers", "artifact_policy", "artifacts", "assist", "availability", "binding", "butler_harness",
    "butler_reactions", "card_actions", "card_lanes", "card_publish", "card_queue", "form_cards", "harnesses",
    "health", "launch_models", "menu_panel", "old_paths", "prompts", "runner_ipc", "runtime", "stale", "submission",
    "account_pools",  # A Harness's pool of accounts, read by app/assist.py, app/panels and app/web alike.
    "kept_cards",  # The cards a click writes again, kept by app/turns (answers) and app/butler (relays), written by app/clicks.
    "topic_links", "topics", "worktrees",
    "target_resolver",  # The one lookup of the topic an op acts on, every role's (app/topics.py, app/web, app/project).
    "binding_switch"}  # A switch of a topic with a turn running, deferred or forced, every role's (app/binding.py underneath).
APP_LAYERS_FILE = REPO / "tests" / "golden" / "app_layers.json"


def load_imports(source):
    """(module, imported name or None, line) of each absolute import in ``source`` outside its functions and classes:
    in its body and the if, try and with blocks there (one whose failure is caught, and ``if TYPE_CHECKING:``, too, as
    every direction of docs/architecture.md 分层与包职责 counts them)."""
    found = []

    def visit(body):
        for node in body:
            if isinstance(node, ast.Import):
                found.extend((alias.name, None, node.lineno) for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.extend((node.module, alias.name, node.lineno) for alias in node.names)
            elif isinstance(node, ast.If):
                visit(node.body)
                visit(node.orelse)
            elif isinstance(node, ast.Try):
                for block in (node.body, *(handler.body for handler in node.handlers), node.orelse, node.finalbody):
                    visit(block)
            elif isinstance(node, ast.With):
                visit(node.body)

    visit(parse(source).body)
    return found


def app_layer(path):
    """The subpackage of app/ the module at ``path`` (relative to covey/) is in; "" for app/'s root; None for a
    composition root."""
    parts = Path(path).parts
    if len(parts) > 2:
        return parts[1]
    return None if Path(path).stem in APP_COMPOSITION else ""


def upward_imports(sources):
    """"<importer> -> <imported>" (paths relative to covey/) of each import of a module of app/ in ``sources``
    ({path relative to covey/: source} of app/'s modules) that reaches up the order: a subpackage's import of a
    subpackage above its own, the root's of any subpackage; outside functions and classes (load_imports)."""
    rank = {layer: n for n, layer in enumerate(APP_LAYERS)} | {"": len(APP_LAYERS)}
    paths = {}
    for path in sources:
        parts = ["covey", *Path(path).with_suffix("").parts]
        paths[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    found = set()
    for path, source in sources.items():
        mine = app_layer(path)
        if mine is None:
            continue
        for module, name, _ in load_imports(source):
            target = paths.get(f"{module}.{name}") or paths.get(module)
            theirs = app_layer(target) if target else None
            if theirs is not None and theirs in rank and rank[theirs] < rank[mine]:
                found.add(f"{path} -> {target}")
    return found


class AppLayersTest(unittest.TestCase):
    """app/'s subpackages keep their order (APP_LAYERS): the module-level imports that reach up it today are listed
    in tests/golden/app_layers.json, which only shrinks; app/'s root holds its base and the composition roots alone."""

    def test_app_is_the_ordered_subpackages_and_a_root_of_its_base(self):
        app = PACKAGE / "app"
        packages = sorted(path.name for path in app.iterdir() if (path / "__init__.py").is_file())
        self.assertEqual(packages, sorted(APP_LAYERS), "app/ 的子包和 APP_LAYERS 的层序要对上：新子包先定它在哪一层")
        for name in APP_LAYERS:
            self.assertEqual(read(app / name / "__init__.py"), "", f"app/{name}/__init__.py 要是空的（硬约束）")
        root = {path.stem for path in app.glob("*.py")} - {"__init__"}
        self.assertEqual(sorted(root - APP_ROOT), [], "新模块放进它所属的 app/ 子包；app/ 根只放到处用到的公共模块和组合根")
        self.assertEqual(sorted(APP_ROOT - root), [], "这些公共模块已不在 app/ 根：从 APP_ROOT 去掉")

    def test_no_new_import_reaches_up_the_layers(self):
        import json
        allowed = set(json.loads(read(APP_LAYERS_FILE))["upward"])
        found = upward_imports({path.relative_to(PACKAGE).as_posix(): read(path)
                                for path in sorted((PACKAGE / "app").rglob("*.py")) if "__pycache__" not in path.parts})
        self.assertEqual(sorted(found - allowed), [],
                         f"app/ 子包从上到下是 {' > '.join(APP_LAYERS)} > app/ 根：下层不在加载时导入上层，挪到下层、"
                         "改成函数里的导入或经参数传进来（tests/golden/app_layers.json 只减不增）")
        self.assertEqual(sorted(allowed - found), [], "这些导入已经不往上了：从 tests/golden/app_layers.json 去掉")

    def test_the_scan_finds_each_kind_of_upward_import(self):
        sources = {
            "app/nodes/a.py": textwrap.dedent("""\
                from typing import TYPE_CHECKING
                from covey.app.turns import worker
                import covey.app.web.web_sync
                from covey.app.questions.questions import Questions
                from covey.app.nodes import devices
                from covey.app import topics
                try:
                    from covey.app.clicks import cards
                except ImportError:
                    cards = None
                if TYPE_CHECKING:
                    from covey.app.butler import butler
                def later():
                    from covey.app.panels import pins
                class Late:
                    from covey.app.launch import launch
                """),
            "app/nodes/devices.py": "", "app/turns/worker.py": "", "app/web/web_sync.py": "",
            "app/questions/questions.py": "", "app/clicks/cards.py": "", "app/butler/butler.py": "",
            "app/panels/pins.py": "", "app/launch/launch.py": "", "app/turns/__init__.py": "",
            "app/topics.py": "from covey.app.nodes import devices\nfrom covey.app import unified\n",
            "app/unified.py": "from covey.app.web import web_sync\n", "app/app.py": "",
            "app/web/web_ops.py": "from covey.app.turns import worker\nfrom covey.app import app, topics\n",
            "app/clicks/__init__.py": "", "app/turns/x.py": "from covey.app.clicks import not_a_module\n"}
        self.assertEqual(upward_imports(sources), {
            "app/nodes/a.py -> app/turns/worker.py", "app/nodes/a.py -> app/web/web_sync.py",
            "app/nodes/a.py -> app/questions/questions.py", "app/nodes/a.py -> app/clicks/cards.py",
            "app/nodes/a.py -> app/butler/butler.py",
            "app/topics.py -> app/nodes/devices.py", "app/turns/x.py -> app/clicks/__init__.py"})


CODE_TASTE_ALLOWLIST = REPO / "tests" / "golden" / "code_taste_allowlist.json"
DEV_ID_RE = re.compile(r"(?<![A-Za-z0-9_])(?:T\d{3,4}|WAVE\d+|W\d-[A-Z0-9]|P[01]-\d+)(?![A-Za-z0-9_])")


class TopicStopTest(unittest.TestCase):
    """A topic's stop has one body (app/project/topic_stop.py): the page's stop put six things away, a card's 停止 none of them, as each
    entry called the steps it knew of. What puts the waiting things of a stopped topic away is called there; elsewhere only by what
    is no stop of a topic."""

    ELSEWHERE = {
        "close_open_launches": {"app/butler/butler_topics.py"},  # A topic started over with another request.
        "put_off": {"app/binding_switch.py"},  # 停止本轮并切换: the retries alone, its 到点回来看 stays.
        "retire_open_questions": {
            "app/binding.py", "app/launch/rewind.py", "app/project/project_end.py",  # A switch, a frozen topic; 回退; a project's end.
            "app/project/project_tools.py"},  # One question its lead takes back.
        "stop_topic": {
            "app/butler/butler_tools.py", "app/project/project_tools.py"},  # Thin wrappers around topic_stop.stop.
    }

    def test_only_the_one_stop_puts_away_what_waits_in_a_topic(self):
        found = {name: set() for name in self.ELSEWHERE}
        for path in sorted((PACKAGE / "app").rglob("*.py")):
            source = read(path)
            if not any(name in source for name in found):
                continue
            for node in walk(parse(source)):
                if isinstance(node, ast.Call):
                    called = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
                    if called in found:
                        found[called].add(path.relative_to(PACKAGE).as_posix())
        for name, allowed in self.ELSEWHERE.items():
            self.assertEqual(found[name], allowed | {"app/project/topic_stop.py"},
                             f"停止一个话题走 app/project/topic_stop.py 的 stop 或 clear，别在入口里单独调 {name}")


class EndedInRunnerTest(unittest.TestCase):
    """Whether a task's own process has ended it before this Bridge looked is asked in one place, app/runtime.py ``ended_in_runner``, and by
    every way to stop a task: one entry that looked for itself left the three others saying 正在停 of a task that was over."""

    HOME = "app/runtime.py ended_in_runner"
    ASKS = {"app/web/web_ops.py stop", "app/clicks/task_controls.py _live_stop_target",
            "app/clicks/task_controls.py cancel_reply_job_from_card", "app/project/topic_stop.py still_unstopped"}
    # Those that hold a job and read its record for something else: whose run directory it is, not whether it ended.
    OTHERWISE = {"app/turns/detached.py adopt_runners", "app/turns/job_dispatch.py _process_reply_job", "app/turns/silent_switch.py ask"}
    RECORD = {"find_job_record", "read_job_record", "topic_job_records"}

    @classmethod
    def _looks(cls, source: str) -> tuple[set, set]:
        """(the functions of ``source`` that ask ``ended_in_runner``, those that read the record of a job they ask the run
        directory of)."""
        asks, own = set(), set()
        for node in walk(parse(source)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {getattr(part, "attr", "") or getattr(part, "id", "") for part in ast.walk(node)}
                if "ended_in_runner" in names:
                    asks.add(node.name)
                if "detached_run_dir" in names and names & cls.RECORD:
                    own.add(node.name)
        return asks, own

    def test_every_way_to_stop_a_task_asks_the_one_that_looks(self):
        asks, own = set(), set()
        for path in sorted((PACKAGE / "app").rglob("*.py")):
            source = read(path)
            if "ended_in_runner" in source or "detached_run_dir" in source:
                name = path.relative_to(PACKAGE).as_posix()
                for found, into in zip(self._looks(source), (asks, own)):
                    into.update(f"{name} {each}" for each in found)
        self.assertEqual(own, self.OTHERWISE | {self.HOME}, f"任务进程是否已经写完结局只在 {self.HOME} 里判断，别在入口里另看一遍任务记录")
        self.assertLessEqual(self.ASKS, asks, f"停止入口要先问 {self.HOME}：主进程半秒后才收走已经结束的任务")

    def test_the_scan_finds_one_that_looks_for_itself(self):
        source = ("def stop(job):\n    if job.detached_run_dir and find_job_record(state, job.message_id)['status'] in ENDED:\n        return\n"
                  "def ask(job):\n    return ended_in_runner(runtime, state, job)\n")
        self.assertEqual(self._looks(source), ({"ask"}, {"stop"}))


class JobEndTest(unittest.TestCase):
    """一轮结束只有一个出口：app/runtime.py ``unregister_reply_job`` 先记“答案已定”再注销。绕过它直接注销，手里还拿着这一轮的线程（网页
    发来的图正在取）会以为它还在跑，把话送进一轮已经结束的任务里。"""

    def test_only_the_runtime_takes_a_job_out_of_the_registry(self):
        found = {(path.relative_to(PACKAGE).as_posix(), ast.unparse(node))  # Named at all: called, or handed on to be called.
                 for path in sorted(PACKAGE.rglob("*.py")) if ".unregister" in read(path)
                 for node in walk(parse(read(path)))
                 if isinstance(node, ast.Attribute) and node.attr == "unregister"}
        self.assertEqual(found, {("app/runtime.py", "self.jobs.unregister"), ("app/unified.py", "self.channels.unregister")},
                         "任务结束走 Runtime.unregister_reply_job，别直接调 jobs.unregister")


class CodeTasteGuardTest(unittest.TestCase):
    """Shrink-only structural guards backed by tests/golden/code_taste_allowlist.json:
    no new internal dev IDs in production comments/docstrings, no new single-call <=3-line top-level private helpers,
    and no new >10-parameter top-level functions under covey/."""

    def test_no_new_dev_ids_single_call_helpers_or_many_param_functions(self):
        import io
        import json
        import tokenize

        allow = json.loads(read(CODE_TASTE_ALLOWLIST))
        allowed_dev = allow["dev_ids_in_comments"]
        allowed_helpers = set(allow["single_call_helpers"])
        allowed_params = set(allow["many_param_functions"])

        dev_growth = []
        found_helpers = set()
        found_params = set()
        for path in sorted(PACKAGE.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(PACKAGE).as_posix()
            src = read(path)
            tree = ast.parse(src)
            cnt = 0
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type == tokenize.COMMENT:
                    cnt += len(DEV_ID_RE.findall(tok.string))
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                    first = node.body[0]
                    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                        cnt += len(DEV_ID_RE.findall(first.value.value))
            if cnt > allowed_dev.get(rel, 0):
                dev_growth.append(f"{rel}: {cnt} > allowed {allowed_dev.get(rel, 0)}")

            name_uses = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    name_uses[node.id] = name_uses.get(node.id, 0) + 1
                elif isinstance(node, ast.Attribute):
                    name_uses[node.attr] = name_uses.get(node.attr, 0) + 1
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = node.args
                    n_params = len(args.posonlyargs) + len(args.args) + len(args.kwonlyargs)
                    if n_params > 10:
                        found_params.add(f"{rel}:{node.name}")
                    if node.name.startswith("_") and not node.name.startswith("__"):
                        body = node.body
                        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                            body = body[1:]
                        span = (body[-1].end_lineno - body[0].lineno + 1) if body else 0
                        if 0 < span <= 3 and name_uses.get(node.name, 0) == 1:
                            found_helpers.add(f"{rel}:{node.name}")

        self.assertEqual(dev_growth, [], "生产代码注释或 docstring 新增了内部开发编号（Tnnn/WAVE/W-X/P0-x），请改写成通用说明")
        self.assertEqual(sorted(found_helpers - allowed_helpers), [],
                         "新增了只调用一次的 <=3 行顶层私有小助手，请直接内联（白名单只减不增）")
        self.assertEqual(sorted(found_params - allowed_params), [],
                         "新增了超过 10 个参数的顶层函数，请收敛成数据类或配置对象（白名单只减不增）")


CARD_WRITE_ALLOWLIST = REPO / "tests" / "golden" / "card_write_allowlist.json"
CARD_SIZE_MAGIC_INTS = frozenset({24_000, 25_000, 28_000, 29_000, 30_000})
CARD_SIZE_NAME_RE = re.compile(
    r"(?:"
    r"^(?:ANSWER_CARD_BYTES|SENT_BYTES|CARD_TEXT_BYTES|CARD_LIMIT|card_limit|"
    r"OLD_SNAPSHOT_BYTES|TRACE_BYTES|SAMPLE_BYTES|FILE_BYTES|"
    r"TRACE_ELEMENTS|WRAPPER_NODES|NODE_SHARE|PAGE_NODES|RESULT_NODES|PAGE_FLOOR|"
    r"PANEL_NODES_FLOOR|PANEL_FLOOR|MIN_BODY_COST|TRACE_COST|WRAPPER_COST|"
    r"MAX_PAGES|MIN_ROOM|STREAM_PROGRESS_STATUS_MAX_CHARS)$"
    r"|(?:CARD|NODE|ELEMENT|PANEL|PAGE)_(?:.*(?:BYTES|SIZE|LIMIT|NODES|ELEMENTS|COST|FLOOR|PAGES|ROOM|MARGIN))$"
    r")",
    re.IGNORECASE,
)
DIRECT_CARD_WRITE_METHODS = frozenset({
    "patch_card",
    "put_card",
    "write_card",
    "create_card",
    "send_card",
    "send_card_to_user",
    "create_and_send_card",
})
DIRECT_CARD_WRITE_EXEMPT = frozenset({
    "covey/feishu/messenger.py",
    "covey/feishu/cardkit.py",
    "covey/feishu/delivery.py",
})


def scan_card_size_literals(sources) -> set[str]:
    """Find hardcoded Feishu card size/page/node/cost literals outside covey/core/card_limits.py."""
    found: set[str] = set()
    for rel, source in sources:
        if rel == "covey/core/card_limits.py" or rel.startswith("covey/backends/"):
            continue
        tree = parse(source)
        stack: list[str] = []
        seen_lines: set[int] = set()
        in_cards = rel.startswith("covey/cards/")
        in_card_or_app = in_cards or rel.startswith("covey/app/")

        def matches_name(name: str) -> bool:
            if CARD_SIZE_NAME_RE.search(name):
                return True
            return in_cards and name == "MARGIN"

        def visit(node):
            scoped = isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            if scoped:
                stack.append(node.name)
            if isinstance(node, ast.Assign):
                names = []
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        names.append(target.id)
                    elif isinstance(target, ast.Attribute):
                        names.append(target.attr)
                    elif isinstance(target, ast.Tuple):
                        names.extend(elt.id for elt in target.elts if isinstance(elt, ast.Name))
                vals = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]
                paired = vals if len(vals) == len(names) else [node.value] * len(names)
                for name, val in zip(names, paired):
                    sym = ".".join([*stack, name]) if stack else name
                    if isinstance(val, ast.Constant) and type(val.value) is int:
                        if matches_name(name) or (in_card_or_app and val.value in CARD_SIZE_MAGIC_INTS):
                            found.add(f"{rel}:{sym}")
                            seen_lines.add(node.lineno)
                    elif isinstance(val, ast.Dict) and name == "LIMITS":
                        keys = {k.value for k in val.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                        if {"nodes", "bytes"} <= keys:
                            found.add(f"{rel}:{sym}")
                            seen_lines.add(node.lineno)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if isinstance(node.value, ast.Constant) and type(node.value.value) is int:
                    name = node.target.id
                    sym = ".".join([*stack, name]) if stack else name
                    if matches_name(name) or (in_card_or_app and node.value.value in CARD_SIZE_MAGIC_INTS):
                        found.add(f"{rel}:{sym}")
                        seen_lines.add(node.lineno)
            elif in_card_or_app and isinstance(node, ast.Constant) and type(node.value) is int:
                if node.value in CARD_SIZE_MAGIC_INTS and node.lineno not in seen_lines:
                    scope = ".".join(stack) or "<module>"
                    found.add(f"{rel}:{scope}@literal({node.value})")
            for child in ast.iter_child_nodes(node):
                visit(child)
            if scoped:
                stack.pop()

        visit(tree)
    return found


def scan_direct_card_writes(sources) -> dict[str, int]:
    """Count direct calls or references (including functools.partial) to low-level card write methods."""
    keys: list[str] = []
    for rel, source in sources:
        if rel in DIRECT_CARD_WRITE_EXEMPT:
            continue
        tree = parse(source)
        stack: list[str] = []

        def visit(node):
            scoped = isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            if scoped:
                stack.append(node.name)
            if isinstance(node, ast.Attribute) and node.attr in DIRECT_CARD_WRITE_METHODS:
                scope = ".".join(stack) or "<module>"
                keys.append(f"{rel}::{scope}::{node.attr}")
            for child in ast.iter_child_nodes(node):
                visit(child)
            if scoped:
                stack.pop()

        visit(tree)
    return counted(keys)


class CardLimitsAndDirectWriteTest(unittest.TestCase):
    """Shrink-only guards backed by tests/golden/card_write_allowlist.json:
    no new scattered card size/page/node/cost literals outside core/card_limits.py,
    and no new direct calls/bindings to low-level card write APIs outside feishu/(messenger|cardkit|delivery).py."""

    def _package_sources(self):
        sources = [
            (path.relative_to(REPO).as_posix(), read(path))
            for path in sorted(PACKAGE.rglob("*.py"))
            if "__pycache__" not in path.parts
        ]
        check_script = REPO / "scripts" / "cardkit_check.py"
        if check_script.is_file():
            sources.append((check_script.relative_to(REPO).as_posix(), read(check_script)))
        return sources

    def test_no_new_card_size_literals_outside_card_limits(self):
        import json

        allowed = set(json.loads(read(CARD_WRITE_ALLOWLIST))["card_size_literals"])
        found = scan_card_size_literals(self._package_sources())
        self.assertEqual(
            sorted(found - allowed),
            [],
            "新增了散落的飞书卡片尺寸/节点/页数字面量，请统一引用 covey/core/card_limits.py（白名单只减不增）",
        )
        self.assertEqual(
            sorted(allowed - found),
            [],
            "这些散落卡片尺寸字面量已清理，请从 tests/golden/card_write_allowlist.json 移除",
        )

    def test_no_new_direct_card_writes(self):
        import json

        allowed = json.loads(read(CARD_WRITE_ALLOWLIST))["direct_card_writes"]
        pkg_only = [
            (path.relative_to(REPO).as_posix(), read(path))
            for path in sorted(PACKAGE.rglob("*.py"))
            if "__pycache__" not in path.parts
        ]
        found = scan_direct_card_writes(pkg_only)
        new, stale_items = against(found, allowed)
        self.assertEqual(
            new,
            {},
            "新增了直接调用底层写卡接口（patch_card/put_card 等）的位置，请走统一写卡封装（白名单只减不增）",
        )
        self.assertEqual(
            stale_items,
            {},
            "这些直接写卡点已收口，请从 tests/golden/card_write_allowlist.json 删减对应白名单",
        )

    def test_scanners_catch_new_literals_direct_writes_partials_and_stale_entries(self):
        sample = [
            ("covey/core/card_limits.py", "CARD_BYTES = 30_000\nCARD_NODES = 200\n"),
            ("covey/cards/new_card.py", textwrap.dedent("""\
                from covey.core import card_limits
                SAFE_BYTES = card_limits.CARD_BYTES - 1500
                CUSTOM_CARD_BYTES = 28_000
                MAX_PAGES = 6
                def f(x):
                    return min(x, 25_000)
            """)),
            ("covey/app/new_panel.py", textwrap.dedent("""\
                import functools
                def paint(messenger, cid):
                    fn = functools.partial(messenger.patch_card, cid)
                    messenger.put_card(cid, {})
                    return fn
            """)),
            ("covey/feishu/messenger.py", "def p(self):\n    return self.patch_card(1, 2, {})\n"),
        ]
        lits = scan_card_size_literals(sample)
        self.assertEqual(
            lits,
            {
                "covey/cards/new_card.py:CUSTOM_CARD_BYTES",
                "covey/cards/new_card.py:MAX_PAGES",
                "covey/cards/new_card.py:f@literal(25000)",
            },
        )
        writes = scan_direct_card_writes(sample)
        self.assertEqual(
            writes,
            {
                "covey/app/new_panel.py::paint::patch_card": 1,
                "covey/app/new_panel.py::paint::put_card": 1,
            },
        )
        new, stale_items = against(
            writes,
            {
                "covey/app/new_panel.py::paint::patch_card": 1,
                "covey/app/old_panel.py::gone::put_card": 1,
            },
        )
        self.assertEqual(new, {"covey/app/new_panel.py::paint::put_card": 1})
        self.assertEqual(stale_items, {"covey/app/old_panel.py::gone::put_card": 1})


# 防漂移（docs/design-consensus.md 规则 1、3）：模型归谁、能不能接活、辅助模型拒不拒、网关插件的缓存怎么失效，各只有一个入口。
# 名单里是今天还在的写法和它为什么可以，只减不增：多一处失败，名单上的没了也失败。
class _Uses(_Calls):
    """``modules`` 里那些函数在一个模块里的每一处引用：调用、当值传走、换个名字都算（``_Calls`` 只认调用）。"""

    def _seen(self, node):
        target = self._target(node)
        if target:
            self.found.append((".".join(self.stack) or "<module>", f"{target[0].rsplit('.', 1)[-1]}.{target[1]}", node))
        self.generic_visit(node)

    visit_Name = visit_Attribute = _seen
    visit_Call = ast.NodeVisitor.generic_visit


def module_uses(sources, modules):
    """``sources`` 里每处引用 ``modules`` 的函数：{"<文件>::<所在函数>::<模块>.<函数>": 次数}。"""
    keys, wanted = [], [name for names in modules.values() for name in names]
    for rel, source in sources:
        if not any(name in source for name in wanted):
            continue  # 名字都没出现过，不用再读一遍它的语法树。
        visitor = _Uses(modules)
        visitor.visit(parse(source))
        keys += [f"{rel}::{scope}::{name}" for scope, name, _ in visitor.found]
    return counted(keys)


def names_read(source, words) -> list:
    """一个模块里提到 ``words`` 的每一处，(所在函数, 名字)：变量、属性、导入（换名也算）、定义，和 ``getattr`` 里写成字符串的。"""
    found = []
    if not any(word in source for word in words):
        return found

    def visit(node, scope):
        said = {ast.Name: "id", ast.Attribute: "attr", ast.alias: "name"}.get(type(node))
        if said and getattr(node, said) in words:
            found.append((scope, getattr(node, said)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("getattr", "hasattr", "setattr"):
            found.extend((scope, arg.value) for arg in node.args if isinstance(arg, ast.Constant) and arg.value in words)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in words:
                found.append((scope, node.name))
            scope = node.name if scope == "<module>" else f"{scope}.{node.name}"
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(parse(source), "<module>")
    return found


class _HandRoutes(ast.NodeVisitor):
    """一个模块里手写的“这个模型是谁家的”，记成 (所在函数, 写法)：

    - ``own_login``：读供应商的 ``.own_login``（调用同名函数不算）；
    - ``prefix``：拿模型名去比前缀（``model.startswith(…)``），或拿网关、转发、供应商、ACP 代理的 ``.prefix`` 去比别的
      （``gateway.prefix``、``relay.prefix``……）；别的东西也有叫 ``.prefix`` 的字段（状态库的路径规则），不算；
    - ``slash``：看模型名里有没有 ``/``，或在 ``/`` 处切开。

    模型名按变量、属性、键的名字认（``model``、``slug``、``model_text``……），函数里改名再用也认。拼带前缀的 id、去掉前缀、
    取最后一段当显示名（``rsplit``）不是判断，不算。"""

    NAMED = re.compile(r"(?:^|_)(?:model|slug)(?:_id|_text|_name|_key)?$")
    OWNER = re.compile(r"(?:^|_)(?:gateway|gw|relay|provider|agent)$")

    def __init__(self):
        self.stack, self.renamed, self.found = [], [set()], []

    def _named(self, word):
        return isinstance(word, ast.Constant) and bool(self.NAMED.search(str(word.value)))

    def of_model(self, node):
        if isinstance(node, ast.Name):
            return bool(self.NAMED.search(node.id)) or any(node.id in names for names in self.renamed)
        if isinstance(node, ast.Attribute):
            return bool(self.NAMED.search(node.attr))
        if isinstance(node, ast.Subscript):
            return self._named(node.slice)
        if isinstance(node, ast.BoolOp):
            return any(map(self.of_model, node.values))
        if isinstance(node, ast.IfExp):
            return self.of_model(node.body) or self.of_model(node.orelse)
        if isinstance(node, ast.NamedExpr):
            return self.of_model(node.value)
        if not isinstance(node, ast.Call):
            return False
        if isinstance(node.func, ast.Name):  # str(model or ""), getattr(ctx, "model", "")
            return (node.func.id == "str" and any(map(self.of_model, node.args))
                    or node.func.id == "getattr" and self._named(node.args[1]))
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            return bool(node.args) and self._named(node.args[0])
        return isinstance(node.func, ast.Attribute) and node.func.attr in ("strip", "lower") and self.of_model(node.func.value)

    def of_prefix(self, node):
        """``node`` 里有没有哪家网关、转发、供应商或代理的 ``.prefix``。"""
        return any(isinstance(part, ast.Attribute) and part.attr == "prefix"
                   and self.OWNER.search(getattr(part.value, "id", "") or getattr(part.value, "attr", ""))
                   for part in ast.walk(node))

    def _note(self, what):
        self.found.append((".".join(self.stack) or "<module>", what))

    def _scoped(self, node):
        self.stack.append(node.name)
        self.renamed.append(set())
        if not isinstance(node, ast.ClassDef):
            for part in ast.walk(node):
                if isinstance(part, ast.Assign) and self.of_model(part.value):
                    self.renamed[-1].update(target.id for target in part.targets if isinstance(target, ast.Name))
        self.generic_visit(node)
        self.renamed.pop()
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

    def visit_Attribute(self, node):
        if node.attr == "own_login":
            self._note("own_login")
        self.generic_visit(node)

    def visit_Compare(self, node):
        if (isinstance(node.left, ast.Constant) and node.left.value == "/" and isinstance(node.ops[0], (ast.In, ast.NotIn))
                and self.of_model(node.comparators[0])):
            self._note("slash")
        elif self.of_prefix(node):
            self._note("prefix")
        self.generic_visit(node)

    def visit_Call(self, node):
        func, first = node.func, node.args[0] if node.args else None
        word = first.value if isinstance(first, ast.Constant) else None
        if isinstance(func, ast.Name) and func.id == "getattr" and any(
                isinstance(arg, ast.Constant) and arg.value == "own_login" for arg in node.args):
            self._note("own_login")
        if isinstance(func, ast.Attribute) and first is not None:
            fixed = isinstance(word, str) and "/" not in word  # model.startswith("gpt-")：看的是哪个系列，不是谁家的。
            if func.attr == "startswith" and (self.of_prefix(first) or self.of_model(func.value) and not fixed):
                self._note("prefix")
            elif func.attr in ("partition", "split", "find", "index") and word == "/" and self.of_model(func.value):
                self._note("slash")
        if isinstance(func, ast.Attribute) and func.attr == "own_login":  # 同名的函数（quota_failure.own_login），不是供应商的字段。
            for part in (func.value, *node.args, *node.keywords):
                self.visit(part)
            return
        self.generic_visit(node)


class ModelRouteSingleSourceTest(unittest.TestCase):
    """模型归谁、是不是和原生账号共用一份额度，只问 core/model_route.py 的 ``resolve_route``。"""

    OWN = {"covey/core/model_route.py", "covey/core/providers.py", "covey/core/gateways.py"}  # 入口自己和它读的两张表。
    STOCK = {  # "<文件>::<所在函数>::<写法>"：次数。
        "covey/core/acp_agents.py::for_model::prefix": 1,  # resolve_route 靠它认 ACP 代理：它是入口的一部分。
        # 只管显示：网关已知，去掉前缀给人看；一条线路怎么念。
        "covey/app/assist.py::via_of::prefix": 1,
        "covey/core/worker_failover.py::route_words::slash": 1,
        "covey/core/quota_hold.py::instead_words::prefix": 1,
        # 路由已经由 resolve_route 定了，拿它给的前缀看这一家在目录里还有没有模型。
        "covey/backends/agy/bridge.py::AntigravityBackend.start_refusal::prefix": 1,
        "covey/backends/claude/bridge.py::ClaudeBackend.retired_gateway::prefix": 1,
        "covey/backends/claude/turn_relay.py::plugin_turn::prefix": 1,
        "covey/backends/claude/turn_relay.py::_activated::prefix": 1,
        "covey/backends/codex/judge.py::gateway_rows::prefix": 1,
        # 扩展交来的目录行只收它自己声明过的前缀。
        "covey/backends/agy/models.py::extension_models::prefix": 1,
        "covey/backends/claude/models.py::extension_models::prefix": 1,
        # 要不要多读一份目录：不带 / 的模型用不上，省一次读盘；归属随后照样问 resolve_route。
        "covey/backends/claude/bridge.py::ClaudeBackend.retired_gateway::slash": 1,
        "covey/backends/codex/bridge.py::CodexBackend.run::slash": 1,
        "covey/backends/codex/bridge.py::CodexBackend._run::slash": 1,
        "covey/backends/codex/bridge.py::CodexBackend.handoff_summary::slash": 1,
        # Claude Code 目录里哪些是完整 id、哪些是 opus 这样的档位别名。
        "covey/backends/claude/models.py::keep_gateway_models::slash": 1,
        "covey/backends/claude/models.py::saved_native_models::slash": 1,
    }

    @classmethod
    def by_hand(cls, sources):
        keys = []
        for rel, source in sources:
            if rel not in cls.OWN and any(word in source for word in ("own_login", ".prefix", "startswith", '"/"', "'/'")):
                visitor = _HandRoutes()
                visitor.visit(parse(source))
                keys += [f"{rel}::{scope}::{what}" for scope, what in visitor.found]
        return counted(keys)

    def test_a_models_owner_is_asked_of_the_route_and_what_is_left_is_listed(self):
        new, stale = against(self.by_hand(gated_sources()), self.STOCK)
        self.assertEqual(new, {}, "模型是谁家的，问 core/model_route.py resolve_route（kind、prefix、shares_native_account），"
                         "不要自己比前缀、看斜杠或读 own_login")
        self.assertEqual(stale, {}, "这几处已经不手写了：把它们从 STOCK 里删掉")

    def test_a_renamed_model_a_new_check_and_a_stale_listing_are_caught(self):
        sources = [
            ("covey/app/a.py", "def f(ctx):\n    text = str(ctx.model or '').strip()\n    return '/' in text\n"
                               "def g(gw, model):\n    return model.startswith(gw.prefix) or model.partition('/')[0]\n"),
            ("covey/app/b.py", "from covey.core.providers import provider_of as whose\n"
                               "def f(h, m):\n    found = whose(h, m)\n    return found.own_login or getattr(found, 'own_login', 0)\n"),
            ("covey/core/c.py", "class K:\n    def f(self, data, gone):\n        return data.get('model').startswith(tuple(gone))\n"),
            ("covey/core/model_route.py", "def f(model):\n    return '/' in model\n"),
            ("covey/app/d.py", "def f(wanted, gateways, relay, route):\n    if relay.prefix != route.prefix:\n"
                               "        return [gw for gw in gateways if wanted.startswith(gw.prefix)]\n"),
            # 不算的：状态库的路径规则，路径里的 /，自己的字段，拼 id，取显示名，看系列，同名的函数。
            ("covey/core/ok.py", "def f(route, suffix):\n    return suffix.startswith(route.prefix) or route.prefix == '2026'\n"),
            ("covey/app/ok.py", "class K:\n    def f(self, path, gw, model):\n        if '/' in path or path.startswith(self.prefix):\n"
                                "            return gw.prefix + model, model[len(gw.prefix):]\n"
                                "        return model.rsplit('/', 1)[-1], model.startswith('gpt-'), quota_failure.own_login(gw)\n")]
        found = self.by_hand(sources)
        self.assertEqual(found, {"covey/app/a.py::f::slash": 1, "covey/app/a.py::g::prefix": 1, "covey/app/a.py::g::slash": 1,
                                 "covey/app/b.py::f::own_login": 2, "covey/core/c.py::K.f::prefix": 1,
                                 "covey/app/d.py::f::prefix": 2})
        new, stale = against(found, {"covey/app/a.py::f::slash": 1, "covey/app/gone.py::f::slash": 1})
        self.assertEqual(set(new), set(found) - {"covey/app/a.py::f::slash"})
        self.assertEqual(stale, {"covey/app/gone.py::f::slash": 1})


class AvailabilityEntryTest(unittest.TestCase):
    """``app/`` 里“现在能不能接活”只问 app/availability.py 的 ``evaluate``，不自己拼它的零件（最近的失败、网关就绪、额度锁、
    下线的供应商）；退下来的旧入口不许再出现。该问的入口一处都不能少（``ASKS``）。"""

    ENTRY = "covey/app/availability.py"
    ASKS = {  # CALLERS 里每种问法由哪个函数问。少了一处，那个入口就不再看能不能接活；新加一种问法也要登记在这里。
        "dispatch": "covey/app/turns/job_dispatch.py::JobDispatch._process_reply_job",  # 起任务进程之前。
        "task": "covey/app/turns/runs.py::Runs._refusal",  # 这一轮开工之前。
        "assist": "covey/app/assist.py::check",
        "failover": "covey/app/turns/scheduler_failover.py::backup_usable",
        "backup": "covey/app/turns/scheduler_failover.py::backup_usable",
        "switch_hint": "covey/app/launch/harness_switch.py::other_harness_key",
        "handoff": "covey/app/launch/switch_handoff.py::unfit",
        "lead_wake": "covey/app/project/project_loop.py::limit_wait",
    }
    PARTS = {"covey.app.availability": {"snapshot", "backend_refusal", "local_check", "device_check"},
             "covey.core.gateways": {"ready"}, "covey.core.quota_hold": {"blocks", "held"},
             "covey.core.providers": {"retired_provider", "missing_gateway", "is_external"}}
    KEPT = {"availability_health", "NOT_NOW", "NOT_NOW_SECONDS", "HARD_OBSERVED", "TRANSIENT_OBSERVED"}  # evaluate 自己读的底账。
    GONE = {"ask_ready", "ASK_READY"}
    STOCK = {
        # 旧会话写交接摘要之前，再问一次旧后端自己收不收；路由和最近的失败在 unfit 里已经问过 evaluate。
        "covey/app/launch/switch_handoff.py::start_refused::availability.backend_refusal": 1,
        # 派活看的是额度锁到什么时候（一直等到重置），不是现在放不放一次试探；evaluate 问的是后者。
        "covey/app/project/project_tools.py::spent_quota::quota_hold.held": 1,
        # 只拿来显示：健康接口、欢迎卡；runtime.py 是这份记录放的地方。
        "covey/app/health.py::bridge_snapshot::availability_health": 1,
        "covey/app/panels/welcome.py::harnesses::availability_health": 1,
        # 只拿来显示：首包长静默的「看诊断」写这条线路最近一次报错；能切到哪个备用另问 evaluate。
        "covey/app/turns/silent_switch.py::view::availability_health": 1,
        "covey/app/runtime.py::Runtime.__init__::availability_health": 1,
    }

    @classmethod
    def pieces(cls, sources):
        """``app/`` 里绕过入口的引用：零件函数（``PARTS``，换了名字也算），底账和旧入口的名字（``KEPT``、``GONE``）。"""
        inside = [(rel, source) for rel, source in sources if rel.startswith("covey/app/") and rel != cls.ENTRY]
        found = module_uses(inside, cls.PARTS)
        for rel, source in inside:
            for scope, word in names_read(source, cls.KEPT | cls.GONE):
                found[f"{rel}::{scope}::{word}"] = found.get(f"{rel}::{scope}::{word}", 0) + 1
        return found

    def test_the_app_asks_evaluate_and_what_is_left_is_listed(self):
        new, stale = against(self.pieces(gated_sources()), self.STOCK)
        self.assertEqual(new, {}, "能不能接活问 app/availability.py evaluate（caller= 说明是谁问），不要自己拼它的零件")
        self.assertEqual(stale, {}, "这几处已经改问 evaluate 了：把它们从 STOCK 里删掉")

    def test_the_old_entries_stay_out_of_the_package(self):
        found = [f"{rel}::{scope}::{word}" for rel, source in gated_sources() for scope, word in names_read(source, self.GONE)]
        self.assertEqual(found, [], "ask_ready 退下来了：辅助模型也问 availability.evaluate")

    @classmethod
    def asks(cls, sources) -> dict:
        """谁拿哪种问法去问：{``CALLERS`` 的键: "<文件>::<所在函数>"}，几处都问的用逗号隔开。``check_or_raise`` 就是
        ``dispatch``；没写 ``caller=`` 的是 ``task``（``evaluate`` 的默认），写成变量、看不出是哪种的记在 "?" 下。"""
        found: dict = {}
        for rel, source in sources:
            if rel == cls.ENTRY or not ("evaluate" in source or "check_or_raise" in source):
                continue
            for scope, name, call in module_calls(source, {"covey.app.availability": {"evaluate", "check_or_raise"}}):
                caller = next((word.value for word in call.keywords if word.arg == "caller"), None)
                said = {node.value for node in ast.walk(caller) if isinstance(node, ast.Constant)} & set(availability.CALLERS) \
                    if caller is not None else {"task"}
                for kind in {"dispatch"} if name.endswith("check_or_raise") else said or {"?"}:
                    found.setdefault(kind, set()).add(f"{rel}::{scope}")
        return {kind: ", ".join(sorted(places)) for kind, places in found.items()}

    def test_every_gate_that_admits_work_asks_and_none_is_left_out(self):
        self.assertEqual(set(self.ASKS), set(availability.CALLERS), "CALLERS 里每种问法都要登记由谁问")
        self.assertEqual(self.asks(gated_sources()), self.ASKS, "少的那处不再看能不能接活了；多的登记进 ASKS")

    def test_a_gate_taken_out_or_asking_as_another_is_caught(self):
        gate = "from covey.app.availability import check_or_raise\nclass K:\n    def go(self, n, c):\n        {}\n"
        turn = "from covey.app import availability as a\ndef f(s, who):\n    return a.evaluate(s, 'codex'{})\n"
        for sources, asked in (
                ([("covey/app/g.py", gate.format("check_or_raise(n, c)"))], {"dispatch": "covey/app/g.py::K.go"}),
                ([("covey/app/g.py", gate.format("pass"))], {}),
                ([("covey/app/t.py", turn.format(""))], {"task": "covey/app/t.py::f"}),
                ([("covey/app/t.py", turn.format(", caller='failover' if who else 'backup'"))],
                 {"failover": "covey/app/t.py::f", "backup": "covey/app/t.py::f"}),
                ([("covey/app/t.py", turn.format(", caller=who"))], {"?": "covey/app/t.py::f"})):
            with self.subTest(asked=asked):
                self.assertEqual(self.asks(sources), asked)

    def test_an_alias_a_function_handed_on_an_old_name_and_a_stale_listing_are_caught(self):
        sources = [
            ("covey/app/a.py", "from covey.core import quota_hold as hold\ndef f(s):\n    return hold.blocks(s)\n"),
            ("covey/app/b.py", "from covey.core.gateways import ready as up\ndef f(gws):\n    return list(filter(up, gws))\n"),
            ("covey/app/c.py", "def f(s):\n    from covey.app import availability\n    look = availability\n    return look.snapshot(s)\n"),
            ("covey/app/assist.py", "from covey.app.availability import NOT_NOW as LATER\nclass K:\n    ask_ready = True\n"
                                    "def f(runtime):\n    return getattr(runtime, 'availability_health', None)\n"),
            ("covey/app/availability.py", "from covey.core import gateways\ngateways.ready(1)\n"),
            ("covey/core/d.py", "from covey.core import gateways\ngateways.ready(1)\n"),
            ("covey/app/ok.py", "from covey.app import availability\navailability.evaluate(1, 'claude')\nsnapshot(1)\n")]
        found = self.pieces(sources)
        self.assertEqual(found, {
            "covey/app/a.py::f::quota_hold.blocks": 1, "covey/app/b.py::f::gateways.ready": 1,
            "covey/app/c.py::f::availability.snapshot": 1, "covey/app/assist.py::<module>::NOT_NOW": 1,
            "covey/app/assist.py::K::ask_ready": 1, "covey/app/assist.py::f::availability_health": 1})
        new, stale = against(found, {"covey/app/a.py::f::quota_hold.blocks": 2})
        self.assertEqual((len(new), stale), (5, {"covey/app/a.py::f::quota_hold.blocks": 2}))


class NoSilentJudgeFallbackTest(availability_matrix.MatrixCase):
    """每家能一问一答的核心 Harness，遇到网关插件没装或供应商已下线的模型都拒掉，不起进程，不换成空模型或自己的默认模型。
    有哪些家照后端自己报的能力数，不照名字：新加一家就得在矩阵的辅助模型一行登记（tests/test_availability_matrix.py
    ``JUDGES``），并在三种现场里各有一条线路。"""

    def judges(self) -> dict:
        found = {}
        for name in CORE_HARNESSES:
            app = self.apps[name]
            contexts = backend_capability_contexts(app.backend, app.harness.context, self.state)
            if any(track_judge.native(app.backend, ctx) or track_judge.bridge_one_shot(app.backend, ctx) for ctx in contexts):
                found[name] = app.backend
        return found

    @staticmethod
    def slipped(backend, ctx, harness, model):
        """``harness`` 没拒掉 ``model`` 时起的进程各带什么模型（"" 是它自己的默认）；拒掉了是 None。"""
        try:
            return availability_matrix.asked_directly(backend, ctx, harness, model)
        except (AskFailed, track_judge.Failed) as exc:
            return None if exc.reason == "model_unavailable" else [f"拒了，但没说模型没了：{exc.reason}"]

    def test_every_judge_is_registered_and_has_its_rows(self):
        judges = set(self.judges())
        self.assertEqual(judges, set(availability_matrix.JUDGES), "能一问一答的 Harness 要在 test_availability_matrix.JUDGES 登记")
        for scenario, code in (("S1", ""), ("S3", availability_matrix.GONE), ("S4", availability_matrix.GONE)):
            seen = {row.harness for world in availability_matrix.WORLDS[scenario] for row in world.rows if row.start == code}
            self.assertLessEqual(judges, seen, f"{scenario} 少了这几家的线路")

    def test_no_judge_takes_a_model_whose_gateway_or_provider_is_gone(self):
        unplugged = availability_matrix.WORLDS["S3"][0]
        self.assertFalse(unplugged.installed)
        with self.world(unplugged):
            for harness, backend in self.judges().items():
                for model in ("gonegw/m1", *(prefix + "m1" for prefix in providers.RETIRED_PREFIXES)):
                    with self.subTest(harness=harness, model=model):
                        self.assertIsNone(self.slipped(backend, self.apps[harness].harness.context, harness, model))

    def test_a_judge_that_falls_back_and_one_not_registered_are_caught(self):
        class Falls:
            """认不得的模型：一种换成自己的默认，一种原样交给原生账号。"""
            def __init__(self, *flags):
                self.flags = flags

            def ask_once(self, ctx, system, data, *, limit, cwd=None, follow="", effort=""):
                one_shot.run_lines(["codex", "exec", *self.flags], {}, limit=limit)

        for flags, launched in (((), [""]), (("-m", "gonegw/m1"), ["gonegw/m1"])):
            self.assertEqual(self.slipped(Falls(*flags), self.ctx, "codex", "gonegw/m1"), launched)
        with mock.patch.dict(availability_matrix.JUDGES):
            del availability_matrix.JUDGES["agy"]
            with self.assertRaisesRegex(AssertionError, "登记"):
                self.test_every_judge_is_registered_and_has_its_rows()


class PluginCacheInvalidationTest(unittest.TestCase):
    """网关插件装、停、换密钥、登录之后，留着的旧答案一起清，只经 app/launch_models.py 的 ``on_gateway_plugins_changed``：只清
    其中一份，别处还会用旧的（密钥已经填好，菜单和辅助模型还说没就绪）。它要清的六样（``STEPS``）一样都不能少。"""

    ENTRY = "covey/app/launch_models.py::on_gateway_plugins_changed::"
    CLEARS = {"covey.core.plugin_catalog": {"invalidate_secret_cache"},
              "covey.core.plugin_gateways": {"invalidate_resolve_cache", "forget_resolved"},
              "covey.core.plugin_cache": {"changed"}, "covey.app.availability": {"invalidate_gateway_cache"},
              "covey.core.assist": {"clear"}, "covey.app.launch_models": {"prune_gone_models"}}
    STEPS = {
        "plugin_catalog.invalidate_secret_cache": 1,  # 密钥填没填的摘要。
        "plugin_gateways.invalidate_resolve_cache": 1,  # 适配器报的地址和就绪。
        "plugin_cache.changed": 1,  # 照插件文件算出来的东西。
        "availability.invalidate_gateway_cache": 1,  # 网关就绪没有，后端拒不拒。
        "assist.clear": 1,  # 辅助模型停用 15 分钟的记录。
        "launch_models.prune_gone_models": 1,  # 存着的模型目录里已经没了的模型。
    }
    STOCK = {
        # 用户改了辅助模型的设置：重新选过，停用和冷却都作废；和插件无关。
        "covey/app/assist.py::on_settings_changed::assist.clear": 1,
    }

    @classmethod
    def uses(cls, sources):
        """每处清缓存的引用，照 ``module_uses`` 的写法；launch_models.py 叫自己的 ``prune_gone_models`` 也算。"""
        kept = [(rel, source) for rel, source in sources if rel != "covey/core/plugin_gateways.py"]
        found = module_uses(kept, cls.CLEARS)
        own = [f"{rel}::{scope}::launch_models.{word}" for rel, source in kept if rel == "covey/app/launch_models.py"
               for scope, word in names_read(source, cls.CLEARS["covey.app.launch_models"]) if scope != "<module>"]
        return {**found, **counted(own)}

    @classmethod
    def direct(cls, sources):
        return {key: count for key, count in cls.uses(sources).items() if not key.startswith(cls.ENTRY)}

    @classmethod
    def steps(cls, sources):
        """唯一入口现在清哪几样。"""
        return {key.removeprefix(cls.ENTRY): count for key, count in cls.uses(sources).items() if key.startswith(cls.ENTRY)}

    def test_only_the_one_entry_clears_what_was_kept_of_a_plugins_gateways(self):
        new, stale = against(self.direct(gated_sources()), self.STOCK)
        self.assertEqual((new, stale), ({}, {}), "插件变了走 app/launch_models.py on_gateway_plugins_changed，不要只清其中一份缓存")
        self.assertEqual(self.steps(gated_sources()), self.STEPS, "少清一样，那一份就会接着用旧的；新加一样要登记进 STEPS")

    def test_a_step_taken_out_of_the_entry_is_caught(self):
        source = ("from covey.core import plugin_catalog\ndef prune_gone_models(state):\n    pass\n"
                  "def on_gateway_plugins_changed(state):\n    from covey.core import assist as assist_records\n"
                  "    plugin_catalog.invalidate_secret_cache(state)\n    assist_records.clear(state)\n    prune_gone_models(state)\n")
        every = {"plugin_catalog.invalidate_secret_cache": 1, "assist.clear": 1, "launch_models.prune_gone_models": 1}
        self.assertEqual(self.steps([("covey/app/launch_models.py", source)]), every)
        for step, line in zip(every, source.splitlines(keepends=True)[-3:]):
            with self.subTest(step=step):
                self.assertEqual(self.steps([("covey/app/launch_models.py", source.replace(line, ""))]),
                                 {name: 1 for name in every if name != step})

    def test_the_plugin_manager_and_the_supervisor_go_through_it(self):
        users = module_uses(gated_sources(), {"covey.app.launch_models": {"on_gateway_plugins_changed"}})
        self.assertLessEqual({"covey/app/plugins/manager.py", "covey/app/plugins/supervisor.py", "covey/app/unified.py"},
                             {key.split("::")[0] for key in users})

    def test_an_alias_a_new_caller_and_a_stale_listing_are_caught(self):
        sources = [
            ("covey/app/web/web_plugins.py", "from covey.core import plugin_gateways as pg\ndef save():\n    pg.invalidate_resolve_cache('x')\n"),
            ("covey/app/plugins/manager.py", "from covey.core.plugin_gateways import invalidate_resolve_cache as drop\n"
                                             "class M:\n    def f(self):\n        self.later(drop)\n"),
            ("covey/app/launch_models.py", "from covey.core import plugin_gateways\ndef on_gateway_plugins_changed():\n"
                                           "    plugin_gateways.invalidate_resolve_cache()\ndef other():\n"
                                           "    plugin_gateways.invalidate_resolve_cache()\n")]
        found = self.direct(sources)
        self.assertEqual(found, {"covey/app/web/web_plugins.py::save::plugin_gateways.invalidate_resolve_cache": 1,
                                 "covey/app/plugins/manager.py::M.f::plugin_gateways.invalidate_resolve_cache": 1,
                                 "covey/app/launch_models.py::other::plugin_gateways.invalidate_resolve_cache": 1})
        new, stale = against(found, {**found, "covey/app/gone.py::f::plugin_gateways.forget_resolved": 1})
        self.assertEqual((new, stale), ({}, {"covey/app/gone.py::f::plugin_gateways.forget_resolved": 1}))


class CatalogFingerprintTest(unittest.TestCase):
    """5 家核心 Harness 全部提供 catalog_fingerprint，CLI 型后端统一经 core/model_settings.command_fingerprint
    追踪真实命令与脚本，不再写死 binary_fingerprint(\"claude\"|\"codex\"|\"agy\")。"""

    CLI_BACKENDS = {
        "claude": "covey/backends/claude/bridge.py",
        "codex": "covey/backends/codex/bridge.py",
        "agy": "covey/backends/agy/bridge.py",
        "acp": "covey/backends/acp/bridge.py",
    }

    def test_all_core_harnesses_expose_catalog_fingerprint_and_use_command_fingerprint(self):
        for name in CORE_HARNESSES:
            _spec, backend, _store = components(name)
            self.assertTrue(callable(getattr(backend, "catalog_fingerprint", None)),
                            f"{name} 后端缺少 catalog_fingerprint")
        for name, rel in self.CLI_BACKENDS.items():
            source = read(REPO / rel)
            uses = module_uses([(rel, source)], {"covey.core.model_settings": {"binary_fingerprint", "command_fingerprint"}})
            self.assertTrue(any(k.endswith("::model_settings.command_fingerprint") for k in uses),
                            f"{rel}（{name}）应使用 core/model_settings.command_fingerprint")
            self.assertFalse(any(k.endswith("::model_settings.binary_fingerprint") for k in uses),
                             f"{rel}（{name}）不要直接调 binary_fingerprint，统一走 command_fingerprint")


class ModelOverridesContractTest(unittest.TestCase):
    """外部模型覆写模块的环境参数不得写死 isinstance(..., dict)（会拒收真实的 os.environ），
    也不得在解除步骤里留下未替换的 <状态目录> 占位符。"""

    ENV_NAMES = frozenset({"environ", "bridge_env", "manager_env", "shell_env", "mapping"})

    def test_model_overrides_accepts_mapping_and_has_no_unreplaced_state_dir_placeholder(self):
        rel = "covey/core/model_overrides.py"
        source = read(REPO / rel)
        tree = ast.parse(source, filename=rel)
        bad = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance"
                    and len(node.args) == 2 and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in self.ENV_NAMES
                    and isinstance(node.args[1], ast.Name) and node.args[1].id == "dict"):
                bad.append(f"{rel}:{node.lineno}: isinstance({node.args[0].id}, dict)")
        self.assertEqual(bad, [], "环境变量映射须用 collections.abc.Mapping，禁止用 dict 挡掉 os._Environ")
        self.assertNotIn("<状态目录>", source, "解除步骤须在 report() 内直接填真实 state_dir，不留占位符")


class PluginSpecSyncTest(unittest.TestCase):
    """Four-way plugin spec sync: auto-generated protocol doc, 11-slot spec map, all 6 templates and scripts/README."""

    @staticmethod
    def _load_script(name: str):
        spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_plugin_protocol_doc_matches_code(self):
        schema_doc = self._load_script("plugin_schema_doc")
        current = read(REPO / "docs" / "plugin-protocol.md")
        self.assertIn(schema_doc.BEGIN, current)
        self.assertIn(schema_doc.END, current)
        self.assertEqual(
            current,
            schema_doc.update_text(current),
            "docs/plugin-protocol.md 已过期，请运行：python3 -B scripts/plugin_schema_doc.py --write",
        )

    def test_plugin_spec_map_covers_all_slots_docs_guides_templates_and_validators(self):
        import dataclasses
        import json
        from covey.app.web import web_plugins
        from covey.core import channels, plugin_manifest
        from covey.service import plugin_dev

        self.assertEqual(
            plugin_manifest.CHANNEL_CAPABILITY_KEYS,
            {field.name for field in dataclasses.fields(channels.ChannelCapabilities)},
            "CHANNEL_CAPABILITY_KEYS 必须与 ChannelCapabilities 字段一一对应",
        )
        self.assertLessEqual(
            {spec[0] for spec in web_plugins.WORKBENCH_RPC_SPEC.values()},
            set(web_plugins.HOST_TO_PLUGIN_RPCS),
            "web_plugins.HOST_TO_PLUGIN_RPCS 必须覆盖全部 WORKBENCH_RPC_SPEC 方法",
        )

        spec_map = json.loads(read(REPO / "tests" / "golden" / "plugin_spec_map.json"))
        slots = spec_map.get("slots")
        self.assertIsInstance(slots, dict)
        self.assertEqual(
            set(slots),
            set(plugin_manifest.KNOWN_CONTRIBUTES_KEYS),
            "新增或删减 contributes 能力槽时必须同步更新 tests/golden/plugin_spec_map.json、docs/plugins.md 与指南",
        )

        check_links = self._load_script("check_doc_links")
        anchor_cache: dict = {}
        plugins_doc_text = read(REPO / "docs" / "plugins.md")
        for slot_name, row in sorted(slots.items()):
            with self.subTest(slot=slot_name):
                self.assertEqual(row["decision_doc"], "docs/plugins.md")
                self.assertIn(row["decision_token"], plugins_doc_text)
                guide_path_str, _, fragment = row["guide"].partition("#")
                guide_file = REPO / guide_path_str
                self.assertTrue(guide_file.is_file(), f"缺少指南文件: {guide_path_str}")
                self.assertTrue(fragment, f"{slot_name} 的指南路径必须带 #锚点")
                self.assertIn(fragment.lower(), check_links.anchors(guide_file, anchor_cache), row["guide"])

                tpl = row.get("template")
                if tpl is None:
                    self.assertTrue(str(row.get("no_template_reason") or "").strip(), f"{slot_name} 无模板时必须写明原因")
                else:
                    self.assertIn(tpl, plugin_dev.TEMPLATES)

                mod_name, _, attr_name = str(row.get("validator") or "").partition(":")
                self.assertTrue(mod_name and attr_name, f"{slot_name} 缺少 validator 入口")
                mod = importlib.import_module(mod_name)
                self.assertTrue(callable(getattr(mod, attr_name, None)), row["validator"])

    def test_all_scaffold_templates_pass_validate_isolated_tests_and_conformance(self):
        from covey.service import plugin_dev

        with tempfile.TemporaryDirectory(prefix="covey-spec-tpl-") as tmp:
            root = Path(tmp)
            for template in plugin_dev.TEMPLATES:
                pid = f"spec-{template}"
                with self.subTest(template=template):
                    created = plugin_dev.scaffold_plugin(pid, template=template, target_parent=root)
                    plugin_dir = Path(created["path"])

                    validated = plugin_dev.validate_plugin(plugin_dir)
                    self.assertTrue(validated["ok"], validated["message"])
                    self.assertEqual(validated["errors"], [], validated["message"])
                    self.assertEqual(validated["warnings"], [], validated["message"])

                    tested = plugin_dev.run_plugin_tests(plugin_dir)
                    self.assertTrue(tested["ok"], tested["message"])

                    conformance = plugin_dev.run_conformance_checks(plugin_dir)
                    self.assertTrue(conformance["ok"], conformance["message"])

    def test_scripts_readme_lists_every_script_and_no_stale_entries(self):
        readme = read(REPO / "scripts" / "README.md")
        documented = set(re.findall(r"^\|\s*`([^`]+\.(?:py|sh))`\s*\|", readme, re.M))
        actual = {p.name for p in (REPO / "scripts").iterdir() if p.is_file() and p.suffix in (".py", ".sh")}
        self.assertEqual(
            sorted(actual - documented),
            [],
            "新增脚本未登记进 scripts/README.md",
        )
        self.assertEqual(
            sorted(documented - actual),
            [],
            "scripts/README.md 存在已删除脚本的残留记录",
        )

    def test_acp_safety_parity_single_entry_and_no_hardcoded_assist_names(self):
        from covey.core import acp_agents, plugin_manifest
        self.assertEqual(
            acp_agents.VERIFIABLE,
            plugin_manifest.ACP_VERIFIABLE,
            "core/acp_agents.VERIFIABLE 与 core/plugin_manifest.ACP_VERIFIABLE 漂移",
        )
        assist_src = read(REPO / "covey" / "app" / "assist.py")
        self.assertNotRegex(
            assist_src,
            r"^NAMES\s*=\s*\{",
            "app/assist.py 不能再硬编码 Harness 标题表 NAMES，须统一读注册表或后端标题",
        )
        allowed_direct_bridge_tools = {
            "covey/app/butler_harness.py",
            "covey/app/launch_models.py",
            "covey/app/turns/tool_limits.py",
        }
        offenders = []
        for path in sorted((REPO / "covey" / "app").rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if rel in allowed_direct_bridge_tools:
                continue
            src = read(path)
            if re.search(r"backend_capabilities\([^\n]*\)\.bridge_tools", src):
                offenders.append(rel)
        self.assertEqual(
            offenders,
            [],
            "禁止在业务入口直接拷写 backend_capabilities(...).bridge_tools，须经 butler_harness.takes_tools / has_tool_capable_model 或菜单项判定",
        )

# 真出过事的入口：每个入口当时都有测试，可测试把出错的那个函数换掉了，所以一直是绿的。这里给每个入口登记走真实路径的测试
# （tests/support/real_bridge.py：只换 lark-cli、模型 CLI、网页站点这些仓外的东西）；还补不了的写明在等什么。
# 只管登记的这些测试，别的测试照常可以用替身。
REAL_ENTRIES = {
    "网页：停止本轮并换配置": (
        "test_real_entries.PageEntryTest.test_stopping_a_turn_to_switch_leaves_the_topic_with_its_lead",),
    "网页：重开负责人并换模型工具": (
        "test_real_entries.PageEntryTest.test_a_lead_opened_again_on_another_engine_keeps_its_topic",),
    "飞书：发送失败后重试": (
        "test_real_entries.PageEntryTest.test_a_recap_feishu_refused_goes_out_at_the_next_look",),
    "命令行：covey checkpoint 写和清问题卡": (
        "test_real_entries.PageEntryTest.test_the_command_that_empties_a_question_card_takes_it_away",),
    "群聊：各后端不回复时安静跳过": tuple(
        f"test_real_entries.QuietTurnTest.test_a_quiet_turn_on_{backend}" for backend in ("claude", "codex", "dsh", "agy", "an_acp_agent")),
    "网页：共创支线并回后舍弃": (
        "test_real_entries.PageEntryTest.test_a_discarded_branch_leaves_the_page",),
}
REAL_ENTRIES_DUE = {
    "网页：停止任务": "停止正在收成一个入口（app/project/topic_stop.py），等它合入再补。那次改动自己的测试换掉了把停止发给任务进程的那一步，"
                      "或者用假的 app、由测试写任务记录，都不能登记；要用 tests/support/real_bridge.py 另写一条，从网页点停止走到任务进程停下",
    "Hub：写命令": "写命令还没有进主干；新版方案定下保留哪些之后，跟着那次改动补",
}


class RealEntryTest(unittest.TestCase):
    """REAL_ENTRIES 里的测试都在，不会被跳过，说明里写了换掉的是什么；它和它用到的测试代码（夹具、基类、助手，连同这些模块导入时
    做的事）都没有把本仓的东西换掉。怎么找见 tests/support/stand_ins.py；它看不出手写的假对象被当参数传进去，这一种靠审查。"""

    # "<模块>::<所在函数>::<换掉的东西>": 有几处。名单里是今天还在的写法和它为什么可以，只减不增；同一个函数里再多一处也算新的。
    KEPT = {
        # tests/support/__init__.py 给所有测试做的：找得到本仓和扩展的测试；不往飞书传头像；网关固定成一个测试网关，不读本机装的扩展。
        "support::<module>::sys.path.insert": 1, "support::<module>::sys.path.extend": 1,
        "support::<module>::_avatars.image_key": 1,
        "support::ensure_acme_gateway::gateways.configure": 1, "support::ensure_acme_gateway::gateways.manifests": 1,
        # 同样给所有测试做的两道检查：外面包一层，里面还是调原来的函数。
        "support.form_transitions::install::state.write_private_text": 1,
        "support.form_transitions::install::store.note_change": 1,
        "support.readonly_records::install::file_cache.read_object_cached": 1,
        "support.readonly_records::install::memstore.review_items": 1,
        "support.readonly_records::install::store.JsonDirectoryStore.query": 1,
        # 启动参数和日志出口：是设置，不是函数。前一个 app/unified.py main 起真服务时也这样填。
        "support.real_bridge::RealBridge.__init__::self.runtime.cli_argv": 1,
        "support.real_bridge::RealBridge.__init__::self.runtime.log_sink": 1,
    }

    @staticmethod
    def source_of(name):
        """tests/ 里模块 ``name`` 的源码；不是 tests/ 的就是 None。"""
        path = REPO / "tests" / Path(*name.split("."))
        found = next((file for file in (path.with_suffix(".py"), path / "__init__.py") if file.is_file()), None)
        return read(found) if found else None

    def test_every_entry_has_its_test_or_says_what_it_waits_for(self):
        self.assertEqual(set(REAL_ENTRIES) & set(REAL_ENTRIES_DUE), set(), "补上测试的入口从 REAL_ENTRIES_DUE 里删掉")
        self.assertEqual([entry for entry, held in {**REAL_ENTRIES, **REAL_ENTRIES_DUE}.items() if not held], [],
                         "入口要么指到测试，要么写明在等什么")
        for entry, tests in REAL_ENTRIES.items():
            for name in tests:
                with self.subTest(entry=entry, test=name):
                    module, cls, method = name.rsplit(".", 2)
                    tree = parse(self.source_of(module) or "")
                    owner = next((node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls), None)
                    test = next((node for node in getattr(owner, "body", ()) if getattr(node, "name", "") == method), None)
                    self.assertIsNotNone(test, "登记的测试不在了：改了名就改这里，删掉之前先给这个入口另补一条")
                    self.assertIn("Replaced:", (ast.get_docstring(test) or "") + (ast.get_docstring(owner) or ""),
                                  "说明里用一句 Replaced: 写清换掉了哪些仓外的东西")

    def test_the_entries_tests_replace_nothing_of_this_repository(self):
        found = stand_ins([name for tests in REAL_ENTRIES.values() for name in tests], self.source_of)
        self.assertEqual(self.unlisted(found), [],
                         "这个入口就是因为测试换掉了出错的函数才漏掉 Bug 的：只换仓外的东西（见 tests/support/real_bridge.py）")
        self.assertEqual([f"{key}：登记 {times} 处，现在 {len(found.get(key, []))} 处" for key, times in self.KEPT.items()
                          if len(found.get(key, [])) < times], [], "这几处已经不换了：从 KEPT 里删掉，或把次数改小")

    def unlisted(self, found):
        """``found``（``stand_ins`` 的结果）里比 KEPT 多出来的，带上行号。"""
        return [f"{key}（第 {'、'.join(map(str, lines))} 行）" for key, lines in found.items() if len(lines) > self.KEPT.get(key, 0)]

    def caught(self, name, source, others=None):
        """登记的测试 ``name`` 所在模块换成 ``source`` 之后，多认出来的替换（去掉模块名和函数名）。"""
        sources = {name.rsplit(".", 2)[0]: source, **(others or {})}
        found = stand_ins([name], lambda module: sources.get(module) or self.source_of(module))
        return sorted(key.split("::", 2)[2].rpartition("（")[0] for key in self.unlisted(found))

    def with_line(self, name, line):
        """``name`` 所在模块的源码，在那条测试的开头加上 ``line``。"""
        module, cls, method = name.rsplit(".", 2)
        tree = ast.parse(self.source_of(module))  # Not support.source_cache's: this one is changed.
        owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls)
        test = next(node for node in owner.body if getattr(node, "name", "") == method)
        test.body[1:1] = ast.parse(line).body
        return ast.unparse(tree)

    def test_a_replacement_put_into_any_of_them_is_caught(self):
        for name in (name for tests in REAL_ENTRIES.values() for name in tests):
            with self.subTest(test=name):
                source = self.with_line(name, "mock.patch('covey.app.runner_ipc.forward_card_action').start()")
                self.assertEqual(self.caught(name, source), ["covey.app.runner_ipc.forward_card_action"])

    def test_each_way_of_replacing_is_caught_and_what_is_outside_is_let_be(self):
        name = next(iter(REAL_ENTRIES.values()))[0]
        for line, what in (
                ("mock.patch.object(bridge.app.web_sync, 'inbox_once').start()", ["bridge.app.web_sync.inbox_once"]),
                ("mock.patch.multiple('covey.core.home', ensure_shim=None).start()", ["covey.core.home.ensure_shim"]),
                ("mock.patch.dict('covey.core.harness.HARNESS_REGISTRY', {}).start()", ["covey.core.harness.HARNESS_REGISTRY"]),
                ("mock.patch(f'covey.app.{where}.run').start()", ["f'covey.app.{where}.run'"]),
                ("mock.patch(target=where).start()", ["where"]),
                ("put = mock.patch.object\nput(bridge.app, 'handle_event')", ["bridge.app.handle_event", "patch.object"]),
                ("from covey.app import runner_ipc as ipc\nipc.forward_card_action = print", ["ipc.forward_card_action"]),
                ("import importlib\nimportlib.import_module('covey.core.home').ensure_shim = print",
                 ["importlib.import_module('covey.core.home').ensure_shim"]),
                ("import sys\nsys.modules['covey.app.runner_ipc'] = None", ["sys.modules['covey.app.runner_ipc']"]),
                ("setattr(bridge.app, 'handle_event', print)", ["bridge.app.handle_event"]),
                ("look = bridge.app.project_loop\nlook.tick = print", ["look.tick"]),
                ("bridge.app.apps['claude'] = None", ["bridge.app.apps['claude']"]),
                ("from covey.app.project.project_loop import ProjectLoop\nclass Loop(ProjectLoop):\n    def tick(self): pass",
                 ["class Loop(covey.app.project.project_loop.ProjectLoop)"]),
                ("class Loop(bridge.app.project_loop.__class__):\n    def tick(self): pass", []),  # 看不出来的一种：基类要跑起来才知道。
                ("bridge.app.handle_event({}, mock.Mock())", ["Mock"]),
                ("from types import SimpleNamespace as Fake\nbridge.app.topics = Fake(default='claude')",
                 ["SimpleNamespace", "bridge.app.topics"]),
                ("self.skipTest('later')", ["skip"]),
                # 先存进变量、换个写法、原地改，都一样。
                ("setattr(self, 'f', mock.Mock())\nbridge.app.handle_event({}, self.f)", ["Mock"]),
                ("import builtins\nbuiltins.setattr(bridge.app, 'handle_event', print)", ["bridge.app.handle_event"]),
                ("put = setattr\nput(bridge.app, 'handle_event', print)", ["bridge.app.handle_event", "setattr"]),
                ("bridge.app.__setattr__('handle_event', print)", ["bridge.app.handle_event"]),
                ("object.__setattr__(bridge.app, 'handle_event', print)", ["bridge.app.handle_event"]),
                ("import sys\nsys.modules.update({'covey.core.home': None})", ["sys.modules.update"]),
                ("import sys\nmock.patch.object(sys, 'modules', {}).start()", ["sys.modules"]),
                ("import sys\nmock.patch.multiple(sys, modules={}).start()", ["sys.modules"]),
                ("import sys\nmock.patch.dict(sys.modules, {'covey.core.home': None}).start()", ["sys.modules"]),
                ("import sys\nsys.meta_path.insert(0, print)", ["sys.meta_path.insert"]),
                ("import sys\nsys.path.insert(0, 'elsewhere')", ["sys.path.insert"]),
                ("mock.patch('builtins.__import__').start()", ["builtins.__import__"]),
                ("mock.patch('importlib.import_module').start()", ["importlib.import_module"]),
                ("bridge.app.__dict__.update({'handle_event': print})", ["bridge.app.__dict__.update"]),
                ("dict.update(bridge.app.__dict__, handle_event=print)", ["dict.update(bridge.app.__dict__)"]),
                ("vars(bridge.app)['handle_event'] = print", ["vars(bridge.app)['handle_event']"]),
                ("d = bridge.app.__dict__\nd['handle_event'] = print", ["d['handle_event']"]),
                ("apps = bridge.app.apps\napps['claude'] = None", ["apps['claude']"]),
                ("(apps := bridge.app.apps)['claude'] = None", ["(apps := bridge.app.apps)['claude']"]),
                ("apps, other = bridge.app.apps, {}\napps |= {'claude': None}\nother['a'] = 1", ["apps"]),
                ("self.apps = bridge.app.apps\nself.apps['claude'] = None", ["self.apps['claude']"]),
                ("for app in bridge.app.apps.values():\n    app['turns'] = None", ["app['turns']"]),
                ("for app in [bridge.app]:\n    app.tick = print", ["app.tick"]),
                ("from covey.core.harness import HARNESS_REGISTRY as known\nknown.pop('claude')", ["known.pop"]),
                ("from unittest.mock import *\npatch('covey.core.home.ensure_shim').start()", ["from unittest.mock import *"]),
                ("m = mock\nm.patch('covey.core.home.ensure_shim').start()", ["covey.core.home.ensure_shim"]),
                ("getattr(mock, 'patch')('covey.core.home.ensure_shim').start()", ["covey.core.home.ensure_shim"]),
                ("make = mock.MagicMock\nbridge.app.handle_event({}, make())", ["MagicMock"]),
                ("bridge.app.handle_event({}, mock.mock_open())", ["mock_open"]),
                ("from covey.app.project.project_loop import ProjectLoop\nclass Loop(ProjectLoop): tick = lambda self: None",
                 ["class Loop(covey.app.project.project_loop.ProjectLoop)"]),
                ("from covey.app.project.project_loop import ProjectLoop\nBase = ProjectLoop\nclass Loop(Base):\n    def tick(self): pass",
                 ["class Loop(covey.app.project.project_loop.ProjectLoop)"]),
                ("from covey.app.project.project_loop import ProjectLoop\nclass Loop(PageEntryTest, ProjectLoop): pass",
                 ["class Loop(covey.app.project.project_loop.ProjectLoop)"]),
                ("from covey.app.project.project_loop import ProjectLoop\ntype('Loop', (ProjectLoop,), {'tick': print})",
                 ["class 'Loop'(covey.app.project.project_loop.ProjectLoop)"]),
                ("from unittest.case import SkipTest\nraise SkipTest('later')", ["skip"]),
                # 仓外的、测试自己的：照常可以。
                ("mock.patch('time.time', mock.Mock(return_value=1)).start()", []),
                ("import subprocess\nmock.patch.object(subprocess, 'run').start()", []),
                ("import os\nmock.patch.dict(os.environ, {'A': '1'}).start()\nos.environ['A'] = '2'\nos.environ.update(B='3')", []),
                ("setattr(self, 'a', 1)\nself.a = 2\nrows = {}\nrows['a'] = 3\nrows.update(b=4)", []),
                ("import threading\nthread = threading.Thread()\nthread.daemon = True\nsetattr(thread, 'name', 'x')", []),
                ("row = json.loads('{}')\nrow['a'] = 1\nrow.setdefault('b', []).append(2)", []),
                ("from covey.core import projects\nprojects.update(bridge.state, 'p')", []),
                ("def go(): pass\ngo.seen = True\ndef hold(value: mock.Mock): pass", []),
                ("from covey.core.harness import JobCancelled\nclass Stopped(JobCancelled):\n    \"\"\"The test's own name for it.\"\"\"", [])):
            with self.subTest(line=line):
                self.assertEqual(self.caught(name, self.with_line(name, line)), what)

    def test_a_second_one_where_one_is_listed_is_caught(self):
        name, line = next(iter(REAL_ENTRIES.values()))[0], "        self.runtime.log_sink = self.logs.append\n"
        source = self.source_of("support.real_bridge")
        self.assertEqual(source.count(line), 1)
        for again in ("        mock.patch.object(self.runtime, 'log_sink', side_effect=print).start()\n", line, line.rstrip() + "; " + line.lstrip()):
            with self.subTest(again=again.strip()):
                twice = source.replace(line, again if ";" in again else line + again)
                self.assertEqual(self.caught(name, self.source_of("test_real_entries"), {"support.real_bridge": twice}),
                                 ["self.runtime.log_sink"])

    def test_a_replacement_behind_the_test_is_caught_and_another_tests_is_not(self):
        put = "mock.patch('covey.core.home.ensure_shim').start()"
        head = "import unittest\nfrom unittest import mock\nimport support.beside as beside\nfrom support.beside import Base, put_off\n"
        beside = "import unittest\nfrom unittest import mock\nclass Base(unittest.TestCase):\n    %s\ndef put_off():\n    %s\n"
        quiet = beside % ("pass", "pass")
        for title, source, other, what in (
                ("别的测试", f"class T(Base):\n    def test_a(self): pass\n    def test_b(self): {put}", quiet, []),
                ("没用到的助手", "class T(Base):\n    def test_a(self): pass", beside % ("pass", put), []),
                ("setUp", f"class T(Base):\n    def setUp(self): {put}\n    def test_a(self): pass", quiet, None),
                ("自己的助手", f"class T(Base):\n    def go(self): {put}\n    def test_a(self): self.go()", quiet, None),
                ("装饰器", "@mock.patch('covey.core.home.ensure_shim')\nclass T(Base):\n    def test_a(self, shim): pass", quiet, None),
                ("模块导入时", f"{put}\nclass T(Base):\n    def test_a(self): pass", quiet, None),
                ("setUpModule", f"def setUpModule(): {put}\nclass T(Base):\n    def test_a(self): pass", quiet, None),
                ("预期失败", "class T(Base):\n    @unittest.expectedFailure\n    def test_a(self): pass", quiet, ["skip"]),
                ("别的测试的装饰器", "class T(Base):\n    def test_a(self): pass\n    @mock.patch('covey.core.home.ensure_shim')\n"
                 "    @unittest.skip('later')\n    def test_b(self, shim): pass", quiet, []),
                ("没调用的函数的默认值", f"class T(Base):\n    def test_a(self): pass\ndef other(shim={put}): pass", quiet, None),
                ("没调用的函数的装饰器", "class T(Base):\n    def test_a(self): pass\n@put_off()\ndef other(): pass",
                 beside % ("pass", put), None),
                ("别的类的类体", f"class T(Base):\n    def test_a(self): pass\nclass Other:\n    shim = {put}", quiet, None),
                ("子类改写的步骤", f"class T(Base):\n    def step(self): {put}\n    def test_a(self): self.go()",
                 beside % ("def go(self): self.step()\n    def step(self): pass", "pass"), None),
                ("super 里的步骤", "class T(Base):\n    def go(self): super().go()\n    def test_a(self): self.go()",
                 beside % (f"def go(self): {put}", "pass"), None),
                ("自己的别名", f"class T(Base):\n    def go(self): {put}\n    def test_a(self):\n        case = self\n        case.go()", quiet, None),
                ("基类的别名", "Other = Base\nclass T(Other):\n    def test_a(self): pass", beside % (f"def setUp(self): {put}", "pass"), None),
                ("转手的 mock", "from support.beside import mock as m\nclass T(Base):\n    def test_a(self): m.patch('covey.core.home.ensure_shim')",
                 quiet, None),
                ("基类的 setUp", "class T(Base):\n    def test_a(self): pass", beside % (f"def setUp(self): {put}", "pass"), None),
                ("基类里的测试", "class T(Base): pass", beside % (f"def test_a(self): {put}", "pass"), None),
                ("公共助手", "class T(Base):\n    def test_a(self): beside.put_off()", beside % ("pass", put), None),
                ("当值传走的助手", "class T(Base):\n    def test_a(self): self.addCleanup(put_off)", beside % ("pass", put), None),
                ("公共模块导入时", "class T(Base):\n    def test_a(self): pass", quiet + put, None)):
            with self.subTest(title):
                found = self.caught("made_up.T.test_a", head + source, {"support.beside": other})
                self.assertEqual(found, ["covey.core.home.ensure_shim"] if what is None else what)
        with self.assertRaises(KeyError):
            self.caught("made_up.T.test_gone", head + "class T(Base): pass", {"support.beside": quiet})

    def test_a_module_in_a_folder_is_followed(self):
        """登记的测试在子目录里、公共代码在包里，相对导入也认得出。"""
        put = "mock.patch('covey.core.home.ensure_shim').start()"
        test = "import unittest\nfrom folder.inner import go\nclass T(unittest.TestCase):\n    def test_a(self): go()"
        others = {"folder.__init__": "", "folder": "", "folder.inner.__init__": "from .deep import go", "folder.inner": "from .deep import go",
                  "folder.inner.deep": "from ..far import go", "folder.far": f"from unittest import mock\ndef go(): {put}"}
        self.assertEqual(self.caught("folder.test_made_up.T.test_a", test, others), ["covey.core.home.ensure_shim"])


class HandoffGateSingleSourceTest(unittest.TestCase):
    """跨角色检查点权限单一入口与轮后硬检防漂移检查：
    1. collab_flow._after_runner 不再硬编码 (LEGACY, OWNER)，统一经 from_checkpoint / direct 判定；
    2. check_checkpoint_fields 只定义在 core/handoff_gate.py，并由 checkpoint_cli 与 handoff_bounce 共同调用；
    3. provenance.retried 与 butler_asks.owner_answer 统一委托给 core/handoff_gate.py；
    4. core/handoff_gate.py 与 app/turns/handoff_bounce.py 绝不读取 tool_trace（只核对磁盘结构化记录）。
    """

    def test_collab_flow_after_runner_uses_from_checkpoint_without_hardcoded_kind_whitelist(self):
        source = read(PACKAGE / "app" / "collab" / "collab_flow.py")
        method = next(
            node for node in walk(parse(source))
            if isinstance(node, ast.FunctionDef) and node.name == "_after_runner"
        )
        body = ast.get_source_segment(source, method) or ""
        self.assertIn("from_checkpoint", body)
        self.assertNotIn("turn_source.LEGACY", body)
        self.assertNotIn("turn_source.OWNER", body)

    def test_checkpoint_permission_core_is_single_source_and_shared(self):
        defs = [
            str(path.relative_to(PACKAGE))
            for path in sorted(PACKAGE.rglob("*.py"))
            for node in walk(parse(read(path)))
            if isinstance(node, ast.FunctionDef) and node.name == "check_checkpoint_fields"
        ]
        self.assertEqual(defs, ["core/handoff_gate.py"])
        users = module_uses(gated_sources(), {"covey.core.handoff_gate": {"check_checkpoint_fields", "check_checkpoint_bounce"}})
        self.assertLessEqual(
            {"covey/core/checkpoint_cli.py", "covey/app/turns/handoff_bounce.py"},
            {key.split("::")[0] for key in users},
        )
        delegates = module_uses(gated_sources(), {"covey.core.handoff_gate": {"is_retried", "owner_answer"}})
        self.assertLessEqual(
            {"covey/app/questions/provenance.py", "covey/app/butler/butler_asks.py"},
            {key.split("::")[0] for key in delegates},
        )

    def test_handoff_gate_and_bounce_never_read_tool_trace(self):
        for rel in ("core/handoff_gate.py", "app/turns/handoff_bounce.py"):
            tree = parse(read(PACKAGE / rel))
            hits = [
                node.lineno for node in walk(tree)
                if (isinstance(node, ast.Name) and node.id == "tool_trace")
                or (isinstance(node, ast.Attribute) and node.attr == "tool_trace")
                or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                    and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == "tool_trace")
            ]
            self.assertEqual(hits, [], f"{rel} 不得读取 tool_trace，必须只核对磁盘结构化记录")

    def test_agent_chat_scope_uses_shared_spaces_helper_not_single_owner_chat(self):
        gate_source = read(PACKAGE / "core" / "handoff_gate.py")
        self.assertNotIn("memory_words", gate_source)
        self.assertNotIn("owner_chat(", gate_source)
        shared = module_uses(gated_sources(), {"covey.core.spaces": {"is_agent_chat"}})
        self.assertLessEqual(
            {"covey/app/access.py", "covey/core/handoff_gate.py"},
            {key.split("::")[0] for key in shared},
        )


class HiddenBranchSingleSourceTest(unittest.TestCase):
    """名单里收不收一个支线话题，只由 core/topics.py 的 is_branch_hidden 判：一次读 topic.json 同时看舍弃和静默。同一个函数里先后调
    is_branch_discarded 和 is_branch_quiet，就是把这条判定又抄了一份，状态库模式下还多一次服务调用。"""

    @staticmethod
    def pairs(sources):
        """既用 is_branch_discarded 又用 is_branch_quiet 的函数："<文件>::<最外层函数或类里的方法>"。"""
        asked = {}
        for key in module_uses(sources, {"covey.core.topics": {"is_branch_discarded", "is_branch_quiet"}}):
            rel, scope, name = key.split("::")
            if scope != "<module>" and rel != "covey/core/topics.py":
                asked.setdefault(f"{rel}::{scope}", set()).add(name)
        return sorted(scope for scope, names in asked.items() if len(names) == 2)

    def test_no_function_asks_both_itself(self):
        self.assertEqual(self.pairs(gated_sources()), [], "改用 covey.core.topics 的 is_branch_hidden(state, topic, include_quiet=…)")

    def test_the_scan_finds_a_copy(self):
        bad = textwrap.dedent('''
            from covey.core import topics
            from covey.core.topics import is_branch_discarded as gone
            class Board:
                def rows(self, state, rows):
                    return [row for row in rows if not gone(state, row) and not topics.is_branch_quiet(state, row)]
            def one(state, topic):
                return gone(state, topic)
        ''')
        self.assertEqual(self.pairs([("covey/core/x.py", bad)]), ["covey/core/x.py::Board.rows"])


class HandedWordsKeptTest(unittest.TestCase):
    """每一处把用户原话转给别的会话的消息（QUOTING 里的几个函数）都给出 ``keep``：原话超过 4,000 字时存在接收方的附件目录里
    （core/attachments.py ``quoted_or_kept``）。漏给就整段塞进消息；另写一处存原话或核对路径的，也在这里拦下。"""

    QUOTING = frozenset({"handoff_prompt", "lead_prompt", "butler_prompt", "quote_block", "quoted_or_kept"})

    @classmethod
    def calls_without_keep(cls, sources):
        found = []
        for rel, source in sources:
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.Call):
                    continue
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                places = {"quote_block": 2, "quoted_or_kept": 3}.get(name)
                if name in cls.QUOTING and not any(word.arg == "keep" for word in node.keywords) and not (places and len(node.args) >= places):
                    found.append(f"{rel}:{node.lineno} {name}")
        return found

    def test_every_hand_on_says_where_long_words_are_kept(self):
        sources = [(rel, source) for rel, source in gated_sources() if rel.startswith("covey/")]
        self.assertEqual(self.calls_without_keep(sources), [], "传 keep=(状态目录, 接收方话题, 消息键)")
        called = {word for _, source in sources for word in self.QUOTING if f"{word}(" in source}
        self.assertEqual(called, self.QUOTING)  # 改了名字，这里也要跟着改。
        named = sorted(rel for rel, source in sources if "原话全文附件" in source or 'original-{' in source)
        self.assertEqual(named, ["covey/core/attachments.py"])

    def test_the_scan_finds_a_call_that_leaves_it_out(self):
        bad = "h.handoff_prompt('start', owner=o)\nquote_block(o)\nquote_block(o, place)\nbutler_prompt(t, l, w, keep=place)\n"
        self.assertEqual(self.calls_without_keep([("covey/x.py", bad)]), ["covey/x.py:1 handoff_prompt", "covey/x.py:2 quote_block"])


class PageDbIsolationTest(unittest.TestCase):
    """Any business decision must read authoritative files, never the host-local page DB: only ``hub/``,
    ``core/page_copy.py``, ``app/web/page_inbox.py``, ``service/state_host.py``, ``service/manager.py`` and
    ``state/place.py`` may reference ``page_state_dir`` or ``page_socket_path``."""

    SYMBOLS = frozenset({"page_state_dir", "page_socket_path"})
    ALLOWED_EXACT = frozenset({
        "core/page_copy.py",
        "app/web/page_inbox.py",
        "service/state_host.py",
        "service/manager.py",
        "state/place.py",
    })

    @classmethod
    def _references(cls, source: str) -> list[tuple[int, str]]:
        found: list[tuple[int, str]] = []
        for node in walk(parse(source)):
            if isinstance(node, ast.Name) and node.id in cls.SYMBOLS:
                found.append((node.lineno, node.id))
            elif isinstance(node, ast.Attribute) and node.attr in cls.SYMBOLS:
                found.append((node.lineno, node.attr))
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in cls.SYMBOLS:
                        found.append((node.lineno, alias.name))
        return found

    @classmethod
    def _allowed(cls, rel: str) -> bool:
        return rel in cls.ALLOWED_EXACT or rel.startswith("hub/")

    def test_only_allowlisted_modules_reference_page_db_paths(self):
        offenders: list[str] = []
        for path in sorted(PACKAGE.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(PACKAGE).as_posix()
            if self._allowed(rel):
                continue
            for lineno, sym in self._references(read(path)):
                offenders.append(f"covey/{rel}:{lineno} {sym}")
        self.assertEqual(
            offenders,
            [],
            "业务代码禁止直接引用页面库地址（page_state_dir / page_socket_path）；仅允许 hub/、"
            "core/page_copy.py、app/web/page_inbox.py、service/state_host.py、service/manager.py 与 state/place.py",
        )

    def test_scanner_catches_all_page_db_reference_forms(self):
        sample = textwrap.dedent("""\
            from covey.state.place import page_state_dir
            from covey.state import place
            def f(s):
                return place.page_socket_path(s), page_state_dir(s)
            """)
        hits = self._references(sample)
        self.assertEqual(sorted(sym for _, sym in hits), ["page_socket_path", "page_state_dir", "page_state_dir"])


class RunnerInboxTest(unittest.TestCase):
    """A task runner is told through core/run_dir.py ``write_inbox`` / ``signal_stop`` alone: the Bridge and covey-hub both
    go through there, and an entry that wrote or signalled its own way bypassed capability checks or wakes."""

    HOME = "core/run_dir.py"

    @staticmethod
    def _own_ways(source: str) -> list[str]:
        found = []
        for node in walk(parse(source)):
            if any(sig in (getattr(node, "id", ""), getattr(node, "attr", "")) for sig in ("SIGUSR1", "SIGUSR2")):
                found.append(f"{node.lineno} signals a runner")
            elif isinstance(node, ast.Call) and (getattr(node.func, "id", "") or getattr(node.func, "attr", "")) in ("post", "write_json"):
                if any("INBOX" in (getattr(part, "id", ""), getattr(part, "attr", "")) for arg in node.args for part in ast.walk(arg)):
                    found.append(f"{node.lineno} writes an inbox")
            elif isinstance(node, ast.Dict) and any(
                    isinstance(key, ast.Constant) and key.value == "kind" and isinstance(value, ast.Constant) and value.value == "card_event"
                    for key, value in zip(node.keys, node.values)):
                found.append(f"{node.lineno} makes a click's message")
        return found

    def test_a_runners_inbox_is_written_in_one_place(self):
        found = {path.relative_to(PACKAGE).as_posix(): ways for path in sorted(PACKAGE.rglob("*.py"))
                 if (ways := self._own_ways(read(path)))}
        self.assertEqual(sorted(found), [self.HOME], f"任务进程的收件与信号只从 {self.HOME} 发：{found}")

    def test_the_scan_finds_each_own_way(self):
        sample = """\
            os.kill(pid, signal.SIGUSR1)
            run_dir.post(directory / run_dir.INBOX, {})
            write(directory, {"kind": "card_event", "event": click})
            post(directory / REQUESTS, {"kind": "steer"})
            os.kill(pid, signal.SIGUSR2)
            """
        self.assertEqual([each.split(" ", 1)[0] for each in sorted(self._own_ways(textwrap.dedent(sample)))], ["1", "2", "3", "5"])


class ModuleNamesTest(unittest.TestCase):
    """``module.name`` in the package is a name that module has: ``runner_ipc.send_inbox``, which never was, raised only when the owner
    stopped a turn that ran in a task runner."""

    @staticmethod
    def _missing(source: str, has) -> list[str]:
        """What ``source`` asks of the package's modules it imports by name that ``has(<their file>)`` lacks. A name the source also
        assigns or takes as an argument is left out: what it is there is not known here."""
        modules, own = {}, set()
        for node in walk(parse(source)):
            if isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").split(".")[0] == "covey":
                for alias in node.names:
                    path = REPO / node.module.replace(".", "/") / f"{alias.name}.py"
                    if path.is_file():
                        modules.setdefault(alias.asname or alias.name, set()).add(path)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                own.add(node.id)
            elif isinstance(node, ast.arg):
                own.add(node.arg)
        return [f"{node.lineno} {node.value.id}.{node.attr}" for node in walk(parse(source))
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules.keys() - own
                and not node.attr.startswith("__") and not any(node.attr in has(path) for path in modules[node.value.id])]

    def test_every_name_asked_of_a_module_is_there(self):
        known: dict[Path, set] = {}

        def has(path) -> set:
            if path not in known:
                names = known[path] = set()
                for node in walk(parse(read(path))):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        names.add(node.name)
                    elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                        names.add(node.id)
                    elif isinstance(node, (ast.Import, ast.ImportFrom)):
                        names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
            return known[path]

        found = {path.relative_to(PACKAGE).as_posix(): missing for path in sorted(PACKAGE.rglob("*.py"))
                 if (missing := self._missing(read(path), has))}
        self.assertEqual(found, {}, "模块里没有这个名字，跑到这一行才会报 AttributeError")

    def test_a_name_that_is_not_there_is_found_and_a_shadowed_one_is_left_out(self):
        source = "from covey.core import run_dir, jobs\nrun_dir.gone()\nrun_dir.post()\ndef f(jobs):\n    jobs.gone()\n"
        self.assertEqual(self._missing(source, lambda path: {"post"}), ["2 run_dir.gone"])


class BackendDefaultModelTest(unittest.TestCase):
    """Every core Harness backend must avoid hardcoded versioned or gateway-specific default model IDs."""

    ALLOWED_DEFAULTS = {
        "claude": frozenset({"", "opus"}),
    }

    def test_no_core_backend_hardcodes_versioned_or_gateway_default_model(self):
        import argparse
        from covey.app.harnesses import components
        from covey.core.roster import NAMES

        bad: list[str] = []
        for name in NAMES:
            _spec, backend, _store = components(name)
            parser = argparse.ArgumentParser()
            backend.add_cli_args(parser)
            cfg = backend.build_config(parser.parse_args([]))
            allowed = self.ALLOWED_DEFAULTS.get(name, frozenset({""}))
            if cfg.model not in allowed:
                bad.append(f"{name}: default model={cfg.model!r} (allowed: {sorted(allowed)})")
        self.assertEqual(
            bad,
            [],
            "后端默认 --model 禁止硬编码具体版本号或网关模型 ID（易在网关目录刷新出历史 ID 时劫持默认话题）；"
            "请使用空字符串交由目录首项，或仅对 Claude 使用稳定档位别名 opus",
        )


class StopFastPathTest(unittest.TestCase):
    """Lock down zero-disk direct stop in runner_ipc, async-signal-safe SIGUSR2 registration, cancel_event/hard_stop
    ordering in TaskControls (including outer stop_action/dispatch_stop), and single stop_click alias entry."""

    FORBIDDEN_DIRECT_STOP_CALLS = frozenset({
        "handle_card_action_event",
        "route_or_refuse",
        "configured_context",
        "context_for_topic",
        "read_topic",
        "load_topic",
        "read_object_cached",
        "read_object",
        "read_json",
        "message_topic",
        "has_topic_message",
        "topic_feishu_deliverable",
        "on_owner_engage",
    })
    FORBIDDEN_PRE_CANCEL_TAILS = frozenset({
        "record_job_state",
        "topic_feishu_deliverable",
        "read_topic",
        "load_topic",
        "upsert_job_record",
        "on_owner_engage",
    })
    FORBIDDEN_OUTER_STOP_TAILS = frozenset({
        "read_topic",
        "load_topic",
        "read_object_cached",
        "read_object",
        "read_json",
        "topic_feishu_deliverable",
        "on_owner_engage",
    })
    ALLOWED_JOB_STOP_DICT_HOMES = frozenset({
        "core/jobs.py",
        "core/task_stop.py",
        "cards/source_note.py",
        "app/binding_switch.py",
        "app/butler/butler_tracks.py",
        "app/proxy/proxy.py",
        "app/turns/silent_switch.py",
        "app/web/web_ops.py",
    })

    @staticmethod
    def _find_func(tree: ast.AST, name: str, *, cls: str | None = None) -> ast.FunctionDef:
        if cls is None:
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == name:
                    return node
        else:
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == cls:
                    for item in node.body:
                        if isinstance(item, ast.FunctionDef) and item.name == name:
                            return item
        raise AssertionError(f"missing {cls + '.' if cls else ''}{name}")

    @staticmethod
    def _calls_in(node: ast.AST) -> list[str]:
        found = []
        for part in ast.walk(node):
            if isinstance(part, ast.Call):
                if isinstance(part.func, ast.Attribute):
                    owner = ast.unparse(part.func.value)
                    found.append(f"{owner}.{part.func.attr}")
                elif isinstance(part.func, ast.Name):
                    found.append(part.func.id)
        return found

    @classmethod
    def _calls_transitive(cls, tree: ast.Module, root_name: str) -> list[tuple[str, str]]:
        funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        visited: set[str] = set()
        found: list[tuple[str, str]] = []
        stack = [root_name]
        while stack:
            current = stack.pop()
            if current in visited or current not in funcs:
                continue
            visited.add(current)
            for call in cls._calls_in(funcs[current]):
                found.append((current, call))
                if "." not in call and call in funcs and call not in visited:
                    stack.append(call)
        return found

    @classmethod
    def _check_take_inbox_source(cls, source: str) -> list[str]:
        tree = parse(source)
        fn = cls._find_func(tree, "take_inbox")
        issues: list[str] = []

        # 1. STOP_KINDS must declare both JOB_STOP_ACTION_KIND and DISPATCH_STOP_KIND.
        stop_kinds_node = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "STOP_KINDS":
                        stop_kinds_node = node.value
        if stop_kinds_node is None:
            issues.append("runner_ipc missing module-level STOP_KINDS")
        else:
            names = {n.id for n in ast.walk(stop_kinds_node) if isinstance(n, ast.Name)}
            for required in ("JOB_STOP_ACTION_KIND", "DISPATCH_STOP_KIND"):
                if required not in names:
                    issues.append(f"STOP_KINDS missing {required}")

        # 2. accept_wake must register only a pure no-op lambda for STOP_SIGNAL (never locks/Events/logging).
        accept_fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "accept_wake"), None)
        if accept_fn is not None:
            stop_sig_calls = [
                n for n in ast.walk(accept_fn)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "signal"
                and len(n.args) >= 2
                and isinstance(n.args[0], ast.Name)
                and n.args[0].id == "STOP_SIGNAL"
            ]
            for sig_call in stop_sig_calls:
                handler = sig_call.args[1]
                # Allow restoring previous_stop in except, otherwise require `lambda *_: None`.
                if isinstance(handler, ast.Name) and handler.id == "previous_stop":
                    continue
                if not (isinstance(handler, ast.Lambda) and isinstance(handler.body, ast.Constant) and handler.body.value is None):
                    issues.append(f"accept_wake STOP_SIGNAL handler must be a pure no-op lambda (got {ast.unparse(handler)})")

        # 3. take_inbox card_event branch separates STOP_KINDS -> _take_stop_click before generic routing.
        card_if = None
        for node in ast.walk(fn):
            if isinstance(node, ast.If) and "card_event" in ast.unparse(node.test):
                card_if = node
                break
        if card_if is None:
            return issues + ["take_inbox missing card_event branch"]
        stop_branch = next(
            (stmt for stmt in card_if.body if isinstance(stmt, ast.If) and "STOP_KINDS" in ast.unparse(stmt.test)),
            None,
        )
        if stop_branch is None:
            issues.append("take_inbox card_event does not separate STOP_KINDS before gateway.handle_card_action_event")
            return issues
        stop_body_calls = cls._calls_in(ast.Module(body=stop_branch.body, type_ignores=[]))
        if "_take_stop_click" not in stop_body_calls:
            issues.append("take_inbox STOP_KINDS branch must call _take_stop_click")
        if any(call.endswith(".handle_card_action_event") for call in stop_body_calls):
            issues.append("take_inbox STOP_KINDS branch must not call handle_card_action_event")
        stop_idx = card_if.body.index(stop_branch)
        for after in card_if.body[stop_idx + 1:]:
            if any(call.endswith(".handle_card_action_event") for call in cls._calls_in(after)):
                issues.append("take_inbox calls handle_card_action_event after STOP_KINDS branch (stop click could fall through)")

        # 4. _take_stop_click and all same-module helpers it calls must never touch disk/topic/custody/routing.
        if any(isinstance(n, ast.FunctionDef) and n.name == "_take_stop_click" for n in tree.body):
            for owner_fn, call in cls._calls_transitive(tree, "_take_stop_click"):
                tail = call.rsplit(".", 1)[-1]
                if tail in cls.FORBIDDEN_DIRECT_STOP_CALLS:
                    issues.append(f"{owner_fn} must not call {tail}")
        else:
            issues.append("missing _take_stop_click helper")
        return issues

    @classmethod
    def _is_early_return_guard(cls, stmt: ast.stmt) -> bool:
        return (
            isinstance(stmt, ast.If)
            and bool(stmt.body)
            and isinstance(stmt.body[-1], ast.Return)
            and not stmt.orelse
        )

    @classmethod
    def _forbidden_before_cancel_call(cls, call: str) -> bool:
        if call.startswith("self.cards.") or call.startswith("self.messenger.") or call == "pool_rules.stay":
            return True
        return call.rsplit(".", 1)[-1] in cls.FORBIDDEN_PRE_CANCEL_TAILS

    @classmethod
    def _check_cancel_order_source(cls, source: str) -> list[str]:
        tree = parse(source)
        fn = cls._find_func(tree, "cancel_reply_job_from_card", cls="TaskControls")
        issues: list[str] = []
        cancel_idx = None
        hard_idx = None
        for idx, stmt in enumerate(fn.body):
            calls = cls._calls_in(stmt)
            if cancel_idx is None and any(c.endswith("cancel_event.set") for c in calls):
                cancel_idx = idx
            if hard_idx is None and any(c == "hard_stop_later" or c.endswith(".hard_stop_later") for c in calls):
                hard_idx = idx
        if cancel_idx is None:
            return ["cancel_reply_job_from_card missing cancel_event.set()"]
        if hard_idx is None or hard_idx < cancel_idx:
            issues.append("hard_stop_later must follow cancel_event.set()")
            return issues

        for stmt in fn.body[:cancel_idx]:
            if isinstance(stmt, ast.If) and not stmt.orelse and stmt.body:
                test_src = ast.unparse(stmt.test)
                if cls._is_early_return_guard(stmt) and any(
                    token in test_src for token in ("job is None", '"silence"', "'silence'")
                ):
                    continue
                if "ended_in_runner" in test_src and ast.unparse(stmt.body[-1]) == "job = None":
                    continue
            for call in cls._calls_in(stmt):
                if cls._forbidden_before_cancel_call(call):
                    issues.append(f"line {stmt.lineno}: {call} runs before cancel_event.set()")
        for stmt in fn.body[cancel_idx:hard_idx]:
            for call in cls._calls_in(stmt):
                if cls._forbidden_before_cancel_call(call):
                    issues.append(f"line {stmt.lineno}: {call} runs before hard_stop_later()")

        # Outer stop_action and dispatch_stop must also do no disk/card/messenger/custody I/O before cancel_reply_job_from_card.
        cls_node = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TaskControls"), None)
        if cls_node is not None:
            methods = {item.name: item for item in cls_node.body if isinstance(item, ast.FunctionDef)}
            for outer_name in ("stop_action", "dispatch_stop"):
                outer = methods.get(outer_name)
                if outer is None:
                    continue
                cancel_call_idx = next(
                    (i for i, st in enumerate(outer.body)
                     if any(c.endswith(".cancel_reply_job_from_card") for c in cls._calls_in(st))),
                    None,
                )
                if cancel_call_idx is None:
                    continue
                for stmt in outer.body[:cancel_call_idx]:
                    for call in cls._calls_in(stmt):
                        tail = call.rsplit(".", 1)[-1]
                        if call.startswith("self.cards.") or call.startswith("self.messenger.") or tail in cls.FORBIDDEN_OUTER_STOP_TAILS:
                            issues.append(f"{outer_name} line {stmt.lineno}: {call} runs before cancel_reply_job_from_card()")
        return issues

    def test_runner_inbox_stop_clicks_bypass_generic_card_routing(self):
        issues = self._check_take_inbox_source(read(PACKAGE / "app" / "runner_ipc.py"))
        self.assertEqual(issues, [], f"任务进程收件处理停止点击必须走内存直停、不得落入通用卡片路由：{issues}")

        bad_fallthrough = textwrap.dedent("""\
            STOP_KINDS = (JOB_STOP_ACTION_KIND, DISPATCH_STOP_KIND)
            def take_inbox(gateway, app, job, ctx, directory):
                for payload in take(directory):
                    if payload.get("kind") == "card_event":
                        gateway.handle_card_action_event(payload["event"], ctx)
            """)
        bad_missing_kind = textwrap.dedent("""\
            STOP_KINDS = (JOB_STOP_ACTION_KIND,)
            def _take_stop_click(gateway, app, job, job_ctx, event, raw):
                pass
            def take_inbox(gateway, app, job, ctx, directory):
                for payload in take(directory):
                    if payload.get("kind") == "card_event":
                        if raw.get("kind") in STOP_KINDS:
                            _take_stop_click(gateway, app, job, job_ctx, event, raw)
                        else:
                            gateway.handle_card_action_event(event, ctx)
            """)
        bad_indirect_helper = textwrap.dedent("""\
            STOP_KINDS = (JOB_STOP_ACTION_KIND, DISPATCH_STOP_KIND)
            def _sneaky_read(path):
                return read_object_cached(path)
            def _take_stop_click(gateway, app, job, job_ctx, event, raw):
                _sneaky_read(job_ctx.state_dir)
            def take_inbox(gateway, app, job, ctx, directory):
                for payload in take(directory):
                    if payload.get("kind") == "card_event":
                        if raw.get("kind") in STOP_KINDS:
                            _take_stop_click(gateway, app, job, job_ctx, event, raw)
                        else:
                            gateway.handle_card_action_event(event, ctx)
            """)
        bad_signal_handler = textwrap.dedent("""\
            STOP_KINDS = (JOB_STOP_ACTION_KIND, DISPATCH_STOP_KIND)
            def accept_wake(directory, stop_signal=False):
                signal.signal(STOP_SIGNAL, lambda *_: event.set())
            def _take_stop_click(gateway, app, job, job_ctx, event, raw):
                pass
            def take_inbox(gateway, app, job, ctx, directory):
                for payload in take(directory):
                    if payload.get("kind") == "card_event":
                        if raw.get("kind") in STOP_KINDS:
                            _take_stop_click(gateway, app, job, job_ctx, event, raw)
                        else:
                            gateway.handle_card_action_event(event, ctx)
            """)
        for sample in (bad_fallthrough, bad_missing_kind, bad_indirect_helper, bad_signal_handler):
            self.assertTrue(self._check_take_inbox_source(sample))

    def test_cancel_reply_job_from_card_sets_cancel_and_arms_hard_stop_before_io(self):
        issues = self._check_cancel_order_source(read(PACKAGE / "app" / "clicks" / "task_controls.py"))
        self.assertEqual(issues, [], f"cancel_reply_job_from_card 必须先置位 cancel_event 并挂 hard_stop_later：{issues}")

        bad_deliverable = textwrap.dedent("""\
            class TaskControls:
                def cancel_reply_job_from_card(self, ctx, action, chat_id, message_id):
                    feishu_ok = topic_feishu_deliverable(None, ctx.state_dir, chat_id, job.topic_id)
                    with job.execution_lock:
                        job.cancel_event.set()
                    hard_stop_later(job, self.runtime.log)
            """)
        bad_card = textwrap.dedent("""\
            class TaskControls:
                def cancel_reply_job_from_card(self, ctx, action, chat_id, message_id):
                    self.cards.leave_streaming(ctx, job)
                    with job.execution_lock:
                        job.cancel_event.set()
                    hard_stop_later(job, self.runtime.log)
            """)
        bad_record = textwrap.dedent("""\
            class TaskControls:
                def cancel_reply_job_from_card(self, ctx, action, chat_id, message_id):
                    with job.execution_lock:
                        job.cancel_event.set()
                    self.record_job_state(ctx, job, "cancel_requested", "")
                    hard_stop_later(job, self.runtime.log)
            """)
        bad_messenger = textwrap.dedent("""\
            class TaskControls:
                def cancel_reply_job_from_card(self, ctx, action, chat_id, message_id):
                    self.messenger.reply(ctx, chat_id, "hi", "k")
                    with job.execution_lock:
                        job.cancel_event.set()
                    hard_stop_later(job, self.runtime.log)
            """)
        bad_stay = textwrap.dedent("""\
            class TaskControls:
                def cancel_reply_job_from_card(self, ctx, action, chat_id, message_id):
                    with job.execution_lock:
                        job.cancel_event.set()
                    pool_rules.stay(ctx.state_dir, "k")
                    hard_stop_later(job, self.runtime.log)
            """)
        bad_outer_custody = textwrap.dedent("""\
            class TaskControls:
                def stop_action(self, ctx, event):
                    custody.on_owner_engage(ctx.state_dir, ctx.topic_id, "c", "owner_spoke")
                    self.cancel_reply_job_from_card(ctx, {}, "c", "m")
                def cancel_reply_job_from_card(self, ctx, action, chat_id, message_id):
                    with job.execution_lock:
                        job.cancel_event.set()
                    hard_stop_later(job, self.runtime.log)
            """)
        for sample in (bad_deliverable, bad_card, bad_record, bad_messenger, bad_stay, bad_outer_custody):
            self.assertTrue(self._check_cancel_order_source(sample))

    def test_stop_click_is_single_entry_and_uses_remember_topic_message(self):
        # 1. core/task_stop.py:stop_click must use remember_topic_message and never move_topic_message.
        ts_source = read(PACKAGE / "core" / "task_stop.py")
        stop_click_fn = self._find_func(parse(ts_source), "stop_click")
        calls = self._calls_in(stop_click_fn)
        self.assertIn("remember_topic_message", calls)
        self.assertNotIn("move_topic_message", calls)

        # 2. Only core/task_stop.py defines or uses the STOP_ALIAS prefix "project-stop-".
        alias_homes = [
            path.relative_to(PACKAGE).as_posix()
            for path in sorted(PACKAGE.rglob("*.py"))
            if any(
                isinstance(node, ast.Constant) and node.value == "project-stop-"
                for node in ast.walk(parse(read(path)))
            )
        ]
        self.assertEqual(alias_homes, ["core/task_stop.py"], "停止点击别名只在 core/task_stop.py:stop_click 一处构造")

        # 3. Full-repo scan of JOB_STOP_ACTION_KIND / "bridge_job_stop" dict construction sites:
        # keep the allowlist tight so no new caller invents a parallel synthetic stop alias with move_topic_message.
        def _is_job_stop_dict(node: ast.Dict) -> bool:
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "kind":
                    if (isinstance(value, ast.Name) and value.id == "JOB_STOP_ACTION_KIND") or (
                        isinstance(value, ast.Constant) and value.value == "bridge_job_stop"
                    ):
                        return True
            return False

        dict_homes: set[str] = set()
        for path in sorted(PACKAGE.rglob("*.py")):
            rel = path.relative_to(PACKAGE).as_posix()
            tree = parse(read(path))
            if any(isinstance(node, ast.Dict) and _is_job_stop_dict(node) for node in ast.walk(tree)):
                dict_homes.add(rel)
        self.assertEqual(
            dict_homes,
            set(self.ALLOWED_JOB_STOP_DICT_HOMES),
            f"构造 JOB_STOP_ACTION_KIND 点击字典的位置只能是登记白名单：{sorted(dict_homes)}",
        )

        # 4. Every synthetic stop entry continues to call core/task_stop.py:stop_click.
        expected_callers = (
            (PACKAGE / "core" / "task_stop.py", "stop_runner", None),
            (PACKAGE / "app" / "project" / "project_clicks.py", "stop_task", None),
            (PACKAGE / "app" / "clicks" / "task_controls.py", "stop_auto_continuation", "TaskControls"),
        )
        for path, fn_name, cls_name in expected_callers:
            fn = self._find_func(parse(read(path)), fn_name, cls=cls_name)
            self.assertTrue(
                any(c == "stop_click" or c.endswith(".stop_click") for c in self._calls_in(fn)),
                f"{path.relative_to(PACKAGE).as_posix()}:{fn_name} 必须复用 core/task_stop.py:stop_click",
            )
