#!/usr/bin/env python3
"""Mac Use：借已登记的 Mac 静默打开要本机证书的网页（读正文、截图、在页面里跑 JS）。

经 ``covey device run`` 在 Mac 上跑系统自带的 osascript（同目录 ``mac_browser.js``）：在用户开着的 Chrome / Edge /
Brave 窗口里后台开临时标签页，读完按标签 id 关掉，不把浏览器提到前台，不跨机拷贝证书或 Cookie。在线和锁屏只用只读的
``ioreg -n Root -d1`` 看，并且限时；不在 ssh 里问 System Events（非图形会话里它会一直卡到超时）。

命令：
  browser doctor|windows|read|shot|eval   静默档网页通道；--json 的字段和退出码是给别的插件转交用的稳定契约
  setup                                   开发机这一侧接入一台 Mac：专用钥匙、ssh 别名、登记设备
  devices                                 列出找到的 Mac 设备和各自的偏好

退出码：0 正常；1 命令用法错；2 页面被条件访问或设备证书拦截；3 要登录；4 Mac 链路或环境没就绪；5 浏览器运行失败。
配置在 ``<数据根>/plugins/config/mac-use.json``，锁按设备放在插件数据目录下。只用标准库，不导入 covey.*。
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path

VERSION = "1.0.0"
PLUGIN_ID = "mac-use"
MAC_SCRIPT = Path(__file__).resolve().with_name("mac_browser.js")

EXIT_OK, EXIT_USAGE, EXIT_BLOCKED, EXIT_LOGIN, EXIT_SETUP, EXIT_BROWSER = 0, 1, 2, 3, 4, 5
STATUS_EXIT = {"ok": EXIT_OK, "blocked": EXIT_BLOCKED, "login": EXIT_LOGIN}

DEFAULT_ALIAS = "office-mac"         # 设置页向导默认登记的设备名，也是 ssh 别名
DEFAULT_PORT = 2222                  # 开发机上反向隧道的端口（转到 Mac 的 22）
KEY_NAME = "covey_office_mac"        # 开发机上专用的 ssh 钥匙 ~/.ssh/covey_office_mac；老的接入沿用同一把，不用重配 Mac
MODES = ("silent",)                  # 一期只有静默档；桌面操控档要 Mac 上的助手，在下一版
APPS = ("auto", "Google Chrome", "Microsoft Edge", "Brave Browser")   # 只认这几个 Chromium 浏览器，不让 osascript 碰别的 App
LOCK_WAIT = 90                       # 同一台 Mac 上别的话题在用浏览器时最多等多久
POLL = 1.0
TUNNEL_PROBE_SECONDS = 3             # 反向隧道端口没在听就马上说，不等 ssh 超时
IOREG_SECONDS = 8                    # ioreg 只读一层注册表，正常不到一秒
MAC_TMP = "/tmp/covey-mac-use"       # Mac 上放临时截图的地方，取回后删掉

ALIAS_RE = re.compile(r"[a-z][a-z0-9-]{0,23}")
MAC_USER_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
PLUGIN_REF_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
BLOCK_MARKS = ("conditionalaccess", "conditional access", "根据企业安全策略", "设备信息授权")
CERT_MARKS = ("客户端证书", "设备证书", "受信任设备", "certificate required", "client certificate")
LOGIN_WORDS = ("扫码登录", "请登录", "sign in to", "log in to")
LOGIN_URL_RE = re.compile(
    r"^https?://(?:(?:sso|login|passport|accounts|signin|auth)\.[^/]+|[^/]+/(?:login|signin|sign-in|sso|cas|saml|oauth2?/authorize))"
    r"(?:[/?#]|$)", re.I)
SCREEN_WORDS = {"active": "未锁屏", "locked": "已锁屏", "away": "屏幕前没人登录", "unknown": "看不出锁屏状态"}
STATUS_WORDS = {"ok": "正常打开", "blocked": "被条件访问或设备证书拦截", "login": "要登录"}


class Problem(Exception):
    """一件没做成的事：退出码、给调用方看的错误码和下一步怎么办。"""

    def __init__(self, message: str, code: int = EXIT_SETUP, error_code: str = "error", fix=()) -> None:
        super().__init__(message)
        self.code = code
        self.error_code = error_code
        self.fix = [str(line) for line in fix]
        self.device = ""          # 选定了哪台 Mac 之后出的错，记下是哪台（转交方要告诉用户哪台离线）


def say(text: str = "", err: bool = False) -> None:
    print(text, file=sys.stderr if err else sys.stdout, flush=True)


# ---------------------------------------------------------------- 路径

@dataclasses.dataclass(frozen=True)
class Paths:
    """数据根、状态目录（可没有）和本插件的数据目录：入口处定一次，之后都从这里拿。"""

    data_home: Path
    state_dir: Path | None
    plugin_data: Path

    @property
    def config_file(self) -> Path:
        return self.data_home / "plugins" / "config" / f"{PLUGIN_ID}.json"

    @property
    def devices_file(self) -> Path:
        custom = os.environ.get("COVEY_DEVICES_FILE", "").strip()
        return Path(custom).expanduser() if custom else self.data_home / "devices.json"


def find_paths() -> Paths:
    """数据根：COVEY_DATA_HOME，没有就按脚本装在 ``<数据根>/plugins/installed/mac-use/<版本>/…`` 里推出来。"""
    raw = os.environ.get("COVEY_DATA_HOME", "").strip()
    here = Path(__file__).resolve().parents
    if raw:
        home = Path(raw).expanduser()
    elif len(here) > 7 and here[5].name == "installed" and here[6].name == "plugins":
        home = here[7]
    else:
        raise Problem("找不到 Covey 的数据根", EXIT_SETUP, "no_data_home",
                      ["在 Covey 话题里运行，或用 COVEY_DATA_HOME 指向数据根。"])
    state = os.environ.get("COVEY_STATE", "").strip()
    data = os.environ.get("COVEY_PLUGIN_DATA_DIR", "").strip()
    return Paths(home, Path(state) if state else None,
                 Path(data) if data else home / "plugins" / "data" / PLUGIN_ID)


def write_private(path: Path, text: str) -> None:
    """0600 原子写：先写同目录临时文件再换名，读的人看不到写了一半的文件。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


