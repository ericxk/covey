"""The doctor's checks of how a machine's deployments are set up (service/doctor_baseline.py, T1202): agy's 中途汇报 rule and
nudge hook in the service's HOME, how far a bot is behind with its daily automatic upgrade, and the bots of one root or data home
in each other's way; each read only, said and never degrading, and absent where it has nothing to say: in the JSON report, the
terminal's summary (service/doctor_words.py)."""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import exec_tempdir
from covey.core import upgrader
from covey.core.process import service_key
from covey.service import doctor, doctor_baseline, doctor_words
from covey.service.doctor_baseline import agy_baseline, instances, release_of, script_of, upgrade_row

NOW = 1_796_200_000.0
RULE = "## 中途汇报：不要长时间闷头调用工具\n每次一两句。\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.config = self.home / ".gemini" / "config"

    def hooks(self, data):
        self.config.mkdir(parents=True, exist_ok=True)
        (self.config / "hooks.json").write_text(data if isinstance(data, str) else json.dumps(data))

    def rule(self, text=RULE, where="config"):
        folder = self.config if where == "config" else self.home / ".gemini"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "GEMINI.md").write_text(text)

    def script(self):
        path = self.config / "hooks" / "nudge.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("print('{}')\n")
        return path


def hook(command, **spec):
    return {"enabled": True, "PreInvocation": [{"type": "command", "timeout": 5, "command": command}], **spec}


class AgyBaselineTests(Case):
    def test_nothing_set_up_says_both_with_the_advice(self):
        found = agy_baseline(self.home)
        self.assertEqual((found["rule"], found["hooks_file"], found["hooks"]), ("missing", "missing", []))
        self.assertEqual(len(found["problems"]), 2)
        self.assertIn("没有「中途汇报」规则", found["problems"][0])
        self.assertIn("没登记 PreInvocation 轻推钩子", found["problems"][1])
        self.assertIn("Covey 只读不改", found["advice"])
        self.assertFalse(self.home.exists())  # Read only: nothing made.

    def test_a_rule_and_an_absolute_hook_that_is_there_is_all_well(self):
        self.rule()
        script = self.script()
        self.hooks({"other": {"enabled": True, "PreToolUse": [{"type": "command", "command": "x"}]},
                    "silent-nudge": hook(f"python3 -I {script}")})
        found = agy_baseline(self.home)
        self.assertEqual((found["rule"], found["problems"]), ("ok", []))
        self.assertEqual(found["hooks"], [{"name": "silent-nudge", "script": str(script), "state": "ok"}])
        self.assertNotIn("advice", found)
        before = {path: path.stat().st_mtime_ns for path in self.home.rglob("*")}
        agy_baseline(self.home)
        self.assertEqual(before, {path: path.stat().st_mtime_ns for path in self.home.rglob("*")})  # Nothing written.

    def test_the_rule_may_be_in_either_rules_file_and_one_that_cannot_be_read_is_said(self):
        self.rule(where="home")
        self.assertEqual(agy_baseline(self.home)["rule"], "ok")
        self.rule("# 别的规矩\n")
        self.assertEqual(agy_baseline(self.home)["rule"], "ok")  # ~/.gemini/GEMINI.md has it.
        (self.home / ".gemini" / "GEMINI.md").unlink()
        self.assertEqual(agy_baseline(self.home)["rule"], "missing")
        (self.config / "GEMINI.md").unlink()
        (self.config / "GEMINI.md").mkdir()  # Not a file: reading it fails.
        found = agy_baseline(self.home)
        self.assertEqual(found["rule"], "unreadable")
        self.assertIn("读不出来", found["problems"][0])

    def test_a_hook_by_home_variable_relative_or_gone_is_said_with_the_absolute_path_to_write(self):
        self.rule()
        self.hooks({"a": hook("python3 -I $HOME/.gemini/config/hooks/nudge.py"), "b": hook("~/bin/nudge.sh"),
                    "c": hook("python3 -B -I hooks/nudge.py"), "d": hook(f"{self.root}/gone.py"),
                    "e": hook("python3 ${HOME}/n.py"), "off": hook("python3 /x.py", enabled=False),
                    "kind": {"PreInvocation": [{"type": "http", "url": "http://x"}]}, "bad": {"PreInvocation": {"x": 1}}})
        found = agy_baseline(self.home)
        states = {one["name"]: one["state"] for one in found["hooks"]}
        self.assertEqual(states, {"a": "variable", "b": "variable", "c": "relative", "d": "missing", "e": "variable"})
        fixes = {one["name"]: one.get("fix") for one in found["hooks"]}
        self.assertEqual(fixes["a"], f"{self.home}/.gemini/config/hooks/nudge.py")
        self.assertEqual(fixes["b"], f"{self.home}/bin/nudge.sh")
        self.assertEqual(fixes["e"], f"{self.home}/n.py")
        self.assertEqual(len(found["problems"]), 5)
        self.assertIn(f"改成 {self.home}/.gemini/config/hooks/nudge.py", found["problems"][0])
        self.assertIn("不是绝对路径", found["problems"][2])
        self.assertIn("不存在", found["problems"][3])

    def test_a_hooks_file_that_is_no_object_or_has_no_nudge(self):
        self.rule()
        for text in ("{not json", "[1, 2]"):
            self.hooks(text)
            found = agy_baseline(self.home)
            self.assertEqual(found["hooks_file"], "unreadable")
            self.assertIn("读不成 JSON 对象", found["problems"][0])
        self.hooks("   \n")
        self.assertEqual(agy_baseline(self.home)["hooks_file"], "missing")
        self.hooks({"budget": {"PreToolUse": [{"type": "command", "command": "/x"}]}})
        found = agy_baseline(self.home)
        self.assertEqual((found["hooks_file"], found["hooks"]), ("ok", []))
        self.assertIn("没登记 PreInvocation 轻推钩子", found["problems"][0])

    def test_the_script_of_a_command(self):
        self.assertEqual(script_of("python3 -I /a/b.py --flag"), "/a/b.py")
        self.assertEqual(script_of("/usr/bin/python3.11 -B -I '/a b/c.py'"), "/a b/c.py")
        self.assertEqual(script_of("/opt/hook.sh arg"), "/opt/hook.sh")
        self.assertEqual(script_of("bash"), "")
        self.assertEqual(script_of("python3 'unclosed"), "'unclosed")  # shlex refuses it: split on spaces.
        self.assertEqual(script_of("FLUX_SOCKET_PATH=/x/hooks.sock /opt/flux/hook --event pre"), "/opt/flux/hook")
        self.assertEqual(script_of("env FOO=1 -u BAR python3 -I /a/b.py --flag"), "/a/b.py")

    def test_env_prefix_inline_shell_and_noop_fix_do_not_false_positive(self):
        self.rule()
        bin_file = self.script()
        orca_cmd = (
            'ORCA_HOOK_AGENT_PID="${PPID:-}"; export ORCA_HOOK_AGENT_PID; '
            "if [ -n \"${ORCA_PANE_KEY-}${ORCA_AGENT_PANE-}\" ] && [ -f '/opt/orca/hook.sh' ]; "
            "then ORCA_ANTIGRAVITY_EVENT='PreInvocation' /bin/sh '/opt/orca/hook.sh'; else :; fi"
        )
        self.hooks({
            "flux-island-antigravity": hook(f"FLUX_SOCKET_PATH=/absolute/flux.sock {bin_file} --event pre"),
            "env-wrapped": hook(f"env FOO=1 BAR=2 python3 -I {bin_file}"),
            "orca-status": hook(orca_cmd),
            "inline-exec-ok": hook(f"bash -c 'exec {bin_file} \"$@\"'"),
            "non-home-var": hook("$CUSTOM_TOOL_DIR/hook.sh"),
        })
        found = agy_baseline(self.home)
        self.assertEqual(found["problems"], [])
        self.assertTrue(all(h["state"] == "ok" for h in found["hooks"]), found["hooks"])

        # Inline shell referencing $HOME still warns with a real changed fix; missing inline/compound targets warn missing/relative.
        self.hooks({
            "inline-home": hook("bash -c 'python3 $HOME/.gemini/config/hooks/nudge.py'"),
            "inline-missing": hook(f"sh -c 'exec {self.root}/missing-hook.sh \"$@\"'"),
            "compound-missing": hook(f"{self.root}/missing-compound.sh && echo done"),
            "compound-relative": hook("python3 hooks/rel.py | cat"),
        })
        found2 = agy_baseline(self.home)
        by_name = {h["name"]: h for h in found2["hooks"]}
        self.assertEqual(by_name["inline-home"]["state"], "variable")
        self.assertNotEqual(by_name["inline-home"]["fix"], by_name["inline-home"]["script"])
        self.assertIn(str(self.home), by_name["inline-home"]["fix"])
        self.assertEqual(by_name["inline-missing"]["state"], "missing")
        self.assertEqual(by_name["compound-missing"]["state"], "missing")
        self.assertEqual(by_name["compound-relative"]["state"], "relative")
        self.assertEqual(len(found2["problems"]), 4)


