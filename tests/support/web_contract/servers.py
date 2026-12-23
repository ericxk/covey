"""要对照的两台服务：现用的自托管网页服务端（标准答案从它来）和直连服务。都用临时目录起真进程，用完即删。"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

from .runner import Reply

REPO = Path(__file__).resolve().parents[3]
OLD_MAIN = REPO / "web" / "dist-selfhost" / "server" / "selfhost" / "main.js"
KEY = "test-key-not-real-0123456789"
BUILT = 1796116736631  # 网页的构建时刻：旧服务端从 index.html 里读它，写进快照和写操作的 X-Covey-Web-Build 响应头，更旧的页面发消息会被它拒掉。
UP_SECONDS = 120  # 平时三五秒；机器很忙、几份一起起时要久得多。
REQUEST_SECONDS = 30
# 两台服务都只拿到这几个环境变量，时区都是北京时间：答案不能随跑它的机器变（分享页上写着时刻，两边按各自的时区写）。
KEPT_ENV = ("PATH", "HOME", "TMPDIR", "LD_LIBRARY_PATH", "XDG_STATE_HOME", "XDG_CACHE_HOME")
# 同 bin/covey_hub.py serve，只多给一个页面目录：参数是数据根、锁目录、页面目录。
SERVE_HUB = """import asyncio, sys
from pathlib import Path
from covey.service import hub_host
sys.exit(asyncio.run(hub_host.serve_async(Path(sys.argv[1]), lock_root=sys.argv[2], static_dir=Path(sys.argv[3]))))"""


def png(index: int, bytes_: int) -> bytes:
    """第 ``index`` 张假图：PNG 文件头加 ``bytes_`` 字节认得出内容的填充。两台服务都只原样存取，不解码。"""
    seed = hashlib.sha256(f"image-{index}".encode()).digest()
    return b"\x89PNG\r\n\x1a\n" + (seed * (bytes_ // len(seed) + 1))[:bytes_]


def _env(**more: str) -> dict[str, str]:
    return {name: os.environ[name] for name in KEPT_ENV if name in os.environ} | {"TZ": "Asia/Shanghai"} | more


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _call(port: int, method: str, target: str, headers: dict[str, str], body: object = None, events: int = 0) -> Reply:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=REQUEST_SECONDS)
    try:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        sent = {**headers, "Connection": "close", **({"Content-Type": "application/json"} if data is not None else {})}
        conn.request(method, target, body=data, headers=sent)
        response = conn.getresponse()
        got = b""
        if events and response.status == 200:
            while got.count(b"\ndata: ") < events or not got.endswith(b"\n\n"):
                line = response.readline()
                if not line:
                    break
                got += line
        else:
            got = response.read()
        fields: dict[str, list[str]] = {}
        for name, value in response.getheaders():
            fields.setdefault(name.lower(), []).append(value)
        return Reply(response.status, {name: "\n".join(values) for name, values in fields.items()}, got)
    finally:
        conn.close()


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def _cookie(reply: Reply, name: str) -> str:
    return next(each.split(";")[0] for each in reply.headers["set-cookie"].split("\n") if each.startswith(f"{name}="))


class OldServer:
    """现用的自托管网页服务端（web/server，先跑 ``npm run build:selfhost:server``），喂数据走主进程推送用的那几个接口。"""

    name = "old"

    def __enter__(self) -> OldServer:
        if not OLD_MAIN.is_file():
            raise FileNotFoundError(f"还没构建旧服务端：在 {OLD_MAIN.parents[3]} 里跑 npm run build:selfhost:server")
        self._dir = Path(tempfile.mkdtemp(prefix="web-contract-old-"))
        key_file = self._dir / "key"
        key_file.touch(mode=0o600)
        key_file.write_text(f"{KEY}\n", encoding="utf-8")
        static = self._dir / "client"
        static.mkdir()
        (static / "index.html").write_text(f'<html><head><meta name="covey-web-build" content="{BUILT}"></head></html>',
                                           encoding="utf-8")
        self._port = _free_port()
        env = _env(COVEY_WEB_PORT=str(self._port), COVEY_WEB_DB_DIR=str(self._dir / "db"), COVEY_WEB_KEY_FILE=str(key_file),
                   COVEY_WEB_STATIC_DIR=str(static), DATABASE_URL="", NODE_ENV="production")
        self._log = (self._dir / "server.log").open("wb")
        self._process = subprocess.Popen(["node", str(OLD_MAIN)], cwd=REPO / "web", env=env, stdin=subprocess.DEVNULL,
                                         stdout=self._log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            self._wait_until_up()
            self._session = self._log_in()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        _stop(self._process)
        self._log.close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def _wait_until_up(self) -> None:
        deadline = time.monotonic() + UP_SECONDS
        while self._process.poll() is None and time.monotonic() < deadline:
            with contextlib.suppress(OSError):
                if json.loads(_call(self._port, "GET", "/healthz", {}).body)["pid"] == self._process.pid and \
                        _call(self._port, "GET", "/api/me", {}).status == 401:
                    return
            time.sleep(0.1)
        raise RuntimeError(f"旧服务端没起来，日志末尾：\n{self._log_tail()}")

    def _log_tail(self) -> str:
        return (self._dir / "server.log").read_text(encoding="utf-8", errors="replace")[-2000:]

    def _log_in(self) -> str:
        started = self._page("POST", "/api/auth/login-requests", {})
        request, cookie = json.loads(started.body)["id"], _cookie(started, "covey_login")
        decision = {"decision": "approved", "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self._push("upsert", {"items": [{"type": "login", "key": request, "rev": "1", "data": decision}]})
        return _cookie(self._page("GET", f"/api/auth/login-requests/{request}", None, cookie), "covey_session")

    def _page(self, method: str, target: str, body: object, cookie: str = "", events: int = 0) -> Reply:
        headers = {"User-Agent": "web-contract", "X-Covey-Csrf": "1"} | ({"Cookie": cookie} if cookie else {})
        return _call(self._port, method, target, headers, body, events)

    def _push(self, name: str, body: dict) -> dict:
        reply = _call(self._port, "POST", f"/openapi/sync/{name}", {"Authorization": f"Bearer {KEY}"}, body)
        if reply.status >= 300:
            raise RuntimeError(f"旧服务端没收下推送 {name}：{reply.status} {reply.body.decode(errors='replace')}")
        return json.loads(reply.body)

    def feed(self, batch: dict) -> None:
        items, deleted = batch["items"], batch.get("deleted", [])
        got = self._push("upsert", {"items": items, "deleted": deleted}) if items or deleted else {"upserted": 0}
        if got["upserted"] != len(items):
            raise RuntimeError(f"旧服务端只收下 {got['upserted']} 条，一共 {len(items)} 条，日志末尾：\n{self._log_tail()}")
        for index, image in enumerate(batch.get("images", [])):
            data = png(index, image["bytes"])
            fields = {name: value for name, value in image.items() if name != "bytes"}
            self._push("image", {**fields, "mime": "image/png", "data": base64.b64encode(data).decode()})
        if batch.get("acks"):
            self._push("ack", {"results": batch["acks"], "items": batch["ack_items"]})

    def request(self, method: str, target: str, body: object = None, events: int = 0) -> Reply:
        return self._page(method, target, body, self._session, events)


class HubServer:
    """直连服务（covey/hub）和它读的状态服务，起在本检出的代码上。

    ``bot_dir`` 是主进程的状态目录，``page_dir`` 是它的页面库所在，``bot`` 是它的编号：``feed`` 按它们找到要写的库。页面目录给一个空的：
    直连服务对不认识的页面路径会答 index.html，拿检出里正好构建过的页面来跑，``/share/…`` 没接上也会答 200。
    """

    name = "hub"

    def __enter__(self) -> HubServer:
        from covey.hub import auth_store, protocol
        from covey.service import hub_host
        from covey.state import place
        from support.checkout import local_checkout

        self._host = hub_host
        self._dir = Path(tempfile.mkdtemp(prefix="web-contract-hub-"))
        shm = Path("/dev/shm")
        self._lock_root = Path(tempfile.mkdtemp(prefix="wc-", dir=shm if shm.is_dir() else None))  # 套接字路径要短。
        self._data_home = self._dir / "data"
        self.bot_dir = self._data_home / "bot-main"
        self.page_dir = place.page_state_dir(self.bot_dir)
        self.page_dir.mkdir(mode=0o700, parents=True)
        self.bot = place.service_key(self.bot_dir)
        static = self._dir / "client"
        static.mkdir()
        self._port = _free_port()
        checkout = local_checkout()
        services = self._data_home / "bridge-services" / "services"
        services.mkdir(parents=True)
        places = {"COVEY_DATA_HOME": str(self._data_home), "COVEY_LOCK_ROOT": str(self._lock_root)}
        manifest = {"schema_version": 1, "id": self.bot, "desired_state": "running", "state_dir": str(self.bot_dir),
                    "command": [sys.executable, "-B", str(checkout / "bin" / "covey_bridge.py")], "environment": places}
        (services / f"{self.bot}.json").write_text(json.dumps(manifest), encoding="utf-8")
        env = _env(**places, PYTHONPATH=str(checkout), PYTHONDONTWRITEBYTECODE="1", COVEY_HUB_PORT=str(self._port), COVEY_EXTENSIONS="")
        self._processes: list[subprocess.Popen] = []
        self._logs = []
        commands = {"state": [str(checkout / "bin" / "covey_state.py"), "serve", "--state-dir", str(self.page_dir),
                              "--lock-root", str(self._lock_root)],
                    "hub": ["-c", SERVE_HUB, str(self._data_home), str(self._lock_root), str(static)]}
        try:
            for name, args in commands.items():
                self._logs.append((self._dir / f"{name}.log").open("wb"))
                self._processes.append(subprocess.Popen(
                    [sys.executable, "-B", *args], cwd=self._dir, env=env, stdin=subprocess.DEVNULL, stdout=self._logs[-1],
                    stderr=subprocess.STDOUT, start_new_session=True))
            self._wait_until_up()
        except BaseException:
            self.__exit__()
            raise
        _, token = auth_store.AuthStore(self._data_home).create_device(label="web-contract")
        self._cookie = f"{protocol.SESSION_COOKIE}={token}"
        return self

    def __exit__(self, *_exc: object) -> None:
        for process in reversed(self._processes):
            _stop(process)
        for log in self._logs:
            log.close()
        for made in (self.page_dir, self._dir, self._lock_root):  # 页面库按状态目录起名，建在家目录里，不会跟着 _dir 一起没。
            shutil.rmtree(made, ignore_errors=True)

    def _wait_until_up(self) -> None:
        deadline = time.monotonic() + UP_SECONDS
        while all(process.poll() is None for process in self._processes) and time.monotonic() < deadline:
            with contextlib.suppress(self._host.Unreachable):
                if self._host.ping(self._data_home, lock_root=self._lock_root, timeout=0.5).get("port") == self._port:
                    return
            time.sleep(0.05)
        tails = [f"{path.name}：{path.read_text(encoding='utf-8', errors='replace')[-1500:]}" for path in self._dir.glob("*.log")]
        raise RuntimeError("直连服务没起来，日志末尾：\n" + "\n".join(tails))

    def feed(self, batch: dict) -> None:
        """把样本写进直连服务读的那份库。主进程的写入口落地后在这里调它，不在测试里另写一份存法。"""
        raise NotImplementedError("主进程还没有把网页条目写进直连服务的库，接上写入口后在这里喂样本")

    def request(self, method: str, target: str, body: object = None, events: int = 0) -> Reply:
        origin = f"http://localhost:{self._port}"
        headers = {"Host": f"localhost:{self._port}", "Origin": origin, "Cookie": self._cookie, "X-Covey-Csrf": "1"}
        return _call(self._port, method, target, headers, body, events)