@contextlib.contextmanager
def held(path: Path, wait: float, busy: str):
    """在 ``path`` 上拿排他锁，最多等 ``wait`` 秒；等不到就报 ``busy``。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                    raise Problem(f"{path.parent} 不支持文件锁（{exc.strerror}）", EXIT_SETUP, "lock_unsupported") from exc
                if time.monotonic() > deadline:
                    raise Problem(busy, EXIT_BROWSER, "busy", ["稍后再试；用户自己在这台 Mac 的浏览器上操作不受影响。"])
                time.sleep(POLL)
        yield
    finally:
        os.close(fd)


def device_lock(paths: Paths, alias: str, wait: float = LOCK_WAIT):
    """同一台 Mac 同时只让一个话题动浏览器；不同的 Mac 互不等。"""
    return held(paths.plugin_data / f"device-{alias}.lock", wait,
                f"另一个话题正在用 {alias} 上的浏览器，等了 {int(wait)} 秒还没用完")


# ---------------------------------------------------------------- 配置

@dataclasses.dataclass(frozen=True)
class DevicePrefs:
    """一台 Mac 的偏好：档位、浏览器、选窗口提示词、是不是平时在用的办公主力机，以及接入时填的 ssh 参数。"""

    alias: str
    mode: str = "silent"
    app: str = "auto"
    window_hint: str = ""
    is_workstation: bool = False
    mac_user: str = ""
    port: int = DEFAULT_PORT

    def to_json(self) -> dict:
        row = dataclasses.asdict(self)
        row.pop("alias")
        return row


def default_prefs(alias: str) -> DevicePrefs:
    return DevicePrefs(alias, is_workstation=alias == DEFAULT_ALIAS)


@dataclasses.dataclass(frozen=True)
class Config:
    default_browser_device: str
    devices: tuple[DevicePrefs, ...]

    def prefs(self, alias: str) -> DevicePrefs:
        return next((p for p in self.devices if p.alias == alias), default_prefs(alias))

    def to_json(self) -> dict:
        return {"default_browser_device": self.default_browser_device,
                "devices": {p.alias: p.to_json() for p in self.devices}}


def _prefs_from(alias: str, raw: dict) -> DevicePrefs:
    base = default_prefs(alias)
    hint = raw.get("window_hint")
    user = raw.get("mac_user")
    port = raw.get("port")
    return DevicePrefs(
        alias=alias,
        mode=raw.get("mode") if raw.get("mode") in MODES else base.mode,
        app=raw["app"] if raw.get("app") in APPS else base.app,
        window_hint=hint if isinstance(hint, str) and not CONTROL_RE.search(hint) and len(hint) <= 80 else base.window_hint,
        is_workstation=raw["is_workstation"] if isinstance(raw.get("is_workstation"), bool) else base.is_workstation,
        mac_user=user if isinstance(user, str) and MAC_USER_RE.fullmatch(user) else base.mac_user,
        port=port if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 else base.port,
    )


def load_config(paths: Paths) -> Config:
    """读 mac-use.json 并整理成 Config：没有就是默认值；手改坏了的字段回到默认值，整个文件不是 JSON 才报错。"""
    try:
        raw = json.loads(paths.config_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError) as exc:
        raise Problem(f"Mac Use 的配置 {paths.config_file} 读不了：{exc}", EXIT_SETUP, "bad_config",
                      ["在插件设置页重新保存一次，或手工改成合法 JSON。"]) from exc
    if not isinstance(raw, dict):
        raise Problem(f"Mac Use 的配置 {paths.config_file} 不是 JSON 对象", EXIT_SETUP, "bad_config")
    rows = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
    prefs = tuple(_prefs_from(alias, row) for alias, row in sorted(rows.items())
                  if ALIAS_RE.fullmatch(str(alias)) and isinstance(row, dict))
    default = raw.get("default_browser_device")
    return Config(default if isinstance(default, str) and ALIAS_RE.fullmatch(default) else "", prefs)


def update_config(paths: Paths, change) -> Config:
    """在插件数据目录的 config.lock 下读、改、原子写回 mac-use.json（清单没有 configuration，核心不会写这个文件）。"""
    with held(paths.plugin_data / "config.lock", 10, "Mac Use 的配置正被另一个进程写，稍后再试"):
        cfg = change(load_config(paths))
        write_private(paths.config_file, json.dumps(cfg.to_json(), ensure_ascii=False, indent=2) + "\n")
    return cfg


def save_device_prefs(paths: Paths, alias: str, **changes) -> Config:
    if not ALIAS_RE.fullmatch(alias):
        raise Problem(f"设备名 {alias!r} 不对", EXIT_USAGE, "bad_args")

    def change(cfg: Config) -> Config:
        merged = dataclasses.replace(cfg.prefs(alias), **changes)
        rest = tuple(p for p in cfg.devices if p.alias != alias)
        return Config(cfg.default_browser_device, tuple(sorted(rest + (merged,), key=lambda p: p.alias)))

    return update_config(paths, change)


def save_default_device(paths: Paths, alias: str) -> Config:
    if not ALIAS_RE.fullmatch(alias):
        raise Problem(f"设备名 {alias!r} 不对", EXIT_USAGE, "bad_args")
    return update_config(paths, lambda cfg: Config(alias, cfg.devices))


# ---------------------------------------------------------------- 找 Mac 设备

@dataclasses.dataclass(frozen=True)
class MacDevice:
    alias: str
    title: str
    ssh_host: str
    writable: bool
    os_name: str          # 设备自检记下的系统（Darwin）；从没自检过是空的


def read_devices(paths: Paths) -> dict:
    """devices.json 里的 devices 对象（只读）；没有这个文件就是空的。"""
    try:
        raw = json.loads(paths.devices_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Problem(f"devices.json 读不了：{exc}", EXIT_SETUP, "bad_devices",
                      ["在网页设置的「工作空间 › 常用设备」里改好设备清单。"]) from exc
    rows = raw.get("devices") if isinstance(raw, dict) else None
    return rows if isinstance(rows, dict) else {}


def profile_os(paths: Paths, alias: str) -> str:
    """设备上次自检记下的系统名（``<状态目录>/devices/<别名>/profile.json`` 的 os）；没记过是空的。"""
    if paths.state_dir is None:
        return ""
    try:
        profile = json.loads((paths.state_dir / "devices" / alias / "profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    name = profile.get("os") if isinstance(profile, dict) else ""
    return name if isinstance(name, str) else ""


def mac_devices(paths: Paths, cfg: Config) -> list[MacDevice]:
    """devices.json 里的 Mac：自检记下是 Darwin 的；没自检过的，名字或标题带 mac、或在 Mac Use 里配过的也算。"""
    configured = {p.alias for p in cfg.devices}
    found = []
    for alias, entry in sorted(read_devices(paths).items()):
        if not isinstance(entry, dict) or not ALIAS_RE.fullmatch(str(alias)):
            continue
        title = entry.get("title") if isinstance(entry.get("title"), str) else alias
        os_name = profile_os(paths, alias)
        guessed = alias in configured or "mac" in f"{alias} {title}".lower()
        if os_name != "Darwin" and (os_name or not guessed):
            continue
        ssh = entry.get("ssh") if isinstance(entry.get("ssh"), dict) else {}
        host = ssh.get("host") if isinstance(ssh.get("host"), str) and ssh.get("host") else alias
        found.append(MacDevice(alias, title, host, entry.get("access") == "write", os_name))
    return found


def default_alias(cfg: Config, macs: list[MacDevice]) -> str:
    """默认用哪台：设置里选的；没选就 office-mac；再没有就第一台。一台都没有是空的。"""
    names = [m.alias for m in macs]
    for alias in (cfg.default_browser_device, DEFAULT_ALIAS):
        if alias in names:
            return alias
    return names[0] if names else ""


def pick_device(paths: Paths, cfg: Config, alias: str = "") -> MacDevice:
    macs = mac_devices(paths, cfg)
    wanted = alias or default_alias(cfg, macs)
    found = next((m for m in macs if m.alias == wanted), None)
    if found is not None:
        return found
    if not wanted:
        raise Problem("还没有接入 Mac", EXIT_SETUP, "no_mac_device", setup_fix())
    if wanted in read_devices(paths):
        raise Problem(f"设备 {wanted} 不是 Mac（自检记下的系统是 {profile_os(paths, wanted) or '未知'}）", EXIT_SETUP,
                      "not_a_mac", ["换一台 Mac：mac_use.py devices 看找到了哪些。"])
    raise Problem(f"设备清单里没有 {wanted}", EXIT_SETUP, "device_not_registered", setup_fix(wanted))


# ---------------------------------------------------------------- 下一步怎么办

def public_key(home: Path) -> str:
    """开发机专用钥匙的公钥（只读 .pub，私钥从不读出）；还没生成时为空。"""
    pub = home / ".ssh" / f"{KEY_NAME}.pub"
    return pub.read_text(encoding="utf-8").strip() if pub.is_file() else ""


def setup_fix(alias: str = DEFAULT_ALIAS) -> list:
    return ["在网页工作台 设置 › 插件 › Mac Use 里填 Mac 用户名添加一台 Mac（约 3 分钟）。",
            f"也可以在开发机上运行：python3 {Path(__file__).resolve()} setup --device {alias} "
            "--mac-user <Mac 的用户名> --register"]


def mac_steps(port: int, key: str) -> list:
    """Mac 那一侧做一次的事：静默档只要远程登录、公钥、反向隧道和浏览器的 JS 开关，不要辅助功能、完全磁盘访问。"""
    return ["在 Mac 上做一次：",
            "1. 系统设置 › 通用 › 共享：打开「远程登录」。",
            f"2. Mac 的 ~/.ssh/config 里你连开发机的那段加两行 `RemoteForward {port} 127.0.0.1:22` 和 "
            "`ServerAliveInterval 30`，再重新 ssh 连一次开发机（`ssh -fN <别名>` 挂在后台最省心）。",
            "3. 把开发机公钥追加到 Mac 的 ~/.ssh/authorized_keys（这是公钥，不是秘密）："
            + (f"`echo '{key}' >> ~/.ssh/authorized_keys`" if key else "先在开发机运行 setup 生成。"),
            "4. 浏览器菜单勾上「允许 Apple 事件中的 JavaScript」：Chrome 在 查看 › 开发者，Edge 在 查看 › 开发人员。",
            "5. 回来点「重新检查」；Mac 上第一次弹「想要控制 …浏览器」时点允许。"]


def reach_fix(dev: MacDevice) -> list:
    return [f"开发机经 ssh 连不上 {dev.alias}：确认 Mac 醒着、远程登录开着；经反向隧道接的，那条 ssh 要一直连着。",
            f"开发机上可以直接试：ssh {dev.ssh_host} true"]


def tunnel_fix(port: int) -> list:
    return [f"开发机 127.0.0.1:{port} 没有在监听：Mac 那条带 RemoteForward 的 ssh 现在没连着这台开发机。",
            "在 Mac 终端重新 ssh 连一次开发机（`ssh -fN <你连开发机的别名>`）；出现 “remote port forwarding failed” "
            f"就是转发没成。确认连的是这台开发机（{socket.gethostname()}）。"]


def permission_fix() -> list:
    return ["Mac 上第一次从 ssh 控制浏览器会弹「sshd-keygen-wrapper（或 sshd-session）想要控制 …」，点「允许」；"
            "点过不允许的，到 系统设置 › 隐私与安全性 › 自动化 里勾上那个浏览器。"]


def js_fix() -> list:
    return ["Mac 的浏览器菜单里打开「允许 Apple 事件中的 JavaScript」：Chrome 在 查看 › 开发者，Edge 在 查看 › 开发人员"
            "（没有它只能读到标题和网址）。"]


def screen_fix() -> list:
    return ["截图要屏幕录制权限：Mac 上 系统设置 › 隐私与安全性 › 屏幕与系统录音 里打开 sshd-keygen-wrapper"
            "（不在列表里就点 +，按 ⌘⇧G 输入 /usr/libexec/sshd-keygen-wrapper）。只读正文用不到它。"]


def register_fix(dev: MacDevice) -> list:
    return [f"把 {dev.alias} 改成可写设备（osascript 不在只读设备的白名单里）：网页设置 › 工作空间 › 常用设备。"]


# ---------------------------------------------------------------- 经 covey device 用 Mac

def covey_cli(paths: Paths) -> str:
    """covey 命令：COVEY_BIN、PATH 里的 covey、数据根的 bin/covey。"""
    for item in (os.environ.get("COVEY_BIN", "").strip(), shutil.which("covey") or "",
                 str(paths.data_home / "bin" / "covey")):
        if item and Path(item).is_file() and os.access(item, os.X_OK):
            return item
    return ""


def loopback_port(host: str):
    """ssh 别名指向本机回环地址（经反向隧道）时返回端口；不是或看不出来时 None。"""
    try:
        done = subprocess.run(["ssh", "-G", host], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    conf = dict(line.split(" ", 1) for line in (done.stdout or "").splitlines() if " " in line)
    if conf.get("hostname", "").strip() not in ("127.0.0.1", "localhost", "::1"):
        return None
    with contextlib.suppress(ValueError):
        return int(conf.get("port", "22").strip())
    return None


def tunnel_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=TUNNEL_PROBE_SECONDS):
            return True
    except OSError:
        return False


def parse_screen(text: str) -> str:
    """``ioreg -n Root -d1`` 的输出 → active / locked / away / unknown。锁屏时根节点 IOConsoleLocked=Yes、
    控制台会话带 CGSSessionScreenIsLocked=Yes；没人登录在屏幕前时没有 kCGSSessionOnConsoleKey=Yes 的会话。"""
    if '"IOConsoleUsers"' not in text:
        return "unknown"
    if re.search(r'"IOConsoleLocked"\s*=\s*Yes', text) or '"CGSSessionScreenIsLocked"=Yes' in text:
        return "locked"
    if '"kCGSSessionOnConsoleKey"=Yes' not in text or '"kCGSessionLoginDoneKey"=No' in text:
        return "away"
    return "active"


class Device:
    """一台 Mac：run 一条命令、get 一个文件，都走 covey device（审计、护栏、谁能用都按核心的）。"""

    def __init__(self, paths: Paths, mac: MacDevice, prefs: DevicePrefs) -> None:
        self.mac_device = mac
        self.prefs = prefs
        self.alias = mac.alias
        self.cli = covey_cli(paths)

    def _covey(self, args: list, timeout: float):
        if not self.cli:
            raise Problem("找不到 covey 命令", EXIT_SETUP, "covey_missing",
                          ["在 Covey 话题里运行，或用 COVEY_BIN 指向 <数据根>/bin/covey。"])
        try:
            return subprocess.run([self.cli, "device", *args], capture_output=True, text=True, timeout=timeout + 30)
        except subprocess.TimeoutExpired as exc:
            raise Problem(f"covey device {args[0]} {int(timeout) + 30} 秒没返回", EXIT_SETUP, "device_offline",
                          reach_fix(self.mac_device)) from exc

    def run(self, argv: list, timeout: float = 60) -> dict:
        done = self._covey(["run", "--json", "--timeout", str(int(timeout)), self.alias, "--", *argv], timeout)
        try:
            body = json.loads((done.stdout or "").strip() or "{}")
        except ValueError:
            body = {}
        if isinstance(body, dict) and "code" in body:
            return body
        text = (done.stderr or done.stdout or "").strip()
        tail = ("…" + text[-400:]) if len(text) > 400 else text
        if done.returncode == 4:
            raise Problem(f"{self.alias} 没有答复：{tail}", EXIT_SETUP, "device_offline", reach_fix(self.mac_device))
        if done.returncode == 3:
            raise Problem(f"covey device 拦下了：{tail}", EXIT_SETUP, "device_refused", register_fix(self.mac_device))
        raise Problem(f"covey device run 失败（退出码 {done.returncode}）：{tail}", EXIT_SETUP, "device_error")

    def reach(self) -> str:
        """连得上就返回屏幕状态（active / locked / away / unknown）：经反向隧道的先 3 秒探端口，再跑只读的 ioreg。"""
        port = loopback_port(self.mac_device.ssh_host)
        if port is not None and not tunnel_open(port):
            raise Problem(f"{self.alias} 的反向隧道 127.0.0.1:{port} 没有在监听", EXIT_SETUP, "tunnel_down", tunnel_fix(port))
        body = self.run(["/usr/sbin/ioreg", "-n", "Root", "-d1"], IOREG_SECONDS)
        if body.get("timed_out"):
            raise Problem(f"{self.alias} 上 ioreg {IOREG_SECONDS} 秒没跑完", EXIT_SETUP, "device_offline",
                          reach_fix(self.mac_device))
        return parse_screen(body.get("out") or "") if body.get("code") == 0 else "unknown"

    def mac(self, action: str, limit: float = 60, **payload) -> dict:
        """在 Mac 上跑 mac_browser.js 的一个动作（最多 limit 秒），返回它打印的 JSON。"""
        payload.update(action=action, app=self.prefs.app, bundle="")
        body = self.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", MAC_SCRIPT.read_text(encoding="utf-8"),
                         json.dumps(payload, ensure_ascii=False)], limit)
        if body.get("timed_out"):
            raise Problem(f"Mac 上 {int(limit)} 秒没跑完（多半在等「想要控制浏览器」的授权）", EXIT_BROWSER, "mac_timeout",
                          permission_fix())
        out = (body.get("out") or "").strip()
        try:
            result = json.loads(out[out.find("{"):]) if "{" in out else None
        except ValueError:
            result = None
        if isinstance(result, dict):
            return result
        err = (body.get("err") or out).strip()
        tail = ("…" + err[-400:]) if len(err) > 400 else err
        denied = "-1743" in err or "not authori" in err.lower() or "不允许" in err
        raise Problem(f"Mac 上的脚本出错（退出码 {body.get('code')}）：{tail}", EXIT_BROWSER,
                      "not_authorized" if denied else "script_error", permission_fix() if denied else [])

    def fetch(self, remote: str, local: Path) -> Path:
        local.parent.mkdir(parents=True, exist_ok=True)
        done = self._covey(["get", "--json", self.alias, remote, str(local)], 120)
        if done.returncode != 0 or not local.is_file():
            text = (done.stderr or done.stdout or "").strip()
            raise Problem(f"从 Mac 取截图失败：{text[-300:]}" + ("…" if len(text) > 300 else ""), EXIT_BROWSER, "fetch_failed")
        with contextlib.suppress(Problem):
            self.run(["/bin/rm", "-f", remote], 30)
        return local


def browser_problem(got: dict, alias: str) -> Problem:
    """mac_browser.js 报的错 → Problem（错误码原样带回，退出码按是环境没就绪还是运行失败分开）。"""
    code = str(got.get("code") or "error")
    message = f"{alias} 上的浏览器：{code}: {got.get('message')}"
    if code == "chrome_missing":
        return Problem(message, EXIT_SETUP, "browser_missing", ["Mac 上要装 Chrome、Edge 或 Brave 之一。"])
    if code == "chrome_not_running":
        return Problem(message, EXIT_SETUP, "browser_not_running", ["在 Mac 上打开工作用的浏览器窗口。"])
    if code == "not_authorized":
        return Problem(message, EXIT_SETUP, "not_authorized", permission_fix())
    if code == "js_disabled":
        return Problem(message, EXIT_SETUP, "js_disabled", js_fix())
    if code == "screen_recording":
        return Problem(message, EXIT_BROWSER, "screen_recording", screen_fix())
    return Problem(message, EXIT_BROWSER, "browser_failed", [])


# ---------------------------------------------------------------- 自检

def doctor(paths: Paths, cfg: Config, alias: str = "", screenshots: bool = True) -> dict:
    """静默档逐项自检：设备登记且可写、ssh 连得上（含锁屏状态）、浏览器允许从 ssh 控制、可用窗口、页面 JS、截图权限。"""
    checks: list = []

    def add(key, title, ok, detail="", fix=()):
        checks.append({"key": key, "title": title, "ok": ok, "detail": detail, "fix": list(fix)})
        return ok

    def report(dev=None, screen="unknown", window=None):
        failed = next((c for c in checks if c["ok"] is False), None)
        prefs = cfg.prefs(dev.alias) if dev else None
        return {"ok": failed is None, "device": dev.alias if dev else alias, "title": dev.title if dev else "",
                "mode": prefs.mode if prefs else "silent", "is_workstation": bool(prefs and prefs.is_workstation),
                "screen": screen, "window": window, "checks": checks,
                "error_code": failed.get("error_code", "") if failed else "",
                "hint": next(iter(failed["fix"]), failed["detail"]) if failed else ""}

    try:
        mac = pick_device(paths, cfg, alias)
    except Problem as exc:
        add("device", "设备登记", False, str(exc), exc.fix)
        checks[-1]["error_code"] = exc.error_code
        return report()
    if not mac.writable:
        add("device", "设备登记", False, f"{mac.alias} 是只读设备", register_fix(mac))
        checks[-1]["error_code"] = "device_read_only"
        return report(mac)
    add("device", "设备登记", True, f"{mac.title}（{mac.alias}）· 可写")
    dev = Device(paths, mac, cfg.prefs(mac.alias))
    try:
        screen = dev.reach()
    except Problem as exc:
        add("ssh", "经 ssh 连接", False, str(exc), exc.fix)
        checks[-1]["error_code"] = exc.error_code
        return report(mac)
    add("ssh", "经 ssh 连接", True, f"在线 · {SCREEN_WORDS[screen]}")
    shot = f"{MAC_TMP}/probe-{uuid.uuid4().hex[:8]}.png" if screenshots else ""
    try:
        got = dev.mac("probe", 60, shot_path=shot, hint=dev.prefs.window_hint)
    except Problem as exc:
        got = {"ok": False, "code": exc.error_code, "message": str(exc), "fix": exc.fix}
    if not got.get("ok"):
        problem = browser_problem(got, mac.alias)
        add("browser", "浏览器允许从 ssh 控制", False, str(problem), got.get("fix") or problem.fix)
        checks[-1]["error_code"] = problem.error_code
        return report(mac, screen)
    if not got.get("running"):
        add("browser", "浏览器允许从 ssh 控制", False, f"Mac 上 {got.get('browser') or '浏览器'} 没开",
            ["在 Mac 上打开工作用的浏览器窗口。"])
        checks[-1]["error_code"] = "browser_not_running"
        return report(mac, screen)
    windows = got.get("windows") or []
    add("browser", "浏览器允许从 ssh 控制", True, f"{got.get('browser') or '浏览器'}，{len(windows)} 个窗口")
    window = None
    try:
        picked = pick_window(windows, dev.prefs.window_hint)
        window = {"id": picked.get("id"), "title": picked.get("title")}
        add("window", "可用的浏览器窗口", True, f"默认用 {window['id']}「{window['title']}」")
    except Problem as exc:
        add("window", "可用的浏览器窗口", False, str(exc), exc.fix)
        checks[-1]["error_code"] = exc.error_code
    if "js" in got:
        add("js", "读正文（Apple 事件里的 JavaScript）", bool(got["js"]),
            "开着" if got["js"] else f"没开（{got.get('js_error')}）", [] if got["js"] else js_fix())
        if not got["js"]:
            checks[-1]["error_code"] = "js_disabled"
    if screenshots and "shot" in got:
        fine = bool(got["shot"])
        add("screen", "截图（屏幕录制）权限", fine, "能截到窗口" if fine else str(got.get("shot_error")),
            [] if fine else screen_fix())
        if not fine:
            checks[-1]["error_code"] = "screen_recording"
    return report(mac, screen, window)


# ---------------------------------------------------------------- 选窗口、读网页

def pick_window(windows: list, hint: str = "", window_id=None) -> dict:
    """可用的窗口：普通（不是无痕）、没最小化、看得见。有提示词时只要带提示词的；再优先已经开着目标域名的
    （多半是登录着的那个 Profile），再优先不是最前面的那个（用户可能正在用）。"""
    if window_id is not None:
        for w in windows:
            if str(w.get("id")) == str(window_id):
                return w
        raise Problem(f"浏览器没有 id 为 {window_id} 的窗口，先运行 browser windows 看现有窗口", EXIT_SETUP, "no_window")
    usable = [w for w in windows if w.get("mode", "normal") == "normal" and not w.get("minimized")
              and w.get("visible", True)]
    if hint:
        usable = [w for w in usable if w.get("has_hint")]
        if not usable:
            raise Problem(f"没有哪个可用的浏览器窗口里有含“{hint}”的标签", EXIT_SETUP, "no_window",
                          ["在 Mac 上打开工作 Profile 的窗口（不要最小化），或在设置页改选窗口提示词。"])
    if not usable:
        raise Problem("Mac 上没有能用的浏览器窗口（都最小化了、是无痕窗口，或者没开）", EXIT_SETUP, "no_window",
                      ["在 Mac 上打开一个浏览器普通窗口（工作 Profile），不要最小化；放在别的窗口后面没关系。"])
    usable.sort(key=lambda w: (not w.get("has_host"), w.get("index") == 1, -(w.get("index") or 0)))
    return usable[0]


def classify(title: str, url: str, text: str) -> str:
    """ok / blocked（条件访问、要设备证书）/ login（落到登录页）。"""
    low_url = (url or "").lower()
    blob = f"{title}\n{url}\n{text}".lower()
    if any(mark in blob for mark in BLOCK_MARKS) or "err_bad_ssl_client_auth_cert" in low_url or "client_cert" in low_url:
        return "blocked"
    short = len(text or "") < 800
    if short and any(mark in blob for mark in CERT_MARKS):
        return "blocked"
    if LOGIN_URL_RE.match(url or "") or (short and any(word in blob for word in LOGIN_WORDS)):
        return "login"
    return "ok"


def check_url(url: str) -> str:
    if not re.match(r"^https?://[^\s\x00-\x1f\x7f]+$", url or ""):
        raise Problem("地址要以 http:// 或 https:// 开头，不能有空白或控制字符", EXIT_USAGE, "bad_url")
    host = urllib.parse.urlsplit(url).hostname or ""
    if not host:
        raise Problem("地址里没有域名", EXIT_USAGE, "bad_url")
    return host


@dataclasses.dataclass(frozen=True)
class BrowseRequest:
    """read / shot / eval 一次要做的事，命令行在入口处整理好。"""

    url: str
    wait_text: str = ""
    timeout: float = 30.0
    max_chars: int = 30000
    shot_out: str = ""
    eval_js: str = ""
    keep_tab: bool = False
    visible: bool = False
    window_id: int | None = None


def browse(paths: Paths, dev: Device, req: BrowseRequest) -> dict:
    """在 Mac 的浏览器窗口里后台开临时标签页读正文，按要求截图或跑 JS，用完按标签 id 关掉。"""
    host = check_url(req.url)
    screen = dev.reach()
    with device_lock(paths, dev.alias):
        listed = dev.mac("windows", 60, host=host, hint=dev.prefs.window_hint)
        if not listed.get("ok"):
            raise browser_problem(listed, dev.alias)
        window = pick_window(listed.get("windows") or [], dev.prefs.window_hint, req.window_id)
        remote_shot = f"{MAC_TMP}/{uuid.uuid4().hex}.png" if req.shot_out else ""
        got = dev.mac("browse", int(req.timeout) * 2 + 90, window_id=window.get("id"), url=req.url,
                      visible=req.visible, wait_text=req.wait_text, timeout=req.timeout, max_chars=req.max_chars,
                      shot_path=remote_shot, eval_js=req.eval_js, keep_tab=req.keep_tab)
        shot_path = ""
        if got.get("shot") and req.shot_out:
            shot_path = str(dev.fetch(remote_shot, Path(req.shot_out)))
    notes = [str(n) for n in got.get("notes") or ()]
    if not got.get("ok"):
        problem = browser_problem(got, dev.alias)
        if got.get("closed") is False:
            problem.fix.append("临时标签页没关上，请用户在 Mac 上手动关掉它。")
        problem.fix.extend(notes)
        raise problem
    if screen == "locked":
        notes.append("Mac 已锁屏：后台标签照常打开，截图可能是黑的")
    page = got.get("page") or {}
    if page.get("js") is False:
        notes.append("浏览器没开「允许 Apple 事件中的 JavaScript」，只读到标题和网址。" + js_fix()[0])
    kept = got.get("kept")
    if kept is not None:
        notes.append(f"按要求留着这个标签页（标签 id {kept}）")
    elif not got.get("closed"):
        notes.append("临时标签页没关上，请用户在 Mac 上手动关掉它。")
    status = classify(page.get("title", ""), page.get("url", ""), page.get("text", ""))
    return {"ok": status == "ok", "engine": "mac", "device": dev.alias, "mode": dev.prefs.mode, "status": status,
            "title": page.get("title", ""), "url": req.url, "final_url": page.get("url", ""),
            "text": page.get("text", ""), "screenshot": shot_path, "eval": got.get("eval"), "window": window.get("id"),
            "closed": bool(got.get("closed")) and kept is None, "kept_tab": kept, "screen": screen, "notes": notes,
            "error_code": "" if status == "ok" else status, "hint": "" if status == "ok" else STATUS_WORDS[status]}


# ---------------------------------------------------------------- setup：开发机这一侧

SSH_BLOCK = """
# covey mac-use：经反向隧道连 Mac（mac_use.py setup 写的）
Host {alias}
    HostName 127.0.0.1
    Port {port}
    User {user}
    IdentityFile {key}
    IdentitiesOnly yes
    ServerAliveInterval 30