class AgyRowTests(Case):
    """service/doctor.py agy_baseline_row: only with the agy Harness on and its program on the service's PATH."""

    def manifest(self, names=None, agy_args=None, path=""):
        config = {"enabled_harnesses": names} if names else {}
        if agy_args is not None:
            config["harnesses"] = {"agy": {"args": agy_args}}
        file = self.root / "harnesses.json"
        file.write_text(json.dumps(config))
        return {"command": ["/absolute/python", "bridge", "--harness-config", str(file)], "state_dir": str(self.root / "state"),
                "environment": {"HOME": str(self.home), "PATH": path}}

    def test_off_or_not_installed_is_the_report_as_before(self):
        bin_dir = Path(self.enterContext(exec_tempdir()))
        program = bin_dir / "agy"
        program.write_text("#!/bin/sh\n")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(["claude", "codex"], path=str(bin_dir))))
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(["agy"], path=str(self.root / "nowhere"))))
        found = doctor.agy_baseline_row(self.manifest(["agy"], path=str(bin_dir)))
        self.assertEqual(found["config"], str(self.config))  # The manifest's HOME.
        self.assertEqual(len(found["problems"]), 2)
        # --agy-cmd naming an absolute program: that file, whatever the PATH.
        self.assertIsNotNone(doctor.agy_baseline_row(self.manifest(None, ["--agy-cmd", f"{program} --x"], path="")))
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(None, ["--agy-cmd", f"{self.root}/no-agy"], path=str(bin_dir))))
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(None, ["--agy-cmd", "agy 'unclosed"], path=str(bin_dir))))

    def test_the_terminal_says_it(self):
        found = agy_baseline(self.home)
        words = doctor_words.agy_baseline_rows(found)
        self.assertEqual(words[0][0], doctor_words.NOTE)
        self.assertIn("Antigravity 的中途汇报配置有缺口", words[0][1])
        self.assertIn("docs/harnesses.md", words[0][2])
        self.rule()
        script = self.script()
        self.hooks({"silent-nudge": hook(f"python3 -I {script}")})
        self.assertEqual(doctor_words.agy_baseline_rows(agy_baseline(self.home)),
                         [(doctor_words.OK, "Antigravity 有中途汇报规则和轻推钩子（silent-nudge）", "")])
        self.assertEqual(doctor_words.agy_baseline_rows({}), [])


def report(others=1, instances_found=None, **service):
    """A report as service/doctor.py diagnose makes it: service k1 running and ready, ``others`` more in the root."""
    row = {"id": "k1", "desired_state": "running", "status": "ready", "alive": True, "generation": 7, "switches": [],
           "bridge": {"status": "ready", "remote_connection": {"status": "connected"}},
           "events": {"status": "ready", "owned_required_consumers": True, "dropped": 0}, **service}
    found = {"schema_version": 1, "status": "ready", "runtime_status": "ready", "manager": {"lag": 0.4},
             "boot": {"status": "ready", "mode": "systemd-user"},
             "services": [row] + [{"id": f"k{n + 2}", "desired_state": "running", "status": "ready"} for n in range(others)],
             "model_access": "not_probed", "harness_probe": {"claude": {"ok": True, "reason": "ok", "checked_at": NOW}},
             "events_checked": True}
    if instances_found:
        found["instances"] = instances_found
    return found


