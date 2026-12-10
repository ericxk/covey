#!/usr/bin/env python3
"""Mac Use 插件的按需 NDJSON JSON-RPC 2.0 运行时：设置页 ``mac_use``（``workbench.view`` / ``workbench.action``）。

- 自动列出 devices.json 里的 Mac（自检记下是 Darwin 的，或名字带 mac 的），每台一行：静默档、在线和锁屏状态、浏览器偏好；
  行内能改浏览器、选窗口提示词、是不是办公主力机，能单独重查；页头选默认用哪台开网页。
- 一台 Mac 都没有时静默待命：不连 ssh、不跑自检、不报红，只给“添加一台 Mac”的表单和 Mac 那一侧要做的几步。
- 添加 Mac：填设备名、Mac 用户名和隧道端口，跑随包 ``mac_use.py setup --register``（专用钥匙、ssh 别名、登记设备），
  之后页面展示开发机公钥和 Mac 侧步骤。

偏好直接读写 ``<数据根>/plugins/config/mac-use.json``（以 importlib 加载随包 ``mac_use.py`` 的同一套读写）；连 Mac 的事
（自检、接入）以子进程跑 ``mac_use.py``，HOME 换成宿主给的真实家目录（``COVEY_USER_HOME``），和话题里 Agent 跑的是同一套
命令和 ssh 配置。自检放后台、按设备缓存 60 秒，单次请求不撞宿主 15 / 20 秒的上限。只用标准库，不导入 covey.*。
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import os
import pwd
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping

VERSION = "1.0.0"
PLUGIN_ID = "mac-use"
PAGE_ID = "mac_use"
RPC_WORKERS = 4
VIEW_BUDGET_BYTES = 28 * 1024

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INTERNAL = -32603

PLUGIN_ROOT = Path(__file__).resolve().parent
MAC_USE = PLUGIN_ROOT / "skills" / "covey-mac-use" / "scripts" / "mac_use.py"

DOCTOR_MAX_AGE = 60.0        # 自检结果超过这么久，打开设置页时后台重查
DOCTOR_TIMEOUT = 150.0       # 一台 Mac 的自检最多跑多久（不在线时要等 ssh 超时）
VIEW_WAIT = 6.0              # workbench.view 最多等自检这么久（宿主上限 15 秒）
RECHECK_WAIT = 12.0          # 「重新检查」最多等这么久（宿主上限 20 秒）
SETUP_TIMEOUT = 18.0         # 添加 Mac 最多等这么久（生成钥匙、写 ssh 别名、登记设备都在本机）

APP_OPTIONS = [
    {"value": "auto", "label": "自动挑开着的"},
    {"value": "Google Chrome", "label": "Chrome"},
    {"value": "Microsoft Edge", "label": "Edge"},
    {"value": "Brave Browser", "label": "Brave"},
]
WORKSTATION_OPTIONS = [
    {"value": "yes", "label": "是：平时在用，只做后台静默操作"},
    {"value": "no", "label": "否：闲置常开的 Mac"},
]
CHECK_LABELS = {"device": "设备登记", "ssh": "经 ssh 连接", "browser": "浏览器", "window": "浏览器窗口",
                "js": "页面 JS", "screen": "截图权限"}


def _load_cli():
    """以 importlib 加载随包 mac_use.py（python -I 下不能裸导入同目录模块）；先登记进 sys.modules，dataclass 要按模块名找它。"""
    spec = importlib.util.spec_from_file_location("covey_mac_use_cli", MAC_USE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cli = _load_cli()


class _RpcErr(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _log(msg: str) -> None:
    sys.stderr.write(f"[mac-use] {msg}\n")
    sys.stderr.flush()


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fail(code: str, text: str) -> dict[str, Any]:
    return {"ok": False, "error_code": code, "error_text": text}


class MacCli:
    """以子进程跑随包的 mac_use.py；超时按进程组停掉，返回 (退出码, JSON 输出)。"""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)

    def run(self, args: list[str], timeout: float) -> tuple[int, dict | None]:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(MAC_USE), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=self.env, start_new_session=True,
        )
        try:
            out, _err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError as exc:
                _log(f"stop mac_use.py {args[0]} failed: {exc}")
            proc.communicate()
            return 124, None
        out = (out or "").strip()
        try:
            body = json.loads(out[out.find("{"):]) if "{" in out else None
        except ValueError:
            body = None
        return proc.returncode, body if isinstance(body, dict) else None


class DeviceDoctors:
    """每台 Mac 一份后台自检（``mac_use.py browser doctor --device <别名>``），缓存最近一次结果。"""

    def __init__(self, runner: MacCli) -> None:
        self.runner = runner
        self.lock = threading.Lock()
        self.reports: dict[str, dict] = {}
        self.checked: dict[str, float] = {}
        self.threads: dict[str, threading.Thread] = {}

    def refresh(self, aliases: list[str], force: bool = False, wait: float = 0.0) -> None:
        started = []
        with self.lock:
            for alias in aliases:
                stale = force or alias not in self.reports or time.time() - self.checked.get(alias, 0) > DOCTOR_MAX_AGE
                if stale and alias not in self.threads:
                    thread = threading.Thread(target=self._run, args=(alias,), name=f"mac-use-doctor-{alias}", daemon=True)
                    self.threads[alias] = thread
                    thread.start()
                if alias in self.threads:
                    started.append(self.threads[alias])
        deadline = time.monotonic() + wait
        for thread in started:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _run(self, alias: str) -> None:
        try:
            code, body = self.runner.run(["browser", "doctor", "--device", alias, "--json", "--no-screenshot"],
                                         DOCTOR_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - 一台 Mac 的自检起不来只记在这一台上，不能一直挂着“检查中”
            _log(f"doctor {alias} failed: {type(exc).__name__}: {exc}")
            code, body = -1, None
        if body is None or not isinstance(body.get("checks"), list):
            body = {"ok": False, "device": alias, "screen": "unknown",
                    "checks": [{"key": "device", "title": "自检", "ok": False,
                                "detail": f"自检没跑完（退出码 {code}）", "fix": []}]}
        with self.lock:
            self.reports[alias] = body
            self.checked[alias] = time.time()
            self.threads.pop(alias, None)

    def snapshot(self, alias: str) -> tuple[dict | None, float, bool]:
        with self.lock:
            return self.reports.get(alias), self.checked.get(alias, 0.0), alias in self.threads


class MacUseRuntime:
    """JSON-RPC 分发和设置页。"""

    def __init__(self, out_stream: Any = None, environ: Mapping[str, str] | None = None) -> None:
        self._emit_lock = threading.Lock()
        self._out = out_stream if out_stream is not None else sys.stdout
        self._environ = dict(os.environ if environ is None else environ)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._initialized = False
        self._paths = None
        self._runner = MacCli(self._environ)
        self._doctors = DeviceDoctors(self._runner)

    # --- 帧收发 ---

    def _emit(self, frame: dict[str, Any]) -> None:
        raw = json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._emit_lock:
            self._out.write(raw)
            self._out.flush()

    # --- 握手 ---

    def _rpc_initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """记下数据根、状态目录和插件数据目录；不连 Mac、不起自检（打开设置页时才查）。"""
        data_home = str(params.get("data_home") or "").strip()
        state_dir = str(params.get("state_dir") or "").strip()
        data_dir = str(params.get("data_dir") or "").strip()
        env = dict(self._environ)
        env["HOME"] = self._environ.get("COVEY_USER_HOME") or pwd.getpwuid(os.getuid()).pw_dir
        if data_dir:
            env["COVEY_PLUGIN_DATA_DIR"] = data_dir
        if data_home:
            env["COVEY_DATA_HOME"] = data_home
        if state_dir:
            env["COVEY_STATE"] = state_dir
        with self._lock:
            if data_home and data_dir:
                self._paths = cli.Paths(Path(data_home), Path(state_dir) if state_dir else None, Path(data_dir))
            self._runner = MacCli(env)
            self._doctors = DeviceDoctors(self._runner)
            self._initialized = True
        return {"ok": True, "version": VERSION, "capabilities": ["settings_pages"]}

    # --- 设置页 ---

    def _home(self) -> Path:
        return Path(self._runner.env["HOME"])

    def _device_row(self, mac, prefs, report: dict | None, running: bool, default: str) -> dict[str, Any]:
        bits = ["静默档"]
        if report is None:
            badge, tone = ("检查中", "run") if running else ("待检查", "stop")
        elif report.get("ok"):
            badge, tone = "能用", "done"
            bits.append(f"在线 · {cli.SCREEN_WORDS.get(report.get('screen'), '看不出锁屏状态')}")
            window = report.get("window") or {}
            if window.get("title"):
                bits.append(f"窗口「{_clip(window['title'], 30)}」")
        else:
            failed = next((c for c in report.get("checks") or () if c.get("ok") is False), {})
            badge, tone = "没就绪", "fail"
            label = CHECK_LABELS.get(str(failed.get("key")), "自检")
            fix = next((line for line in failed.get("fix") or () if not str(line).endswith("：")), "")
            bits.append(f"{label}：{_clip(failed.get('detail'), 80)}" + (f" → {_clip(fix, 90)}" if fix else ""))
        if not mac.writable:
            badge, tone = "只读设备", "warn"
        app = next(o["label"] for o in APP_OPTIONS if o["value"] == prefs.app)
        bits.append(f"浏览器 {app}" + (f" · 选窗口提示「{_clip(prefs.window_hint, 20)}」" if prefs.window_hint else ""))
        bits.append("办公主力机" if prefs.is_workstation else "闲置常开")
        title = f"{mac.title}（{mac.alias}）" + (" · 默认" if mac.alias == default else "")
        return {
            "id": mac.alias, "title": title, "subtitle": " · ".join(bits), "badge": badge, "tone": tone,
            "actions": [
                {"action_id": "check_device", "label": "重新检查"},
                {"action_id": "edit_prefs", "label": "浏览器偏好", "submit_label": "保存", "fields": [
                    {"name": "app", "label": "用哪个浏览器", "type": "select", "value": prefs.app, "options": APP_OPTIONS},
                    {"name": "window_hint", "label": "选窗口提示词", "type": "text", "value": prefs.window_hint,
                     "placeholder": "工作窗口常开网址或标题里的一段字（可空）"},
                    {"name": "is_workstation", "label": "这是办公主力机吗", "type": "select",
                     "value": "yes" if prefs.is_workstation else "no", "options": WORKSTATION_OPTIONS},
                ]},
            ],
        }

    def _add_form(self) -> dict[str, Any]:
        return {"action_id": "setup_mac", "submit_label": "生成钥匙并登记", "fields": [
            {"name": "alias", "label": "设备名（也是 ssh 别名）", "type": "text", "value": cli.DEFAULT_ALIAS,
             "required": True, "placeholder": "小写字母开头，如 office-mac"},
            {"name": "mac_user", "label": "Mac 用户名", "type": "text", "required": True,
             "placeholder": "在 Mac 终端运行 whoami 看到的名字"},
            {"name": "port", "label": "开发机上的隧道端口", "type": "text", "value": str(cli.DEFAULT_PORT),
             "placeholder": "Mac 那边 RemoteForward 用的端口"},
        ]}

    def _rpc_workbench_view(self, params: Mapping[str, Any]) -> dict[str, Any]:
        entry_id = str(params.get("entry_id") or PAGE_ID).strip() or PAGE_ID
        if entry_id != PAGE_ID:
            raise _RpcErr(ERR_INVALID_REQUEST, f"未知设置页：{entry_id}")
        paths = self._paths
        if paths is None:
            return {"ok": True, "title": "Mac Use", "summary": "插件没拿到 Covey 数据根",
                    "sections": [{"id": "no_data", "kind": "notice", "tone": "warn",
                                  "text": "这个插件要读 devices.json 和自己的配置：重新安装并允许它读本机 Covey 数据后再打开。"}]}
        try:
            cfg = cli.load_config(paths)
            macs = cli.mac_devices(paths, cfg)
        except cli.Problem as exc:
            return {"ok": True, "title": "Mac Use", "summary": str(exc),
                    "sections": [{"id": "broken", "kind": "notice", "tone": "fail", "text": _clip(f"{exc} {' '.join(exc.fix)}", 400)}]}
        key = cli.public_key(self._home())
        if not macs:
            return self._standby_view(key)
        aliases = [m.alias for m in macs]
        fresh = [a for a in aliases if self._doctors.snapshot(a)[0] is None]
        self._doctors.refresh(aliases, wait=VIEW_WAIT if fresh else 0.0)
        default = cli.default_alias(cfg, macs)
        items, not_ready, checking = [], [], False
        for mac in macs:
            report, _at, running = self._doctors.snapshot(mac.alias)
            checking = checking or running
            if not (report and report.get("ok")):
                not_ready.append(mac)
            items.append(self._device_row(mac, cfg.prefs(mac.alias), report, running, default))
        ready = len(macs) - len(not_ready)
        summary = f"{ready} 台能用 / 共 {len(macs)} 台" + (" · 正在检查" if checking else "")
        sections: list[dict[str, Any]] = [{
            "id": "overview", "kind": "fields", "fields": [
                {"key": "overview", "type": "status", "label": "Mac 设备", "status_text": summary,
                 "tone": "done" if ready else ("run" if checking else "fail"),
                 "description": "静默档：在 Mac 的浏览器里后台开临时标签页读网页、截图，不抢前台、不拷贝证书",
                 "button_label": "重新检查全部", "button_action_id": "recheck"},
                {"key": "default_browser_device", "type": "select", "label": "默认用哪台 Mac 开网页", "value": default,
                 "options": [{"value": m.alias, "label": f"{m.title}（{m.alias}）"} for m in macs],
                 "description": "别的插件转交过来、或话题里没指定设备时用它"},
            ],
        }, {
            "id": "devices", "kind": "managed_list", "title": "已接入的 Mac",
            "description": "从 devices.json 自动找出的 Mac；一期都是静默档，桌面操控档在下一版",
            "add": self._add_form(), "items": items,
        }]
        if key:
            sections.append({"id": "key", "kind": "fields", "title": "开发机公钥", "fields": [
                {"key": "public_key", "type": "status", "label": "加到 Mac 的 ~/.ssh/authorized_keys", "tone": "done",
                 "status_text": "已生成", "description": key}]})
        if not_ready:
            # Mac 侧步骤里的隧道端口按第一台没就绪的 Mac 接入时填的写；页面不渲染 Markdown，去掉反引号
            steps = cli.mac_steps(cfg.prefs(not_ready[0].alias).port, key)[1:]
            sections.append({"id": "steps", "kind": "notice", "tone": "info",
                             "text": f"{not_ready[0].alias} 还没就绪时，Mac 上要做一次：" + " ".join(steps).replace("`", "")})
        return self._fit_budget({"ok": True, "title": "Mac Use", "summary": summary, "sections": sections})

    def _standby_view(self, key: str) -> dict[str, Any]:
        """一台 Mac 都没有：静默待命，不连 ssh、不跑自检、不报红，只给添加表单和步骤。"""
        sections: list[dict[str, Any]] = [
            {"id": "overview", "kind": "fields", "fields": [
                {"key": "overview", "type": "status", "label": "Mac 设备", "status_text": "未接入", "tone": "stop",
                 "description": "需要打开要本机证书的网页、或想让 Covey 用你的 Mac 时，在下面添加一台；不接不影响别的功能"}]},
            {"id": "devices", "kind": "managed_list", "title": "已接入的 Mac", "add": self._add_form(), "items": [],
             "empty_text": "还没有找到 Mac 设备。填 Mac 用户名添加：在开发机生成专用钥匙、写 ssh 别名并登记设备"},
            {"id": "steps", "kind": "notice", "tone": "info",
             "text": "约 3 分钟：添加后按页面给的步骤在 Mac 上打开远程登录、加开发机公钥、挂反向隧道、"
                     "在浏览器里勾上「允许 Apple 事件中的 JavaScript」，再点「重新检查」。不用给辅助功能或完全磁盘访问。"},
        ]
        if key:
            sections.insert(2, {"id": "key", "kind": "fields", "title": "开发机公钥", "fields": [
                {"key": "public_key", "type": "status", "label": "加到 Mac 的 ~/.ssh/authorized_keys", "tone": "done",
                 "status_text": "已生成", "description": key}]})
        return {"ok": True, "title": "Mac Use", "summary": "还没有接入 Mac", "sections": sections}

    @staticmethod
    def _fit_budget(view: dict[str, Any]) -> dict[str, Any]:
        """超出 28 KiB 时先去掉操作步骤提示，再把每台设备的说明截短。"""
        def size() -> int:
            return len(json.dumps(view, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        if size() > VIEW_BUDGET_BYTES:
            view["sections"] = [s for s in view["sections"] if s.get("kind") != "notice"]
        if size() > VIEW_BUDGET_BYTES:
            for sec in view["sections"]:
                for item in sec.get("items") or ():
                    item["subtitle"] = _clip(item.get("subtitle"), 60)
        return view

    def _rpc_workbench_action(self, params: Mapping[str, Any]) -> dict[str, Any]:
        entry_id = str(params.get("entry_id") or PAGE_ID).strip() or PAGE_ID
        if entry_id != PAGE_ID:
            return _fail("invalid_entry", f"未知设置页：{entry_id}")
        if self._paths is None:
            return _fail("no_data_home", "插件没拿到 Covey 数据根")
        action_id = str(params.get("action_id") or "").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), Mapping) else {}
        handlers = {
            "recheck": self._action_recheck,
            "check_device": self._action_check_device,
            "set_default_browser_device": self._action_set_default,
            "edit_prefs": self._action_edit_prefs,
            "setup_mac": self._action_setup_mac,
        }
        handler = handlers.get(action_id)
        if handler is None:
            return _fail("unknown_action", f"不支持的操作：{action_id}")
        try:
            return handler(payload)
        except cli.Problem as exc:
            return _fail(exc.error_code, _clip(f"{exc} {' '.join(exc.fix[:1])}", 300))

    def _macs(self) -> list[str]:
        return [m.alias for m in cli.mac_devices(self._paths, cli.load_config(self._paths))]

    def _action_recheck(self, _payload: Mapping[str, Any]) -> dict[str, Any]:
        aliases = self._macs()
        if not aliases:
            return {"ok": True, "toast": "还没有接入 Mac"}
        self._doctors.refresh(aliases, force=True, wait=RECHECK_WAIT)
        waiting = [a for a in aliases if self._doctors.snapshot(a)[2]]
        return {"ok": True, "toast": f"{'、'.join(waiting)} 还在查，过一会儿点刷新看结果" if waiting else "已重新检查"}

    def _action_check_device(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        alias = str(payload.get("id") or "")
        if alias not in self._macs():
            return _fail("unknown_device", f"没有找到 Mac 设备 {alias}")
        self._doctors.refresh([alias], force=True, wait=RECHECK_WAIT)
        return {"ok": True, "toast": "还在查，过一会儿点刷新看结果" if self._doctors.snapshot(alias)[2] else f"已重新检查 {alias}"}

    def _action_set_default(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        alias = str(payload.get("value") or "")
        if alias not in self._macs():
            return _fail("unknown_device", f"没有找到 Mac 设备 {alias}")
        cli.save_default_device(self._paths, alias)
        return {"ok": True, "toast": f"默认用 {alias} 开网页"}

    def _action_edit_prefs(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        alias = str(payload.get("id") or "")
        app = str(payload.get("app") or "auto").strip()
        hint = str(payload.get("window_hint") or "").strip()
        workstation = str(payload.get("is_workstation") or "")
        if alias not in self._macs():
            return _fail("unknown_device", f"没有找到 Mac 设备 {alias}")
        if app not in cli.APPS:
            return _fail("invalid_value", "浏览器只能选自动、Chrome、Edge 或 Brave")
        if cli.CONTROL_RE.search(hint) or len(hint) > 80:
            return _fail("invalid_value", "选窗口提示词最多 80 个字，不能有换行")
        if workstation not in ("yes", "no"):
            return _fail("invalid_value", "办公主力机只能选是或否")
        cli.save_device_prefs(self._paths, alias, app=app, window_hint=hint, is_workstation=workstation == "yes")
        self._doctors.refresh([alias], force=True)
        return {"ok": True, "toast": f"已保存 {alias} 的浏览器偏好"}

    def _action_setup_mac(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        alias = str(payload.get("alias") or cli.DEFAULT_ALIAS).strip()
        user = str(payload.get("mac_user") or "").strip()
        port = str(payload.get("port") or cli.DEFAULT_PORT).strip()
        if not cli.ALIAS_RE.fullmatch(alias):
            return _fail("invalid_alias", "设备名要小写字母开头，只含小写字母、数字和短横线")
        if not cli.MAC_USER_RE.fullmatch(user):
            return _fail("invalid_mac_user", "Mac 用户名只能有字母、数字、点、下划线和短横线（在 Mac 终端运行 whoami 看）")
        if not port.isdigit() or not 1024 <= int(port) <= 65535:
            return _fail("invalid_port", "隧道端口要在 1024 到 65535 之间")
        code, body = self._runner.run(
            ["setup", "--device", alias, "--mac-user", user, "--port", port, "--register", "--json"], SETUP_TIMEOUT)
        if code != 0 or body is None or not body.get("ok"):
            why = (body or {}).get("message") or f"退出码 {code}"
            return _fail("setup_failed", _clip(f"接入没成功：{why}", 300))
        self._doctors.refresh([alias], force=True)
        return {"ok": True, "toast": f"已生成专用钥匙并登记 {alias}：按页面里的步骤配好 Mac 那一侧，再点重新检查"}

    # --- 分发与 NDJSON 循环 ---

    def handle_request(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return self._rpc_initialize(params)
        if not self._initialized:
            raise _RpcErr(ERR_INVALID_REQUEST, "插件尚未完成 initialize 握手")
        if method == "ping":
            return {"ok": True, "version": VERSION}
        handlers = {"workbench.view": self._rpc_workbench_view, "workbench.action": self._rpc_workbench_action}
        handler = handlers.get(method)
        if handler is None:
            raise _RpcErr(ERR_METHOD_NOT_FOUND, f"不支持的方法：{method}")
        return handler(params)

    def _dispatch(self, req_id: Any, method: str, params: Mapping[str, Any]) -> None:
        try:
            result = self.handle_request(method, params)
        except _RpcErr as exc:
            self._emit({"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # noqa: BLE001 - 单个请求出错只回错误帧，不拖垮运行时
            _log(f"request {method} failed: {type(exc).__name__}: {exc}")
            self._emit({"jsonrpc": "2.0", "id": req_id, "error": {"code": ERR_INTERNAL, "message": str(exc)}})
        else:
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": result})

    def serve_stream(self, stream: Any) -> int:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=RPC_WORKERS, thread_name_prefix="mac-use-rpc")
        try:
            while not self._stop_event.is_set():
                line = stream.readline()
                if not line:
                    break
                text = line.strip()
                if not text:
                    continue
                try:
                    frame = json.loads(text)
                except ValueError:
                    self._emit({"jsonrpc": "2.0", "id": None, "error": {"code": ERR_PARSE, "message": "请求不是合法 JSON"}})
                    continue
                if not isinstance(frame, dict):
                    self._emit({"jsonrpc": "2.0", "id": None,
                                "error": {"code": ERR_INVALID_REQUEST, "message": "JSON-RPC 帧必须是对象"}})
                    continue
                method = frame.get("method")
                req_id = frame.get("id")
                params = frame.get("params") if isinstance(frame.get("params"), Mapping) else {}
                if not isinstance(method, str) or not method.strip():
                    if req_id is not None:
                        self._emit({"jsonrpc": "2.0", "id": req_id,
                                    "error": {"code": ERR_INVALID_REQUEST, "message": "缺少合法 method 字段"}})
                    continue
                if req_id is None:
                    if method == "shutdown":
                        break
                    continue
                if method in ("initialize", "ping"):
                    self._dispatch(req_id, method, params)
                else:
                    pool.submit(self._dispatch, req_id, method, params)
        finally:
            self._stop_event.set()
            pool.shutdown(wait=False, cancel_futures=True)
        return 0


def main() -> int:
    rpc_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    rpc_out = os.fdopen(rpc_fd, "w", encoding="utf-8", buffering=1)
    runtime = MacUseRuntime(out_stream=rpc_out)

    def _on_signal(_signum: int, _frame: Any) -> None:
        runtime._stop_event.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    try:
        return runtime.serve_stream(sys.stdin)
    finally:
        rpc_out.close()


if __name__ == "__main__":
    raise SystemExit(main())
