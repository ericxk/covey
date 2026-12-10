"""Mac Use 运行时（run.py）：握手、设置页的多设备视图、静默待命和几个动作。

连 Mac 的自检和接入都经 ``MacCli.run`` 起子进程跑 mac_use.py：这里把它换成假的，只看运行时怎么调、页面怎么画。
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parent.parent


def load_runtime():
    spec = importlib.util.spec_from_file_location("mac_use_runtime_under_test", PACKAGE / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def doctor_ok(alias, screen="active"):
    return {"ok": True, "device": alias, "screen": screen, "window": {"id": 22, "title": "内网首页"},
            "checks": [{"key": "device", "title": "设备登记", "ok": True, "detail": "", "fix": []}]}


def doctor_bad(alias):
    return {"ok": False, "device": alias, "screen": "unknown", "window": None, "checks": [
        {"key": "device", "title": "设备登记", "ok": True, "detail": "", "fix": []},
        {"key": "ssh", "title": "经 ssh 连接", "ok": False, "detail": "反向隧道 127.0.0.1:2222 没有在监听",
         "fix": ["开发机 127.0.0.1:2222 没有在监听：", "在 Mac 终端重新 ssh 连一次开发机"]}]}


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        self.rt_mod = load_runtime()
        made = tempfile.TemporaryDirectory(prefix="mac-use-rt-")
        self.addCleanup(made.cleanup)
        self.tmp = Path(made.name)
        self.data = self.tmp / "data"
        self.state_dir = self.tmp / "state"
        self.home = self.tmp / "home"
        (self.home / ".ssh").mkdir(parents=True)
        self.data.mkdir()
        self.calls: list[list[str]] = []
        self.doctor = {"office-mac": doctor_ok("office-mac"), "macmini": doctor_bad("macmini")}
        self.out = io.StringIO()
        self.rt = self.rt_mod.MacUseRuntime(out_stream=self.out, environ={"PATH": "/usr/bin:/bin",
                                                                            "COVEY_USER_HOME": str(self.home)})
        patcher = mock.patch.object(self.rt_mod.MacCli, "run", autospec=True, side_effect=self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, runner, args, timeout):
        self.calls.append(list(args))
        if args[:2] == ["browser", "doctor"]:
            alias = args[args.index("--device") + 1]
            return 0, self.doctor.get(alias, doctor_bad(alias))
        if args[0] == "setup":
            alias = args[args.index("--device") + 1]
            return 0, {"ok": True, "device": alias, "done": [], "public_key": "ssh-ed25519 AAAATESTKEY covey-mac-use",
                       "mac_steps": []}
        raise AssertionError(args)

    def write_devices(self, devices, profiles=None):
        (self.data / "devices.json").write_text(json.dumps({"schema": 1, "devices": devices}), encoding="utf-8")
        for alias, os_name in (profiles or {}).items():
            folder = self.state_dir / "devices" / alias
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "profile.json").write_text(json.dumps({"os": os_name}), encoding="utf-8")

    def init(self, **extra):
        params = {"protocol": 1, "plugin_id": "mac-use", "version": "1.0.0", "data_dir": str(self.tmp / "plugin-data"),
                  "config": {}, "secrets": {}, "connections": {}, "data_home": str(self.data),
                  "state_dir": str(self.state_dir)}
        params.update(extra)
        return self.rt.handle_request("initialize", params)

    def view(self):
        return self.rt.handle_request("workbench.view", {"entry_id": "mac_use"})

    def act(self, action_id, **payload):
        return self.rt.handle_request("workbench.action", {"entry_id": "mac_use", "action_id": action_id,
                                                           "payload": payload})

    def wait_doctors(self):
        for _ in range(200):
            if not self.rt._doctors.threads:
                return
            time.sleep(0.01)

    @staticmethod
    def section(view, sid):
        return next(s for s in view["sections"] if s["id"] == sid)


class HandshakeTest(RuntimeFixture):
    def test_initialize_ping_and_unknown_method(self):
        with self.assertRaises(self.rt_mod._RpcErr):
            self.rt.handle_request("ping", {})
        res = self.init()
        self.assertTrue(res["ok"])
        self.assertEqual(res["capabilities"], ["settings_pages"])
        self.assertEqual(self.rt.handle_request("ping", {})["version"], "1.0.0")
        with self.assertRaises(self.rt_mod._RpcErr) as caught:
            self.rt.handle_request("nope", {})
        self.assertEqual(caught.exception.code, self.rt_mod.ERR_METHOD_NOT_FOUND)
        self.assertEqual(self.calls, [])                                   # 握手不连 Mac

    def test_cli_env_uses_the_real_home_and_the_host_paths(self):
        self.init()
        env = self.rt._runner.env
        self.assertEqual(env["HOME"], str(self.home))
        self.assertEqual(env["COVEY_DATA_HOME"], str(self.data))
        self.assertEqual(env["COVEY_STATE"], str(self.state_dir))
        self.assertEqual(env["COVEY_PLUGIN_DATA_DIR"], str(self.tmp / "plugin-data"))

    def test_without_local_data_the_page_says_so(self):
        self.init(data_home="", state_dir="")
        view = self.view()
        self.assertEqual(view["sections"][0]["kind"], "notice")
        self.assertFalse(self.act("recheck")["ok"])

    def test_serve_stream_round_trip(self):
        frames = [{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
                  {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"data_dir": str(self.tmp / "d")}},
                  {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}}]
        stream = io.StringIO("".join(json.dumps(f) + "\n" for f in frames) + "{bad\n"
                             + json.dumps({"jsonrpc": "2.0", "method": "shutdown", "params": {}}) + "\n")
        self.assertEqual(self.rt.serve_stream(stream), 0)
        replies = [json.loads(line) for line in self.out.getvalue().splitlines()]
        by_id = {r.get("id"): r for r in replies}
        self.assertIn("error", by_id[1])
        self.assertTrue(by_id[2]["result"]["ok"])
        self.assertTrue(by_id[3]["result"]["ok"])
        self.assertEqual(by_id[None]["error"]["code"], self.rt_mod.ERR_PARSE)


class StandbyTest(RuntimeFixture):
    def test_no_mac_means_quiet_standby(self):
        self.write_devices({"testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"}},
                           profiles={"testbox": "Linux"})
        self.init()
        view = self.view()
        overview = self.section(view, "overview")["fields"][0]
        self.assertEqual((overview["status_text"], overview["tone"]), ("未接入", "stop"))
        devices = self.section(view, "devices")
        self.assertEqual(devices["items"], [])
        self.assertEqual(devices["add"]["action_id"], "setup_mac")
        self.assertNotIn("fail", json.dumps(view, ensure_ascii=False))
        self.assertEqual(self.calls, [])                                   # 不连 ssh、不跑自检
        self.assertEqual(self.act("recheck"), {"ok": True, "toast": "还没有接入 Mac"})
        self.assertEqual(self.calls, [])

    def test_public_key_shows_once_made(self):
        (self.home / ".ssh" / "covey_office_mac.pub").write_text("ssh-ed25519 AAAATESTKEY covey-mac-use\n")
        (self.home / ".ssh" / "covey_office_mac").write_text("PRIVATE-TEST-ONLY\n")
        self.init()
        text = json.dumps(self.view(), ensure_ascii=False)
        self.assertIn("ssh-ed25519 AAAATESTKEY", text)
        self.assertNotIn("PRIVATE-TEST-ONLY", text)


class DevicesViewTest(RuntimeFixture):
    def setUp(self):
        super().setUp()
        self.write_devices({
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"},
            "macmini": {"title": "家里", "ssh": {"host": "macmini"}, "access": "write"},
            "testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"},
        }, profiles={"macmini": "Darwin", "testbox": "Linux"})
        self.init()

    def test_lists_every_mac_with_its_own_check(self):
        view = self.view()
        self.wait_doctors()
        view = self.view()
        items = {item["id"]: item for item in self.section(view, "devices")["items"]}
        self.assertEqual(sorted(items), ["macmini", "office-mac"])
        self.assertEqual((items["office-mac"]["badge"], items["office-mac"]["tone"]), ("能用", "done"))
        self.assertIn("静默档", items["office-mac"]["subtitle"])
        self.assertIn("办公主力机", items["office-mac"]["subtitle"])
        self.assertIn("默认", items["office-mac"]["title"])
        self.assertEqual((items["macmini"]["badge"], items["macmini"]["tone"]), ("没就绪", "fail"))
        self.assertIn("在 Mac 终端重新 ssh", items["macmini"]["subtitle"])
        self.assertEqual({a["action_id"] for a in items["macmini"]["actions"]}, {"check_device", "edit_prefs"})
        default = self.section(view, "overview")["fields"][1]
        self.assertEqual((default["key"], default["value"]), ("default_browser_device", "office-mac"))
        self.assertEqual(self.section(view, "overview")["fields"][0]["status_text"], "1 台能用 / 共 2 台")
        steps = self.section(view, "steps")["text"]
        self.assertIn("RemoteForward 2222", steps)
        self.assertNotIn("`", steps)
        doctors = sorted(c[c.index("--device") + 1] for c in self.calls if c[:2] == ["browser", "doctor"])
        self.assertEqual(doctors, ["macmini", "office-mac"])
        self.assertTrue(all("--no-screenshot" in c for c in self.calls if c[:2] == ["browser", "doctor"]))
        self.assertLess(len(json.dumps(view, ensure_ascii=False).encode()), self.rt_mod.VIEW_BUDGET_BYTES)

    def test_checks_are_cached_and_recheck_forces(self):
        self.view()
        self.wait_doctors()
        self.view()
        self.wait_doctors()
        self.assertEqual(len([c for c in self.calls if c[:2] == ["browser", "doctor"]]), 2)
        self.assertEqual(self.act("check_device", id="macmini")["ok"], True)
        self.assertEqual(len([c for c in self.calls if c[:2] == ["browser", "doctor"]]), 3)
        self.assertFalse(self.act("check_device", id="testbox")["ok"])

    def test_default_and_prefs_save_to_the_standard_config(self):
        self.assertTrue(self.act("set_default_browser_device", key="default_browser_device", value="macmini")["ok"])
        self.assertFalse(self.act("set_default_browser_device", key="default_browser_device", value="testbox")["ok"])
        res = self.act("edit_prefs", section_id="devices", id="macmini", app="Microsoft Edge", window_hint="intra",
                       is_workstation="yes")
        self.assertTrue(res["ok"], res)
        saved = json.loads((self.data / "plugins" / "config" / "mac-use.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["default_browser_device"], "macmini")
        self.assertEqual(saved["devices"]["macmini"]["app"], "Microsoft Edge")
        self.assertTrue(saved["devices"]["macmini"]["is_workstation"])
        for bad in (dict(window_hint="a\nb"), dict(is_workstation="maybe"), dict(app="Terminal")):
            with self.subTest(bad=bad):
                payload = dict(section_id="devices", id="macmini", app="auto", window_hint="", is_workstation="no")
                payload.update(bad)
                self.assertFalse(self.act("edit_prefs", **payload)["ok"])
        self.wait_doctors()
        view = self.view()
        items = {item["id"]: item for item in self.section(view, "devices")["items"]}
        self.assertIn("默认", items["macmini"]["title"])
        self.assertIn("Edge", items["macmini"]["subtitle"])

    def test_setup_validates_then_runs_the_cli(self):
        for bad in (dict(alias="Bad", mac_user="alice"), dict(alias="office-mac", mac_user="a b"),
                    dict(alias="office-mac", mac_user="alice", port="22")):
            with self.subTest(bad=bad):
                self.assertFalse(self.act("setup_mac", section_id="devices", **bad)["ok"])
        self.assertFalse([c for c in self.calls if c[0] == "setup"])
        res = self.act("setup_mac", section_id="devices", alias="macbook", mac_user="alice", port="2299")
        self.assertTrue(res["ok"], res)
        setup = next(c for c in self.calls if c[0] == "setup")
        self.assertEqual(setup, ["setup", "--device", "macbook", "--mac-user", "alice", "--port", "2299", "--register",
                                 "--json"])

    def test_unknown_action_and_entry(self):
        self.assertEqual(self.act("nope")["error_code"], "unknown_action")
        res = self.rt.handle_request("workbench.action", {"entry_id": "other", "action_id": "recheck"})
        self.assertEqual(res["error_code"], "invalid_entry")


if __name__ == "__main__":
    unittest.main()