class UpgradeTests(Case):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.folder = self.state / upgrader.FOLDER

    def write(self, name, data):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(json.dumps(data))

    def test_no_record_is_the_report_as_before(self):
        self.assertIsNone(upgrade_row(self.state, "aaaaaaaa-bbbbbbbb", {"COVEY_AUTO_UPGRADE": "05:00"}))
        self.write(upgrader.RUN, {"state": "running"})  # The page's last upgrade alone says nothing of being behind.
        self.assertIsNone(upgrade_row(self.state, "", {}))

    def test_the_last_check_and_whether_it_is_older_than_the_release(self):
        self.write(upgrader.STATUS, {"live": "aaaaaaaa-bbbbbbbb", "latest": "cccccccc-dddddddd", "bridge": True, "count": 3,
                                     "blocked": "检出有没提交的改动", "error": "", "checked_at": NOW - 600, "changes": [{"x": 1}]})
        found = upgrade_row(self.state, "aaaaaaaa-bbbbbbbb", {})
        self.assertEqual(found["check"], {"live": "aaaaaaaa-bbbbbbbb", "latest": "cccccccc-dddddddd", "bridge": True, "count": 3,
                                          "blocked": "检出有没提交的改动", "error": "", "checked_at": NOW - 600, "stale": False})
        self.assertNotIn("auto", found)
        self.assertTrue(upgrade_row(self.state, "eeeeeeee-ffffffff", {})["check"]["stale"])  # Deployed since the check.
        self.assertFalse(upgrade_row(self.state, "", {})["check"]["stale"])  # Run from a checkout: not known.
        self.write(upgrader.STATUS, {"live": "a" * 8, "count": True, "checked_at": "x"})
        found = upgrade_row(self.state, "a" * 40, {})["check"]
        self.assertEqual((found["stale"], found["count"], found["checked_at"]), (False, 0, None))  # A full commit, said by 8.

    def test_the_daily_automatic_upgrade(self):
        from covey.core import butler_settings
        self.write(upgrader.AUTO, {"day": "2026-12-02", "state": "gave_up", "tries": 4, "why": "2 个任务在跑",
                                   "ended_at": NOW - 60, "next_at": NOW - 900, "told": "sent"})
        butler_settings.update(self.state, auto_upgrade="5:00")
        found = upgrade_row(self.state, "", {})
        self.assertEqual(found["auto"], {"at": "05:00", "day": "2026-12-02", "state": "gave_up", "why": "2 个任务在跑",
                                         "tries": 4, "at_time": NOW - 60})
        self.assertNotIn("check", found)
        butler_settings.update(self.state, auto_upgrade="off")
        self.assertEqual(upgrade_row(self.state, "", {})["auto"]["at"], "")
        (self.folder / upgrader.AUTO).unlink()
        self.write(upgrader.STATUS, {"live": "x", "latest": "x"})
        butler_settings.update(self.state, auto_upgrade="05:30")
        self.assertEqual(upgrade_row(self.state, "", {})["auto"], {"at": "05:30"})
        butler_settings.update(self.state, auto_upgrade="")
        self.assertNotIn("auto", upgrade_row(self.state, "", {}))

    def test_the_release_a_command_runs(self):
        data = self.root / "data"
        entry = data / "releases" / "aaaaaaaa-bbbbbbbb" / "bin" / "covey_bridge.py"
        self.assertEqual(release_of(["/usr/bin/python3", "-B", str(entry), "--harness"], data), "aaaaaaaa-bbbbbbbb")
        self.assertEqual(release_of(["/usr/bin/python3", "-B", "/absolute/covey/bin/covey_bridge.py"], data), "")
        self.assertEqual(release_of(["/usr/bin/python3"], data), "")
        self.assertEqual(release_of(None, data), "")
        # The boot config's command: led by /usr/bin/env and a variable, its entry script is still found.
        self.assertEqual(release_of(["/usr/bin/env", "COVEY_LOCK_ROOT=/absolute/locks", "/usr/bin/python3", "-B", str(entry), "run"],
                                    data), "aaaaaaaa-bbbbbbbb")
        # A variable whose value ends with .py is not the script; a command that is not a list of strings (a boot.json someone
        # edited) is no release, never a TypeError.
        other = data / "releases" / "cccccccc-dddddddd" / "bin" / "hook.py"
        self.assertEqual(release_of(["/usr/bin/env", f"PYTHONSTARTUP={other}", "/usr/bin/python3", "-B", str(entry)], data),
                         "aaaaaaaa-bbbbbbbb")
        for broken in (12, "python3 -B covey_service.py", {"argv": [str(entry)]}, [str(entry), 7]):
            self.assertEqual(release_of(broken, data), "", broken)

    def test_the_terminal_says_each_case(self):
        def said(check=None, auto=None, release="r2"):
            return doctor_words.upgrade_rows({"release": release, **({"check": check} if check else {}),
                                              **({"auto": auto} if auto else {})})
        base = {"live": "r1", "latest": "r2", "bridge": True, "count": 3, "blocked": "", "error": "", "checked_at": None}
        self.assertEqual(said(dict(base, stale=True))[0][0], doctor_words.INFO)
        self.assertIn("现网还是 r1，现在跑的是 r2", said(dict(base, stale=True))[0][1])
        row = said(dict(base, stale=False), release="r1")[0]
        self.assertEqual(row[:2], (doctor_words.NOTE, "版本落后 3 个提交：现网 r1，最新 r2"))
        self.assertIn("设置 → 更新", row[2])
        row = said(dict(base, stale=False, blocked="检出有没提交的改动"), release="r1")[0]
        self.assertIn("；现在不能升：检出有没提交的改动", row[1])
        self.assertEqual(row[2], "先处理上面说的，再升级")
        self.assertEqual(said(dict(base, stale=False, latest="", error="超时"), release="r1")[0][:2],
                         (doctor_words.NOTE, "上次检查新版本没查成：超时"))
        self.assertEqual(said(dict(base, stale=False, bridge=False, live="r1"), release="r1")[0][:2],
                         (doctor_words.OK, "已是最新版本（r1）"))
        self.assertEqual(said(auto={"at": "05:00"}), [(doctor_words.INFO, "定时自动升级（每天 05:00）：还没到点跑过", "")])
        row = said(auto={"at": "05:00", "state": "failed", "why": "预检没过", "log": "/absolute/log"})[0]
        self.assertEqual(row, (doctor_words.NOTE, "定时自动升级（每天 05:00）：没升成：预检没过", "看日志：/absolute/log"))
        row = said(auto={"at": "05:00", "state": "gave_up", "why": "忙", "at_time": time.time()})[0]
        self.assertTrue(row[1].startswith("定时自动升级（每天 05:00）：推迟几次后放弃了：忙（"))
        self.assertIn("第二天到点会再试", row[2])
        self.assertEqual(said(auto={"state": "done", "from": "r1", "to": "r2"})[0][:2],
                         (doctor_words.OK, "定时自动升级没开，上次：升好了：r1 → r2"))
        self.assertEqual(said(auto={"at": "05:00", "state": "new"})[0][1], "定时自动升级（每天 05:00）：状态不明")
        self.assertEqual(doctor_words.upgrade_rows({}), [])

class InstancesTests(Case):
    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        self.data.mkdir()

    def bot(self, name, running=True, home=None, app="", auto="", used_days=None, own=False):
        from covey.core import butler_settings
        state = self.data / name
        state.mkdir(exist_ok=True)
        if own:
            (state / upgrader.NAME).write_text("{}")
        if used_days is not None:
            (state / "jobs").mkdir(exist_ok=True)
            when = NOW - used_days * 86400
            os.utime(state / "jobs", (when, when))
        if auto:
            butler_settings.update(state, auto_upgrade=auto)
        command = ["/usr/bin/python3", "-B", "/absolute/bin/covey_bridge.py", "--state-dir", str(state)]
        return {"id": service_key(state), "state": str(state), "home": str(home or self.data), "running": running,
                "command": command + (["--app-id", app] if app else []),
                "environment": {}}

    def shared(self, run):
        (self.data / upgrader.NAME).write_text(json.dumps({"by": "x", "status": ["/x", "status"], "run": run}))

    def kinds(self, bots):
        found = instances(bots, NOW)
        return [(one["kind"], one["what"]) for one in (found or {}).get("findings", [])]

    def test_one_bot_or_bots_each_with_their_own_say_nothing(self):
        self.shared(["/x", "upgrade"])
        self.assertIsNone(instances([self.bot("a", used_days=100)], NOW))  # Alone: the shared file is its own; idle is its own business.
        self.assertIsNone(instances([self.bot("a", own=True, used_days=1), self.bot("b", own=True)], NOW))
        self.assertIsNone(instances([], NOW))

    def test_a_bot_without_its_own_upgrader_and_which_bot_the_shared_one_upgrades(self):
        self.shared(["/x/install.py", "upgrade", "--app-id", "cli_b"])
        bots = [self.bot("a", app="cli_a"), self.bot("b", app="cli_b", own=True), self.bot("c", running=False, app="cli_c")]
        found = instances(bots, NOW)
        self.assertEqual(found["count"], 3)
        [one] = found["findings"]  # The stopped bot c neither upgrades nor is said.
        self.assertEqual((one["kind"], one["other"], one["app"], one["states"]), ("shared_upgrader", "b", "cli_a", [bots[0]["state"]]))
        self.assertEqual(one["what"], "机器人 a 没有自己的 upgrade.json，网页上的升级和定时自动升级照数据根那份做，那份升的是机器人 b"
                                      "（这个数据根有 3 个机器人）")
        self.shared(["/x/upgrade.sh", "--state-dir", str(self.data / "a")])  # Its own, by its state directory.
        self.assertNotIn("那份升的是", self.kinds(bots)[0][1])
        self.shared(["/x/upgrade.sh", "--state-dir", str(self.data / "b")])
        self.assertIn("那份升的是机器人 b", self.kinds(bots)[0][1])
        self.shared(["/x/install.py", "--app-id", "cli_zzz"])  # A bot not of this root: named by its app.
        self.assertIn("那份升的是机器人 cli_zzz", self.kinds(bots)[0][1])
        (self.data / upgrader.NAME).unlink()
        self.assertIsNone(instances(bots, NOW))  # No upgrader at all: nothing upgrades by another's.

    def test_bots_of_other_data_homes_do_not_crowd_each_other(self):
        other = self.root / "elsewhere"
        other.mkdir()
        self.shared(["/x", "upgrade"])
        self.assertIsNone(instances([self.bot("a", auto="05:00"), self.bot("b", home=other, auto="05:00")], NOW))

    def test_several_with_the_daily_upgrade_and_whether_they_share_the_upgrader(self):
        self.shared(["/x", "upgrade"])
        bots = [self.bot("a", auto="05:00"), self.bot("b", auto="5:30"), self.bot("c", running=False, auto="05:00")]
        found = {one["kind"]: one for one in instances(bots, NOW)["findings"]}
        self.assertEqual(found["auto_upgrade"]["what"],
                         "同一数据根有 2 个机器人开了定时自动升级：a 每天 05:00、b 每天 05:30，用的是同一份 upgrade.json，会各自去升同一套")
        self.assertTrue(found["auto_upgrade"]["same"])
        bots = [self.bot("a", auto="05:00", own=True), self.bot("b", auto="06:00", own=True)]
        [one] = instances(bots, NOW)["findings"]
        self.assertEqual((one["kind"], one["same"]), ("auto_upgrade", False))
        self.assertNotIn("同一份", one["what"])
        self.assertIsNone(instances([self.bot("a", auto="05:00", own=True), self.bot("b", auto="off", own=True)], NOW))

    def test_a_bot_unused_for_long_beside_another(self):
        bots = [self.bot("a", own=True, used_days=1), self.bot("b", own=True, used_days=30, auto="05:00"),
                self.bot("c", own=True, used_days=60, running=False), self.bot("d", own=True)]
        found = instances(bots, NOW)["findings"]
        idle = [one for one in found if one["kind"] == "idle"]
        self.assertEqual([(one["states"], one["days"], one["auto"]) for one in idle], [([bots[1]["state"]], 30, True)])
        self.assertEqual(idle[0]["what"], "机器人 b 已 30 天没有新任务，还在运行，还开着定时自动升级")
        from covey.core import butler_settings
        butler_settings.update(Path(bots[1]["state"]), auto_upgrade="")
        self.assertEqual(self.kinds(bots), [("idle", "机器人 b 已 30 天没有新任务，还在运行")])

    def test_manifests_that_share_a_state_directory(self):
        a = self.bot("a", own=True)
        (self.data / "a-link").symlink_to(self.data / "a")
        twin = {**a, "id": "other-id", "state": str(self.data / "a-link")}
        [one] = instances([a, twin], NOW)["findings"]
        self.assertEqual((one["kind"], one["ids"], one["states"]), ("shared_state", [a["id"], "other-id"], [a["state"], twin["state"]]))
        self.assertEqual(one["what"], "2 份服务清单用同一个状态目录 a：几个进程会同时写同一份记录")

    def test_the_terminal_says_each_with_what_to_do(self):
        findings = [{"kind": "shared_upgrader", "what": "机器人 a 没有自己的 upgrade.json", "states": ["/absolute/data/a"], "app": "cli_a"},
                    {"kind": "auto_upgrade", "what": "两个都开了", "states": ["/absolute/data/a", "/absolute/data/b"]},
                    {"kind": "idle", "what": "机器人 b 很久没用", "states": ["/absolute/data/b"]},
                    {"kind": "shared_state", "what": "共用状态目录", "states": ["/absolute/data/c", "/absolute/data/c2"]}]
        rows = doctor_words.instance_rows({"count": 3, "findings": findings}, " --root /absolute/root")
        self.assertEqual([row[0] for row in rows], [doctor_words.NOTE] * 4)
        self.assertIn("scripts/upgrade.sh --state-dir /absolute/data/a", rows[0][2])
        self.assertIn("./install upgrade --app-id cli_a", rows[0][2])
        self.assertIn("网页「设置 → 更新」把定时自动升级关掉", rows[1][2])
        self.assertIn("covey_service.py --root /absolute/root stop --state-dir /absolute/data/b", rows[2][2])
        self.assertIn("services/", rows[3][2])
        self.assertIn("<它的应用>", doctor_words.instance_rows({"findings": [{"kind": "shared_upgrader", "what": "x"}]})[0][2])
        text = "\n".join(doctor_words.lines(report(instances_found={"count": 3, "findings": findings}), root="/absolute/root"))
        self.assertIn("! 机器人 a 没有自己的 upgrade.json", text)
        self.assertIn("结论：都正常，有 4 条提示", text)
        self.assertLess(text.index("机器人 b 很久没用"), text.index("开机会自动拉起"))