"""


def has_host(config_text: str, alias: str) -> bool:
    for line in config_text.splitlines():
        match = re.match(r"^\s*Host\s+(.+)$", line)
        if match and alias in match.group(1).split():
            return True
    return False


def setup(paths: Paths, home: Path, alias: str, mac_user: str, port: int = DEFAULT_PORT, register: bool = False) -> dict:
    """开发机这一侧：专用钥匙（已有就不动）、~/.ssh/config 里的 Host 别名（已有就不动）、可选登记设备、记下偏好。"""
    if not ALIAS_RE.fullmatch(alias or ""):
        raise Problem("设备名要小写字母开头，只含小写字母、数字和短横线（最多 24 个字）", EXIT_USAGE, "bad_args")
    if not MAC_USER_RE.fullmatch(mac_user or ""):
        raise Problem("Mac 用户名不对（在 Mac 终端运行 whoami 看）", EXIT_USAGE, "bad_args")
    if not 1024 <= int(port) <= 65535:
        raise Problem("隧道端口要在 1024 到 65535 之间", EXIT_USAGE, "bad_args")
    ssh_dir = home / ".ssh"
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = ssh_dir / KEY_NAME
    done = []
    if key.is_file():
        done.append(f"专用钥匙 ~/.ssh/{KEY_NAME} 已有，没动")
    else:
        made = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "covey-mac-use", "-f", str(key)],
                              capture_output=True, text=True, timeout=60)
        if made.returncode != 0:
            raise Problem(f"生成钥匙失败：{(made.stderr or '').strip()[-200:]}", EXIT_SETUP, "keygen_failed")
        done.append(f"生成专用钥匙 ~/.ssh/{KEY_NAME}（私钥只在这台开发机）")
    config = ssh_dir / "config"
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    if has_host(text, alias):
        done.append(f"~/.ssh/config 里已有 Host {alias}，没动")
    else:
        if text:
            shutil.copy2(str(config), str(config) + ".bak-covey-mac-use")
        block = SSH_BLOCK.format(alias=alias, port=port, user=mac_user, key=key)
        write_private(config, text.rstrip("\n") + ("\n" if text else "") + block)
        done.append(f"~/.ssh/config 加了 Host {alias}（127.0.0.1:{port}，用户 {mac_user}）")
    save_device_prefs(paths, alias, mac_user=mac_user, port=int(port))
    if register:
        done.append(register_device(paths, alias))
    pub = public_key(home)
    return {"ok": True, "device": alias, "port": int(port), "done": done, "public_key": pub,
            "mac_steps": mac_steps(int(port), pub)}


def _lock_root(paths: Paths) -> str | None:
    """服务加锁的目录（COVEY_LOCK_ROOT）：本进程有就用；没有就看服务清单里记的，几份说法不一就不写，免得各锁各的。"""
    own = os.environ.get("COVEY_LOCK_ROOT", "").strip()
    if own:
        return own
    service_root = os.environ.get("COVEY_SERVICE_ROOT", "").strip()
    services = (Path(service_root) if service_root else paths.data_home / "bridge-services") / "services"
    kept = []
    for path in sorted(services.glob("*.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        env = manifest.get("environment") if isinstance(manifest, dict) else None
        env = env if isinstance(env, dict) else {}
        # 清单里这个设置可能还是改名前的写法（前缀不同），按 _LOCK_ROOT 结尾认
        kept.append(next((str(value) for key, value in sorted(env.items()) if key.endswith("_LOCK_ROOT") and value), None))
    values = {value for value in kept if value}
    if len(values) > 1 or (values and None in kept):
        raise Problem(f"{services} 里几份服务清单的锁目录不一致，没敢写 devices.json", EXIT_SETUP, "lock_root_conflict",
                      ["在网页设置 › 工作空间 › 常用设备 里手动添加这台 Mac。"])
    return values.pop() if values else None


def _private_dir_fd(root: Path) -> int:
    """逐级打开锁目录（不跟软链接），最后一级不在就建成 0700；祖先目录别人可写又没有粘滞位就拒绝。"""
    if not root.is_absolute() or ".." in root.parts or len(root.parts) < 2:
        raise Problem("锁目录必须是绝对路径", EXIT_SETUP, "lock_root_conflict")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(root.anchor, flags)
    try:
        for index, part in enumerate(root.parts[1:], 1):
            parent = os.fstat(fd)
            if parent.st_uid not in (0, os.geteuid()) or (parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX):
                raise Problem(f"锁目录 {root} 的上级目录别人能改", EXIT_SETUP, "lock_root_conflict")
            if index == len(root.parts) - 1:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def devices_lock(paths: Paths):
    """和核心改 devices.json 时拿同一把锁：有锁目录时是锁目录里按路径哈希命名的文件，否则是旁边的 devices.json.lock。"""
    target = paths.devices_file.with_name(paths.devices_file.name + ".lock")
    root = _lock_root(paths)
    if root is None:
        fd = os.open(str(target), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_CREAT, 0o600)
    else:
        root_fd = _private_dir_fd(Path(root))
        try:
            name = hashlib.sha256(os.fsencode(target.resolve())).hexdigest() + ".lock"
            fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_CREAT, 0o600, dir_fd=root_fd)
        finally:
            os.close(root_fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def register_device(paths: Paths, alias: str) -> str:
    """把这台 Mac 登记成可写设备（ssh 走同名别名）；已登记就不动。"""
    path = paths.devices_file
    path.parent.mkdir(parents=True, exist_ok=True)
    with devices_lock(paths):
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            before = {"schema": 1, "devices": {}}
        except (OSError, ValueError) as exc:
            raise Problem(f"devices.json 读不了，没敢改：{exc}", EXIT_SETUP, "bad_devices") from exc
        if not isinstance(before, dict) or before.get("schema", 1) != 1 or not isinstance(before.get("devices", {}), dict):
            raise Problem("devices.json 的格式不认识，没敢改", EXIT_SETUP, "bad_devices",
                          ["在网页设置 › 工作空间 › 常用设备 里手动添加这台 Mac。"])
        if alias in before.get("devices", {}):
            return f"devices.json 里已有 {alias}，没动"
        after = dict(before, schema=1, devices=dict(before.get("devices", {})))
        after["devices"][alias] = {"title": "办公 Mac" if alias == DEFAULT_ALIAS else alias, "ssh": {"host": alias},
                                   "access": "write", "note": "Mac Use：静默打开要本机证书的网页"}
        write_private(path, json.dumps(after, ensure_ascii=False, indent=2) + "\n")
    return f"devices.json 登记了 {alias}（可写）"


# ---------------------------------------------------------------- 命令行

class Parser(argparse.ArgumentParser):
    """用法错退出码 1：2 在契约里是“被拦截”，不能和 argparse 默认的 2 撞。"""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: 用法错：{message}\n")


def build_parser() -> argparse.ArgumentParser:
    top = Parser(prog="mac_use.py", description="Mac Use：借已登记的 Mac 静默打开要本机证书的网页")
    subs = top.add_subparsers(dest="cmd", required=True, parser_class=Parser)

    browser = subs.add_parser("browser", help="静默档网页通道")
    bsubs = browser.add_subparsers(dest="action", required=True, parser_class=Parser)

    def common(p):
        p.add_argument("--device", default="", help="用哪台 Mac（默认设置页里选的）")
        p.add_argument("--from-plugin", default="", help="转交方插件 id（写进结果，方便排查）")
        p.add_argument("--json", action="store_true", help="打印一个 JSON 对象")
        return p

    doc = common(bsubs.add_parser("doctor", help="逐项自检这台 Mac 的静默网页通道"))
    doc.add_argument("--no-screenshot", action="store_true", help="不试截图权限")
    common(bsubs.add_parser("windows", help="列出 Mac 上浏览器的窗口"))
    for name, text in (("read", "后台开临时标签页读正文"), ("shot", "截这个网页所在窗口"), ("eval", "在临时标签页里跑一段 JS")):
        p = common(bsubs.add_parser(name, help=text))
        p.add_argument("url")
        p.add_argument("--wait-text", default="", help="等页面出现这段文字再读")
        p.add_argument("--timeout", type=float, default=30.0, help="等页面加载的上限（秒）")
        p.add_argument("--max-chars", type=int, default=30000, help="最多读多少字正文")
        p.add_argument("--out", default="", help="shot：截图存到哪")
        p.add_argument("--screenshot", default="", help="read / eval 顺手截图存到哪")
        p.add_argument("--js", default="", help="eval：在页面里跑的 JS")
        p.add_argument("--keep-tab", action="store_true", help="用完不关临时标签页")
        p.add_argument("--visible", action="store_true", help="切到前面读（默认后台读）")
        p.add_argument("--window-id", type=int, default=None, help="指定浏览器窗口 id（browser windows 看）")

    st = subs.add_parser("setup", help="开发机这一侧接入一台 Mac")
    st.add_argument("--device", default=DEFAULT_ALIAS, help=f"设备名，也是 ssh 别名（默认 {DEFAULT_ALIAS}）")
    st.add_argument("--mac-user", required=True, help="Mac 的登录用户名（Mac 终端运行 whoami 看）")
    st.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"开发机上反向隧道的端口（默认 {DEFAULT_PORT}）")
    st.add_argument("--register", action="store_true", help="同时把这台 Mac 登记成可写的 Covey 设备")
    st.add_argument("--json", action="store_true", help="打印一个 JSON 对象")

    dv = subs.add_parser("devices", help="列出找到的 Mac 设备和各自的偏好")
    dv.add_argument("--json", action="store_true", help="打印一个 JSON 对象")
    return top


def devices_report(paths: Paths, home: Path) -> dict:
    cfg = load_config(paths)
    macs = mac_devices(paths, cfg)
    rows = [dict(cfg.prefs(m.alias).to_json(), alias=m.alias, title=m.title, writable=m.writable, os=m.os_name)
            for m in macs]
    return {"ok": True, "default_browser_device": default_alias(cfg, macs), "devices": rows,
            "public_key": public_key(home)}


def print_doctor(report: dict) -> None:
    marks = {True: "✅", False: "❌", None: "⏸"}
    head = "能用，可以 read / shot / eval 了" if report["ok"] else "还没就绪"
    say(f"Mac Use 自检（{report['device'] or '未选设备'}，静默档）：{head}")
    for check in report["checks"]:
        say(f"{marks[check['ok']]} {check['title']}：{check['detail']}")
    failed = [c for c in report["checks"] if c["ok"] is False]
    if failed:
        say("")
        say("下一步：")
        for number, check in enumerate(failed, 1):
            say(f"{number}. {check['title']}")
            for line in check["fix"]:
                say(f"   {line}")


def print_browse(report: dict, max_chars: int) -> None:
    say(f"页面：{report['title'] or '（无标题）'}（{STATUS_WORDS[report['status']]}）")
    say(f"地址：{report['final_url'] or report['url']} · {report['device']} 浏览器窗口 {report['window']} · "
        f"临时标签页{'已关' if report['closed'] else '没关'}")
    if report.get("screenshot"):
        say(f"截图：{report['screenshot']}")
    if report.get("eval") is not None:
        say("JS 结果：" + (report["eval"] if isinstance(report["eval"], str)
                          else json.dumps(report["eval"], ensure_ascii=False)))
    for note in report["notes"]:
        say(f"注意：{note}")
    body = report["text"]
    if body:
        more = f"，这里只印前 {max_chars} 字" if len(body) > max_chars else ""
        say(f"正文（{len(body)} 字{more}）：")
        say(body[:max_chars] + ("…" if len(body) > max_chars else ""))


def run_browser(args, paths: Paths) -> int:
    if args.from_plugin and not PLUGIN_REF_RE.fullmatch(args.from_plugin):
        raise Problem("--from-plugin 要写插件 id", EXIT_USAGE, "bad_args")
    if args.action in ("read", "shot", "eval"):
        check_url(args.url)       # 地址不对的请求不碰 Mac
        if args.action == "shot" and not args.out:
            raise Problem("shot 要给 --out <截图路径>", EXIT_USAGE, "bad_args")
        if args.action == "eval" and not args.js:
            raise Problem("eval 要给 --js '<页面里跑的 JS>'", EXIT_USAGE, "bad_args")
    cfg = load_config(paths)
    if args.action == "doctor":
        report = doctor(paths, cfg, args.device, screenshots=not args.no_screenshot)
        if args.json:
            say(json.dumps(report, ensure_ascii=False))
        else:
            print_doctor(report)
        return EXIT_OK if report["ok"] else EXIT_SETUP
    mac = pick_device(paths, cfg, args.device)
    try:
        return use_device(args, paths, Device(paths, mac, cfg.prefs(mac.alias)))
    except Problem as exc:
        exc.device = mac.alias
        raise


def use_device(args, paths: Paths, dev: Device) -> int:
    """选定的那台 Mac 上的 windows / read / shot / eval。"""
    mac = dev.mac_device
    if not mac.writable:
        raise Problem(f"{mac.alias} 是只读设备", EXIT_SETUP, "device_read_only", register_fix(mac))
    if args.action == "windows":
        dev.reach()
        listed = dev.mac("windows", 60, hint=dev.prefs.window_hint)
        if not listed.get("ok"):
            raise browser_problem(listed, mac.alias)
        if args.json:
            say(json.dumps(dict(listed, device=mac.alias), ensure_ascii=False))
        else:
            for w in listed.get("windows") or ():
                say(f"{w.get('id')}\t{'无痕' if w.get('mode') == 'incognito' else '普通'}\t{w.get('tabs')} 个标签\t{w.get('title')}")
        return EXIT_OK
    shot_out = args.out if args.action == "shot" else args.screenshot
    req = BrowseRequest(url=args.url, wait_text=args.wait_text, timeout=max(1.0, args.timeout),
                        max_chars=max(1, args.max_chars), shot_out=str(Path(shot_out).resolve()) if shot_out else "",
                        eval_js=args.js if args.action == "eval" else "", keep_tab=args.keep_tab, visible=args.visible,
                        window_id=args.window_id)
    report = browse(paths, dev, req)
    if args.from_plugin:
        report["from_plugin"] = args.from_plugin
        report["notes"].insert(0, f"由 {args.from_plugin} 转交给 Mac Use（{mac.alias}）")
    if args.json:
        say(json.dumps(report, ensure_ascii=False))
    else:
        print_browse(report, req.max_chars)
    return STATUS_EXIT[report["status"]]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
        if code == EXIT_USAGE and "--json" in argv:   # 转交方按 --json 解析，用法错也给它一个 JSON 错误体
            say(json.dumps({"ok": False, "engine": "mac", "device": "", "mode": "silent", "status": "error", "title": "",
                            "url": "", "final_url": "", "text": "", "screenshot": "", "notes": [],
                            "error_code": "bad_args", "hint": "命令行写错了，用法见标准错误"}, ensure_ascii=False))
        return code
    home = Path.home()
    try:
        paths = find_paths()
        if args.cmd == "browser":
            return run_browser(args, paths)
        if args.cmd == "setup":
            done = setup(paths, home, args.device, args.mac_user, args.port, register=args.register)
            if args.json:
                say(json.dumps(done, ensure_ascii=False))
            else:
                for line in done["done"]:
                    say(f"· {line}")
                say("开发机公钥：" + done["public_key"])
                for line in done["mac_steps"]:
                    say(line)
            return EXIT_OK
        report = devices_report(paths, home)
        if args.json:
            say(json.dumps(report, ensure_ascii=False))
        else:
            for row in report["devices"]:
                mark = "（默认）" if row["alias"] == report["default_browser_device"] else ""
                say(f"{row['alias']}{mark}\t{row['title']}\t{'可写' if row['writable'] else '只读'}\t"
                    f"静默档\t浏览器 {row['app']}")
            if not report["devices"]:
                say("还没有接入 Mac。" + setup_fix()[0])
        return EXIT_OK
    except Problem as exc:
        if getattr(args, "json", False):   # 和成功时同一组字段，转交方不用分两种解析
            say(json.dumps({"ok": False, "engine": "mac", "device": exc.device or getattr(args, "device", ""),
                            "mode": "silent",
                            "status": "error", "title": "", "url": getattr(args, "url", ""), "final_url": "",
                            "text": "", "screenshot": "", "notes": [], "error_code": exc.error_code,
                            "hint": next(iter(exc.fix), str(exc)), "message": str(exc), "fix": exc.fix,
                            "from_plugin": getattr(args, "from_plugin", "")}, ensure_ascii=False))
        say(f"没做成：{exc}", err=True)
        for line in exc.fix:
            say(f"  {line}", err=True)
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