class DiagnoseTests(Case):
    """service/doctor.py diagnose: the rows are added and never change a status."""

    def test_a_plain_root_is_the_report_as_before_and_the_rows_never_degrade(self):
        from covey.service.manager import process_identity, register, save
        root = self.root / "data" / "bridge-services"
        states = [self.root / "data" / name for name in ("a", "b")]
        identity = process_identity(os.getpid())
        config = self.root / "harnesses.json"
        config.write_text(json.dumps({"enabled_harnesses": ["claude"]}))
        from covey.core import butler_settings
        for st in states:
            st.mkdir(parents=True, exist_ok=True)
            butler_settings.update(st, auto_upgrade="05:00")
        env = {}
        manifest = register(root, states[0], [sys.executable, "-c", "pass", "--harness-config", str(config)], workdir=self.root,
                            profile="a", environment=env)
        save(root / "status" / (service_key(states[0]) + ".json"), {"process": identity, "generation": manifest["generation"]})

        def diagnose():
            with mock.patch.object(doctor, "manager_health", return_value={"process": identity, "lag": 0}), \
                    mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}):
                return doctor.diagnose(root, check_events=False)
        found = diagnose()
        self.assertNotIn("instances", found)
        [row] = found["services"]
        self.assertNotIn("upgrade", row)
        self.assertNotIn("agy_baseline", row)  # The agy Harness is not on.
        self.assertEqual(row["status"], "ready")
        folder = states[0] / upgrader.FOLDER
        folder.mkdir(parents=True)
        (folder / upgrader.STATUS).write_text(json.dumps({"live": "old", "latest": "new", "bridge": True, "count": 2}))
        (root.parent / upgrader.NAME).write_text(json.dumps({"by": "x", "status": ["/x"], "run": ["/x"]}))
        register(root, states[1], [sys.executable, "-c", "pass", "--harness-config", str(config)], workdir=self.root,
                 profile="b", environment=env)
        found = diagnose()
        first = next(one for one in found["services"] if one["id"] == service_key(states[0]))
        self.assertEqual(first["upgrade"]["check"]["count"], 2)
        self.assertEqual(first["upgrade"]["auto"], {"at": "05:00"})
        self.assertEqual(first["status"], "ready")
        kinds = sorted(one["kind"] for one in found["instances"]["findings"])
        self.assertEqual(kinds, ["auto_upgrade", "shared_upgrader", "shared_upgrader"])  # The data home is the root's folder.
        self.assertEqual(found["runtime_status"], "degraded")  # b has no process: that, and only that, degrades it.
        b = next(one for one in found["services"] if one["id"] == service_key(states[1]))
        self.assertEqual(b["status"], "degraded")
        with mock.patch.object(doctor_baseline, "instances", side_effect=OSError("disk")):
            self.assertNotIn("instances", diagnose())  # A check that cannot be made is left out.

    def test_a_manager_or_boot_config_on_another_release_than_the_bridge_is_said(self):
        """A deploy replaces the Bridge alone: the Manager it found keeps running (two colleagues' ran days behind, without the
        常驻浏览器 of the newer one), and a boot config written before starts that one again after a reboot. The doctor reads
        the Manager's release from its command line and the boot config's from its command, and says each that differs from
        the Bridge's: only differs (a folder name does not say which is newer), with the commands of the Bridge's release
        only when every running Bridge is ready on one; a boot.json command that is not a list is skipped, never an error."""
        import subprocess
        from covey.service.manager import process_identity, register, save
        data = self.root / "data"
        root = data / "bridge-services"
        state = data / "s"
        state.mkdir(parents=True)

        def entry(release, name):
            path = data / "releases" / release / "bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("import time\ntime.sleep(60)\n")
            return path
        bridge, old_manager, new_manager = entry("newrel01", "covey_bridge.py"), entry("oldrel01", "covey_service.py"), \
            entry("newrel01", "covey_service.py")
        installer = entry("newrel01", "covey_service_install.py")
        manifest = register(root, state, [sys.executable, "-B", str(bridge), "--state-dir", str(state)], workdir=self.root,
                            profile="a", environment={})
        identity = process_identity(os.getpid())
        save(root / "status" / (service_key(state) + ".json"), {"process": identity, "generation": manifest["generation"]})
        boot = self.root / "boot.json"
        (root / "boot-installation.json").write_text(json.dumps({"mode": "pid1-hook", "config": str(boot)}))

        def diagnose(manager_entry, boot_command, health="ready", **events):
            boot.write_text(json.dumps({"enabled": True, "command": boot_command}))
            child = subprocess.Popen([sys.executable, "-B", str(manager_entry), "--root", str(root), "run"])
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            with mock.patch.object(doctor, "manager_health", return_value={"process": process_identity(child.pid), "lag": 0}), \
                    mock.patch.object(doctor, "query", return_value={"process": identity, "status": health, **events}):
                return doctor.diagnose(root, check_events=bool(events))

        def command(script, *lead):
            return ["/usr/bin/env", "COVEY_LOCK_ROOT=/absolute/locks", *lead, sys.executable, "-B", str(script), "--root", str(root), "run"]
        found = diagnose(old_manager, command(old_manager))
        self.assertEqual(found["release_lag"], {"bridges": [{"id": manifest["id"], "home": str(data), "release": "newrel01",
                                                             "ready": True}],
                                                "target": "newrel01", "bin": str(data / "releases" / "newrel01" / "bin"),
                                                "manager": "oldrel01", "boot": "oldrel01", "boot_config": str(boot),
                                                "boot_mode": "pid1-hook"})
        self.assertEqual(found["services"][0]["status"], "ready")  # Said, never degraded.
        text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
        self.assertIn("! 开机自启的配置（boot.json）启动的是 oldrel01，和机器人（newrel01）不是同一版", text)
        self.assertIn(f"python3 -B {data}/releases/newrel01/bin/covey_service_install.py --root {root} --mode pid1-hook", text)
        self.assertIn("! 服务管理器跑的是 oldrel01，和机器人（newrel01）不是同一版", text)
        self.assertNotIn("旧版本", text)
        # Its watchdog is not running here: nothing promises to start the Manager again once it is ended.
        self.assertIn(f"{data}/releases/newrel01/bin/covey_service.py --root {root} start --state-dir {state}", text)
        self.assertNotIn("release_lag", diagnose(new_manager, command(new_manager)))

        # The installer not in the Bridge's release: the difference is said, no command made up.
        installer.unlink()
        found = diagnose(old_manager, command(old_manager))
        self.assertEqual((found["release_lag"]["target"], "bin" in found["release_lag"]), ("newrel01", False))
        text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
        self.assertIn("! 服务管理器跑的是 oldrel01，和机器人（newrel01）不是同一版", text)
        self.assertIn(f"{data}/releases/newrel01/bin 里没有这一版的安装脚本，这里不给命令", text)
        self.assertNotIn("releases/newrel01/bin/covey_service", text)
        installer = entry("newrel01", "covey_service_install.py")

        # Ready by its process, degraded by the events (the SDK transport without the card callback's consumer): no target,
        # as the whole report found it, never as the process said.
        found = diagnose(old_manager, command(old_manager), event_transport="sdk",
                         consumers={"im.message.receive_v1": {"ready": True}})
        self.assertEqual(found["services"][0]["status"], "degraded")
        self.assertEqual((found["release_lag"]["target"], found["release_lag"]["bridges"][0]["ready"], "bin" in found["release_lag"]),
                         ("", False, False))
        self.assertNotIn("releases/newrel01/bin/covey_service", "\n".join(doctor_words.lines(found, root=str(root))))
        found = diagnose(old_manager, command(old_manager), event_transport="sdk",
                         consumers={key: {"ready": True} for key in ("im.message.receive_v1", "card.action.trigger")})
        self.assertEqual((found["services"][0]["status"], found["release_lag"]["target"]), ("ready", "newrel01"))

        # boot.json's command a number: the boot config is skipped, the Manager still said, the report still made, and the
        # command is said to be one no watchdog can run.
        found = diagnose(old_manager, 12)
        self.assertEqual((found["release_lag"]["manager"], "boot" in found["release_lag"]), ("oldrel01", False))
        self.assertEqual((found["boot"]["status"], found["boot"]["command_problem"]), ("degraded", "不是一串字符串"))
        text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
        self.assertIn("开机配置 boot.json 里的命令跑不起来（不是一串字符串）", text)
        self.assertIn("先别结束它", text)
        self.assertNotIn("结束 manager.json", text)
        self.assertNotIn("开机会自动拉起", text)
        # The old entry gone: the boot config only points at that release (it starts nothing), never "comes back on it".
        gone = entry("oldrel02", "covey_service.py")
        gone.unlink()
        found = diagnose(old_manager, command(gone))
        self.assertEqual((found["release_lag"]["boot"], found["boot"]["status"]), ("oldrel02", "degraded"))
        self.assertIn("不存在", found["boot"]["command_problem"])
        text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
        self.assertIn("! 开机自启的配置（boot.json）指向的是 oldrel02，和机器人（newrel01）不是同一版，它的命令现在也跑不起来", text)
        self.assertNotIn("机器重启后服务管理器按它起来", text)
        self.assertIn("先别结束它：按上一条重写开机配置", text)
        self.assertNotIn("结束 manager.json", text)

        # boot.json of another service root (its root, its --root, or both): said with both roots; its release compared to
        # nothing, and no command to rewrite or end anything, the Manager on another release or not.
        other = data / "other-services"
        for written in ({"root": str(other), "command": command(old_manager)},
                        {"command": [*command(old_manager)[:-2], str(other), "run"]},
                        {"root": str(root), "command": [*command(old_manager)[:-2], str(other), "run"]}):
            with self.subTest(written=written):
                boot.write_text(json.dumps({"enabled": True, **written}))
                with mock.patch.object(doctor, "manager_health", return_value={"process": identity, "lag": 0}), \
                        mock.patch.object(doctor, "manager_argv", return_value=command(old_manager)), \
                        mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}):
                    found = doctor.diagnose(root, check_events=False)
                self.assertEqual(found["boot"]["root_conflict"], {"config": str(boot), "root": str(other), "ours": str(root)})
                self.assertEqual((found["release_lag"]["manager"], "boot" in found["release_lag"]), ("oldrel01", False))
                text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
                self.assertIn(f"✗ 开机配置 {boot} 管的是另一个服务根 {other}，不是这里的 {root}", text)
                self.assertIn("这里不给重写、重载或结束进程的命令", text)
                self.assertNotIn("releases/newrel01/bin/covey_service", text)
                self.assertNotIn("结束 manager.json", text)

        # A variable whose value ends with .py ahead of the interpreter is not the script.
        found = diagnose(new_manager, command(new_manager, f"PYTHONSTARTUP={old_manager}"))
        self.assertNotIn("release_lag", found)

        # A Bridge not ready: the releases are listed and none is picked for the commands.
        found = diagnose(old_manager, command(old_manager), health="starting")
        self.assertEqual((found["release_lag"]["target"], found["release_lag"]["bridges"][0]["ready"]), ("", False))
        text = "\n".join(doctor_words.lines(found, root=str(root)))
        self.assertIn(f"开机配置（boot.json） oldrel01、服务管理器 oldrel01 和机器人都不是同一版，机器人各自是：{manifest['id']}=newrel01（没就绪）", text)
        self.assertNotIn("covey_service_install.py", text)

        # Two Bridges on two releases: neither is picked, by name or otherwise.
        state2 = data / "s2"
        state2.mkdir()
        other = entry("aaarel00", "covey_bridge.py")
        second = register(root, state2, [sys.executable, "-B", str(other), "--state-dir", str(state2)], workdir=self.root,
                          profile="b", environment={})
        save(root / "status" / (service_key(state2) + ".json"), {"process": identity, "generation": second["generation"]})
        found = diagnose(old_manager, command(old_manager))
        self.assertEqual(found["release_lag"]["target"], "")
        self.assertEqual(sorted(one["release"] for one in found["release_lag"]["bridges"]), ["aaarel00", "newrel01"])
        text = "\n".join(doctor_words.lines(found, root=str(root)))
        self.assertIn("先让机器人都就绪并升到同一版", text)
        self.assertNotIn("releases/aaarel00/bin", text)
        self.assertNotIn("releases/newrel01/bin", text)

    def test_the_release_lag_names_the_bridges_own_data_home_and_only_an_installer_that_is_there(self):
        """A service whose COVEY_DATA_HOME is not the folder its root is in runs a release of that home: the commands name that
        home's release, never the root's default one, and only once its installer is there; a Manager on a release of the same
        name in the default home is another release, said by its folder."""
        import subprocess
        from covey.service.manager import process_identity, register, save
        own, default = self.root / "own", self.root / "data"
        root = default / "bridge-services"
        state = self.root / "s"
        state.mkdir()

        def entry(home, name):
            path = home / "releases" / "rel01" / "bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("import time\ntime.sleep(60)\n")
            return path
        bridge, manager_entry = entry(own, "covey_bridge.py"), entry(default, "covey_service.py")
        entry(default, "covey_service_install.py")  # The default home's: not the Bridge's release.
        manifest = register(root, state, [sys.executable, "-B", str(bridge), "--state-dir", str(state)], workdir=self.root,
                            profile="a", environment={"COVEY_DATA_HOME": str(own)})
        identity = process_identity(os.getpid())
        save(root / "status" / (service_key(state) + ".json"), {"process": identity, "generation": manifest["generation"]})

        def diagnose():
            child = subprocess.Popen([sys.executable, "-B", str(manager_entry), "--root", str(root), "run"])
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            with mock.patch.object(doctor, "manager_health", return_value={"process": process_identity(child.pid), "lag": 0}), \
                    mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}):
                found = doctor.diagnose(root, check_events=False)
            return found, "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
        found, text = diagnose()
        lag = found["release_lag"]
        self.assertEqual(lag["bridges"], [{"id": manifest["id"], "home": str(own), "release": "rel01", "ready": True}])
        self.assertEqual((lag["target"], lag["manager"], lag["manager_home"], "bin" in lag), ("rel01", "rel01", str(default), False))
        self.assertIn(f"! 服务管理器跑的是 {default}/releases/rel01，和机器人（{own}/releases/rel01）不是同一版", text)
        self.assertIn(f"{own}/releases/rel01/bin 里没有这一版的安装脚本，这里不给命令", text)
        self.assertNotIn("releases/rel01/bin/covey_service", text)

        entry(own, "covey_service_install.py"), entry(own, "covey_service.py")
        found, text = diagnose()
        self.assertEqual(found["release_lag"]["bin"], str(own / "releases" / "rel01" / "bin"))
        self.assertIn(f"python3 -B {own}/releases/rel01/bin/covey_service.py --root {root} start --state-dir {state}", text)
        self.assertNotIn(f"{default}/releases/rel01/bin", text)

    def test_a_boot_command_is_checked_as_the_watchdog_would_run_it(self):
        """The watchdog hands boot.json's command to Popen as it is: an ``env`` and its NAME=value lead the interpreter, which
        must be an executable file (an empty one, or one gone, would not start), and the service entry must be there."""
        script = self.root / "covey_service.py"
        script.write_text("")
        python = sys.executable
        env = "/usr/bin/env"
        ok = ([python, "-B", str(script), "--root", "/r", "run"], [env, "COVEY_LOCK_ROOT=/l", python, "-B", str(script), "run"],
              [Path(python).name, "-B", str(script)] if shutil.which(Path(python).name) else [python, str(script)])
        for command in ok:
            self.assertEqual(doctor_baseline.boot_command_problem(command), "", command)
        broken = {12: "不是一串字符串", "python3": "不是一串字符串", (): "不是一串字符串", ("",): "要运行的程序是空的",
                  ("", "-B", str(script)): "要运行的程序是空的",
                  (str(self.root / "gone" / "python3"), "-B", str(script)): "不存在或不能执行",
                  (env, "A=1", str(self.root / "gone" / "python3"), str(script)): "不存在或不能执行",
                  (env, "A=1"): "要运行的程序是空的",
                  (str(script), "-B"): "不存在或不能执行",  # Not executable.
                  ("python/../python3", str(script)): "不存在或不能执行",  # Relative: hangs on the watchdog's folder.
                  (python, "-B", "-c", "pass"): "认不出服务入口",
                  (python, "-B", str(self.root / "gone.py")): "不存在",
                  (python, "-B", "covey_service.py"): "不存在"}
        for command, problem in broken.items():
            with self.subTest(command=command):
                self.assertIn(problem, doctor_baseline.boot_command_problem(list(command) if isinstance(command, tuple) else command))

    def test_a_bare_interpreter_after_env_is_looked_for_on_the_path_the_command_sets_last(self):
        """``env PATH=… python3``: env runs the interpreter with the PATH the command gives it (the last one), so that is where
        it is looked for; env itself is looked for on this PATH. One only on the command's PATH starts; one only on this PATH,
        or a PATH the command overrides afterwards, does not. Named by an absolute path, a program is checked as it is."""
        folder = exec_tempdir()  # The fake interpreter has to be executable where it is.
        self.addCleanup(folder.cleanup)
        own, empty = Path(folder.name) / "bin", Path(folder.name) / "empty"
        own.mkdir()
        empty.mkdir()
        python = own / "covey-test-python"
        python.write_text("#!/bin/sh\nexit 0\n")
        python.chmod(0o755)
        script = self.root / "covey_service.py"
        script.write_text("")
        self.assertIsNone(shutil.which(python.name))  # Not on this PATH: found only by the command's.
        bare = shutil.which("python3") and "python3"
        ok = (["/usr/bin/env", f"PATH={own}", python.name, "-B", str(script)],
              ["env", f"PATH={own}", python.name, "-B", str(script)],
              ["/usr/bin/env", f"PATH={empty}", f"PATH={own}", "COVEY_LOCK_ROOT=/l", python.name, str(script)],
              ["/usr/bin/env", f"PATH={empty}", sys.executable, "-B", str(script)])
        for command in ok:
            with self.subTest(command=command):
                self.assertEqual(doctor_baseline.boot_command_problem(command), "")
        broken = [["/usr/bin/env", f"PATH={own}", f"PATH={empty}", python.name, str(script)],
                  ["/usr/bin/env", "PATH=", python.name, str(script)],
                  ["/usr/bin/env", "COVEY_LOCK_ROOT=/l", python.name, str(script)]]
        if bare:
            broken.append(["/usr/bin/env", f"PATH={empty}", bare, "-B", str(script)])
        for command in broken:
            with self.subTest(command=command):
                self.assertIn("不存在或不能执行", doctor_baseline.boot_command_problem(command))
        self.assertIn(f"按命令里的 PATH={empty} 找", doctor_baseline.boot_command_problem(broken[0]))

        # A fresh watchdog with such a command: not ready, never said to start the Manager, and nothing ended for it.
        root = self.root / "data" / "bridge-services"
        root.mkdir(parents=True)
        config, hook = self.root / "boot.json", self.root / "hook.py"
        hook.write_text("")
        (root / "boot-installation.json").write_text(json.dumps({"mode": "pid1-hook", "config": str(config), "hook": str(hook)}))
        for command, ready in ((ok[0], True), (broken[0], False)):
            config.write_text(json.dumps({"enabled": True, "command": [*command, "--root", str(root), "run"]}))
            with self.subTest(ready=ready), \
                    mock.patch.object(doctor, "boot_health", return_value={"mode": "pid1", "lag": 1, "init_identity": "init-1"}), \
                    mock.patch.object(doctor, "init_identity", return_value="init-1"):
                found = doctor.boot_report(root)
                self.assertEqual(found["status"], "ready" if ready else "degraded")
                mark, words, _ = doctor_words.boot_row(found, "")
                self.assertEqual("开机会自动拉起" in words, ready)
                lag = {"bridges": [{"id": "k1", "home": str(self.root), "release": "new", "ready": True}], "target": "new",
                       "bin": "/absolute/bin", "manager": "old", "boot_mode": "pid1-hook"}
                restart = doctor_words.lag_rows(lag, found, str(root), {})[0][2]
                self.assertEqual("开机守护会按 boot.json 拉起它" in restart, ready)
                self.assertEqual("先别结束它" in restart, not ready)

    def test_a_boot_config_with_a_fresh_watchdog_and_a_command_that_cannot_run_is_not_ready(self):
        """A fresh watchdog heartbeat with an interpreter that is gone: the hosting is not ready and is never said to start the
        Manager, even with the Manager and the Bridge on one release (no release_lag at all)."""
        root = self.root / "data" / "bridge-services"
        root.mkdir(parents=True)
        config, hook = self.root / "boot.json", self.root / "hook.py"
        hook.write_text("")
        script = self.root / "covey_service.py"
        script.write_text("")
        (root / "boot-installation.json").write_text(json.dumps({"mode": "pid1-hook", "config": str(config), "hook": str(hook)}))
        identity = {"mode": "pid1", "lag": 1, "init_identity": "init-1"}
        for command, ready in (([sys.executable, "-B", str(script), "--root", str(root), "run"], True),
                               ([str(self.root / "gone" / "python3"), "-B", str(script), "--root", str(root), "run"], False)):
            config.write_text(json.dumps({"enabled": True, "command": command}))
            with self.subTest(ready=ready), mock.patch.object(doctor, "boot_health", return_value=identity), \
                    mock.patch.object(doctor, "init_identity", return_value="init-1"):
                found = doctor.boot_report(root)
                self.assertEqual(found["status"], "ready" if ready else "degraded")
                self.assertEqual("command_problem" in found, not ready)
                mark, words, _ = doctor_words.boot_row(found, "")
                self.assertEqual("开机会自动拉起" in words, ready)

    def test_a_plist_another_deployment_wrote_under_the_same_label_is_never_reloaded_from_here(self):
        """Deployments A and B of one account on one data home: B installed with the default label writes its root (and its
        old entry) into the very plist A's receipt names. A's doctor says the plist is the other root's, compares nothing from
        it, and gives no command to rewrite, reload or end anything, not even for a Manager on another release too: run from
        here, the reload would point B's plist at A. Under a label of its own B leaves A's plist alone, and A's plist on the old
        release gets A's reload command."""
        from covey.service import launchd
        from covey.service.manager import process_identity, register, save
        data = self.root / "data"
        root_a, root_b, state = data / "bridge-services", data / "b-services", data / "s"
        state.mkdir(parents=True)
        root_b.mkdir(parents=True)
        for release, name in (("newrel01", "covey_bridge.py"), ("newrel01", "covey_service.py"),
                              ("newrel01", "covey_service_install.py"), ("oldrel01", "covey_service.py")):
            path = data / "releases" / release / "bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        manifest = register(root_a, state, [sys.executable, "-B", str(data / "releases/newrel01/bin/covey_bridge.py"),
                                            "--state-dir", str(state)], workdir=self.root, profile="a", environment={})
        identity = process_identity(os.getpid())
        save(root_a / "status" / (service_key(state) + ".json"), {"process": identity, "generation": manifest["generation"]})
        shared, own = self.root / "com.covey.manager.plist", self.root / "com.example.b.plist"
        (root_a / "boot-installation.json").write_text(json.dumps({"mode": "launchd", "label": "com.covey.manager", "plist": str(shared)}))

        def install(path, root):  # As service/launchd.py writes it from the old release.
            with mock.patch.object(launchd, "entry_script", return_value=data / "releases/oldrel01/bin/covey_service.py"):
                path.write_bytes(plistlib.dumps(launchd.plist_data(root, path.stem, python=sys.executable, environ={})))

        def diagnose(argv):
            with mock.patch.object(doctor, "manager_health", return_value={"process": identity, "lag": 0}), \
                    mock.patch.object(doctor, "manager_argv", return_value=argv), \
                    mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}), \
                    mock.patch.object(doctor, "hosting_report", return_value={"status": "ready", "mode": "launchd"}):
                found = doctor.diagnose(root_a, check_events=False)
            return found, "\n".join(doctor_words.lines(found, root=str(root_a), states={manifest["id"]: str(state)}))

        install(shared, root_b)  # The same label: B's install wrote over A's plist.
        found, text = diagnose(None)
        self.assertEqual(found["boot"]["status"], "degraded")
        self.assertEqual(found["boot"]["root_conflict"], {"config": str(shared), "root": str(root_b), "ours": str(root_a)})
        self.assertNotIn("release_lag", found)  # The plist's release is B's, the Manager's not known: nothing to compare.
        self.assertIn(f"✗ 开机配置 {shared} 管的是另一个服务根 {root_b}，不是这里的 {root_a}", text)
        self.assertNotIn("--activate", text)
        self.assertNotIn("开机会自动拉起", text)
        found, text = diagnose([sys.executable, "-B", str(data / "releases/oldrel01/bin/covey_service.py"), "--root", str(root_a), "run"])
        self.assertEqual((found["release_lag"]["manager"], "boot" in found["release_lag"]), ("oldrel01", False))
        self.assertIn("! 服务管理器跑的是 oldrel01", text)
        self.assertIn("先核对它归哪一套部署；这里不给重写、重载或结束进程的命令", text)
        self.assertNotIn("covey_service_install.py --root", text)
        self.assertNotIn("结束 manager.json", text)

        install(own, root_b)  # A label of its own: A's plist is still A's, on the old release.
        install(shared, root_a)
        found, text = diagnose(None)
        self.assertNotIn("root_conflict", found["boot"])
        self.assertEqual((found["release_lag"]["boot"], found["release_lag"]["manager_unread"]), ("oldrel01", True))
        self.assertIn(f"--root {root_a} --mode launchd --activate --label com.covey.manager", text)

    def test_launchd_whose_manager_cannot_be_read_says_the_release_its_plist_starts(self):
        """A launchd receipt names its plist and no boot.json: the release the plist starts (its ProgramArguments, as the
        installer writes it) is the boot config's; a Manager whose command line cannot be read is not taken for it."""
        from covey.service import launchd
        from covey.service.manager import process_identity, register, save
        data = self.root / "data"
        root, state = data / "bridge-services", data / "s"
        state.mkdir(parents=True)
        for release, name in (("newrel01", "covey_bridge.py"), ("newrel01", "covey_service.py"),
                              ("newrel01", "covey_service_install.py"), ("oldrel01", "covey_service.py")):
            path = data / "releases" / release / "bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        manifest = register(root, state, [sys.executable, "-B", str(data / "releases/newrel01/bin/covey_bridge.py"),
                                          "--state-dir", str(state)], workdir=self.root, profile="a", environment={})
        identity = process_identity(os.getpid())
        save(root / "status" / (service_key(state) + ".json"), {"process": identity, "generation": manifest["generation"]})
        plist = self.root / "com.example.covey.plist"
        with mock.patch.object(launchd, "entry_script", return_value=data / "releases/oldrel01/bin/covey_service.py"):
            plist.write_bytes(plistlib.dumps(launchd.plist_data(root, "com.example.covey", python=sys.executable, environ={})))
        (root / "boot-installation.json").write_text(json.dumps({"mode": "launchd", "label": "com.example.covey", "plist": str(plist)}))
        with mock.patch.object(doctor, "manager_health", return_value={"process": identity, "lag": 0}), \
                mock.patch.object(doctor, "manager_argv", return_value=None), \
                mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}), \
                mock.patch.object(doctor, "hosting_report", return_value={"status": "ready", "mode": "launchd"}):
            found = doctor.diagnose(root, check_events=False)
        lag = found["release_lag"]
        self.assertEqual((lag["boot"], lag["boot_config"], lag["manager_unread"], lag["launchd_label"], "manager" in lag),
                         ("oldrel01", str(plist), True, "com.example.covey", False))
        text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
        self.assertIn("! launchd 的 plist 启动的是 oldrel01，和机器人（newrel01）不是同一版", text)
        self.assertIn("在跑的服务管理器读不到命令行，不知道它是哪一版", text)
        self.assertIn(f"{data}/releases/newrel01/bin/covey_service_install.py --root {root} --mode launchd --activate "
                      "--label com.example.covey", text)

    def test_the_data_home_of_a_manifest(self):
        self.assertEqual(doctor.data_home_of({"environment": {"LARK_BRIDGE_DATA_HOME": "/absolute/d"}}, Path("/x/bridge-services")),
                         Path("/absolute/d"))
        self.assertEqual(doctor.data_home_of({}, Path("/absolute/d/bridge-services")), Path("/absolute/d"))
        with mock.patch("covey.core.paths.data_home", return_value=Path("/absolute/own")):
            self.assertEqual(doctor.data_home_of({}, Path("/absolute/root")), Path("/absolute/own"))

    def test_release_lag_maps_receipt_modes_to_executable_installer_cli_modes(self):
        import io
        import re
        import shlex
        from types import SimpleNamespace
        from covey.core import extensions
        from covey.service import install
        from covey.service.manager import process_identity, register, save

        # Core receipt mapping table only targets valid CLI --mode choices accepted by covey_service_install.py.
        self.assertLessEqual(set(install.RECEIPT_INSTALL_MODES.values()), set(install.CORE_INSTALL_MODES))
        core_parser, _, _ = install.build_parser(hosting=None)
        for receipt_mode, expected_cli in (
            ("systemd-user", "systemd"),
            ("launchd", "launchd"),
            ("cron", "cron"),
            ("login-watchdog", "login-watchdog"),
            ("manager", "manager"),
        ):
            mapped = install.install_mode_for(receipt_mode, hosting=None)
            self.assertEqual(mapped, expected_cli)
            parsed = core_parser.parse_args(["--root", str(self.root), "--mode", mapped])
            self.assertEqual(parsed.mode, expected_cli)

        # Extension receipt mode "<mode>-python-hook", hyphen-prefix match, and RECEIPT_MODES hook map.
        fake_hosting = SimpleNamespace(
            MODES={"acme-pid1": lambda root, args: {}, "acme-host": lambda root, args: {}},
            RECEIPT_MODES={"legacy-host-receipt": "acme-host"},
            add_arguments=lambda parser: None,
        )
        self.assertEqual(install.install_mode_for("acme-pid1-python-hook", hosting=fake_hosting), "acme-pid1")
        self.assertEqual(install.install_mode_for("acme-pid1-python-hook", hosting=None), "acme-pid1")
        self.assertEqual(install.install_mode_for("acme-host-daemon", hosting=fake_hosting), "acme-host")
        self.assertEqual(install.install_mode_for("legacy-host-receipt", hosting=fake_hosting), "acme-host")

        # End-to-end doctor.diagnose + doctor_words.lines command is directly parseable by covey_service_install.py.
        data = self.root / "mode-data"
        root = data / "bridge-services"
        state = data / "s"
        state.mkdir(parents=True)
        for release, name in (("newrel01", "covey_bridge.py"), ("newrel01", "covey_service.py"),
                              ("newrel01", "covey_service_install.py"), ("oldrel01", "covey_service.py")):
            path = data / "releases" / release / "bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
        bridge = data / "releases/newrel01/bin/covey_bridge.py"
        old_mgr = data / "releases/oldrel01/bin/covey_service.py"
        manifest = register(root, state, [sys.executable, "-B", str(bridge), "--state-dir", str(state)],
                            workdir=self.root, profile="mode-test", environment={})
        identity = process_identity(os.getpid())
        save(root / "status" / (service_key(state) + ".json"), {"process": identity, "generation": manifest["generation"]})
        boot_cfg = self.root / "boot-mode.json"
        boot_cfg.write_text(json.dumps({"enabled": True, "command": [sys.executable, "-B", str(old_mgr), "--root", str(root), "run"]}))

        def check_case(receipt_mode: str, expected_cli: str, hosting_hook):
            (root / "boot-installation.json").write_text(json.dumps({"mode": receipt_mode, "config": str(boot_cfg)}))
            with mock.patch("covey.service.install.extensions.hook", return_value=hosting_hook), \
                    mock.patch.object(doctor, "manager_health", return_value={"process": identity, "lag": 0}), \
                    mock.patch.object(doctor, "manager_argv", return_value=[sys.executable, "-B", str(old_mgr), "--root", str(root), "run"]), \
                    mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}):
                found = doctor.diagnose(root, check_events=False)
            self.assertEqual(found["release_lag"]["boot_mode"], expected_cli)
            text = "\n".join(doctor_words.lines(found, root=str(root), states={manifest["id"]: str(state)}))
            match = re.search(r"重写开机配置：(python3 -B [^\n（]+)", text)
            self.assertIsNotNone(match, text)
            cmd = shlex.split(match.group(1))
            cli_args = cmd[3:]  # strip "python3 -B <script>"
            parser, _, _ = install.build_parser(hosting=hosting_hook)
            parsed = parser.parse_args(cli_args)
            self.assertEqual(parsed.mode, expected_cli)
            self.assertEqual(parsed.root, root)
            self.assertNotIn(f"--mode {receipt_mode}", text)
            # Raw receipt mode itself is rejected by covey_service_install.py when it differs from expected_cli.
            with mock.patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as bad:
                parser.parse_args(["--root", str(root), "--mode", receipt_mode])
            self.assertEqual(bad.exception.code, 2)

        check_case("acme-pid1-python-hook", "acme-pid1", fake_hosting)
        check_case("systemd-user", "systemd", None)

        # When an active service_hosting extension is enabled, also verify its real "<ext_mode>-python-hook" mapping.
        live_hosting = extensions.hook("service_hosting")
        live_modes = getattr(live_hosting, "MODES", {}) if live_hosting is not None else {}
        if live_modes:
            ext_mode = next(iter(live_modes))
            check_case(f"{ext_mode}-python-hook", ext_mode, live_hosting)


class SelfUpgradeLogTests(unittest.TestCase):
    def test_two_upgrades_of_one_data_home_in_one_second_write_two_logs(self):
        from covey.app.panels import self_upgrade
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())) / "deploy-runs"
        first = self_upgrade.fresh(parent, "20261202-050000-auto")
        second = self_upgrade.fresh(parent, "20261202-050000-auto")
        third = self_upgrade.fresh(parent, "20261202-050000-auto")
        self.assertEqual([first.name, second.name, third.name],
                         ["20261202-050000-auto", "20261202-050000-auto-2", "20261202-050000-auto-3"])
        self.assertTrue(all(path.is_dir() for path in (first, second, third)))

    def test_the_upgrader_a_bot_goes_by(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = home / "state"
        state.mkdir()
        self.assertIsNone(upgrader.used(home, state))
        (home / upgrader.NAME).write_text("{}")
        self.assertEqual(upgrader.used(home, state), home / upgrader.NAME)
        (state / upgrader.NAME).write_text("{}")
        self.assertEqual(upgrader.used(home, state), state / upgrader.NAME)
        self.assertEqual(upgrader.used(home), home / upgrader.NAME)


if __name__ == "__main__":
    unittest.main()
