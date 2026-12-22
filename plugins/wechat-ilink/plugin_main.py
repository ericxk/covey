#!/usr/bin/env python3
"""Standalone NDJSON JSON-RPC 2.0 subprocess entrypoint for the ``wechat-ilink`` Covey plugin.

Loads sibling modules via ``importlib.util.spec_from_file_location`` so it runs cleanly under
``python -I`` (isolated mode) without mutating ``sys.path``.
"""
from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import logging
import os
from pathlib import Path
import select
import signal
import sys
import threading
from typing import Any

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INTERNAL = -32603

PLUGIN_DIR = Path(__file__).resolve().parent


def _load_sibling(module_name: str, filename: str) -> Any:
    path = PLUGIN_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load sibling module {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class _RpcWriter:
    """Thread-safe NDJSON stdout emitter."""

    def __init__(self, out_stream: Any):
        self._out = out_stream
        self._lock = threading.Lock()

    def write_frame(self, frame: dict[str, Any]) -> None:
        line = json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            self._out.write(line)
            self._out.flush()

    def reply(self, rid: Any, result: Any = None, error: tuple[int, str, dict[str, Any] | None] | None = None) -> None:
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            err_obj: dict[str, Any] = {"code": error[0], "message": error[1]}
            if error[2]:
                err_obj["data"] = error[2]
            frame["error"] = err_obj
        else:
            frame["result"] = {} if result is None else result
        self.write_frame(frame)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.write_frame({"jsonrpc": "2.0", "method": method, "params": params})


class _PluginServer:
    """Dispatches Covey NDJSON JSON-RPC 2.0 requests and notifications to ``WeChatILinkDriver``."""

    def __init__(self, writer: _RpcWriter, modules: dict[str, Any]):
        self.writer = writer
        self.modules = modules
        self._driver: Any | None = None
        self._exit_requested = False
        self._wake_read, self._wake_write = os.pipe()
        os.set_blocking(self._wake_write, False)
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="wechat-rpc")

    def request_exit(self) -> None:
        """Have ``run_stdio`` stop reading and wind up. All a signal handler may do: it interrupts the main thread
        anywhere, holding any lock, so it takes no lock and waits for nothing."""
        self._exit_requested = True
        try:
            os.write(self._wake_write, b"x")
        except BlockingIOError:
            pass  # Full of earlier wake-ups.

    def _require_driver(self) -> Any:
        if self._driver is None:
            raise RuntimeError("plugin has not completed initialize handshake")
        return self._driver

    def _run_request(self, rid: Any, method: str, params: dict[str, Any]) -> None:
        try:
            result = self._dispatch_request(method, params)
        except KeyError as exc:
            self.writer.reply(rid, error=(ERR_METHOD_NOT_FOUND, str(exc), None))
        except Exception as exc:  # noqa: BLE001 - isolate request errors per RPC call
            logging.warning("RPC %s failed: %s", method, exc)
            self.writer.reply(rid, error=(ERR_INTERNAL, str(exc), {"kind": "plugin_error"}))
        else:
            self.writer.reply(rid, result=result)

    def handle_frame(self, row: dict[str, Any]) -> None:
        method = row.get("method")
        if not isinstance(method, str):
            return
        has_id = "id" in row and row["id"] is not None
        rid = row.get("id")
        params = row.get("params") if isinstance(row.get("params"), dict) else {}

        if not has_id:
            self._handle_notification(method, params)
            return

        # Keep initialize synchronous so subsequent concurrent RPCs always observe an initialized driver.
        if method == "initialize" or self._driver is None:
            self._run_request(rid, method, params)
            return
        self._driver.track_request(self._pool.submit(self._run_request, rid, method, params))

    def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
        if method == "shutdown":
            self._exit_requested = True
            return
        if self._driver is None:
            return
        if method == "config.update":
            self._driver.handle_config_update(params)
        elif method == "connection.resumed":
            self._driver.handle_connection_resumed(params)

    def _dispatch_request(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize":
            data_dir = Path(str(params.get("data_dir") or os.environ.get("COVEY_PLUGIN_DATA_DIR") or ".")).resolve()
            version = str(params.get("version") or os.environ.get("COVEY_PLUGIN_VERSION") or "1.0.2")
            if self._driver is None:
                self._driver = self.modules["driver"].WeChatILinkDriver(
                    data_dir=data_dir,
                    plugin_version=version,
                    client_mod=self.modules["client"],
                    crypto_mod=self.modules["crypto"],
                    text_mod=self.modules["text"],
                    ref_cache_mod=self.modules["ref_cache"],
                    notifier=self.writer,
                )
            return self._driver.initialize(params, start_poller=True)

        driver = self._require_driver()
        if method == "ping":
            return {"ok": True}
        if method == "connector.status":
            return driver.connector_status()
        if method == "settings.check":
            return driver.settings_check(params)
        if method == "auth.start":
            return driver.auth_start(params)
        if method == "auth.poll":
            return driver.auth_poll(params)
        if method == "auth.submit":
            return driver.auth_submit(params)
        if method == "auth.cancel":
            return driver.auth_cancel(params)
        if method == "auth.logout":
            return driver.auth_logout(params)
        if method == "channel.send":
            return driver.channel_send(params)
        if method == "channel.typing":
            return driver.channel_typing(params)
        raise KeyError(f"method not supported: {method}")

    def _read_lines(self, fd: int) -> Iterator[bytes]:
        """Lines from ``fd`` until EOF or an exit request. Not ``sys.stdin``: its reads resume after a signal, which
        would keep the process for as long as the host holds the pipe open."""
        pending = b""
        while not self._exit_requested:
            ready, _, _ = select.select([fd, self._wake_read], [], [])
            if fd not in ready:
                continue
            chunk = os.read(fd, 65536)
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines if chunk else [pending]:
                if self._exit_requested:
                    return
                yield line
            if not chunk:
                return

    def run_stdio(self, fd: int) -> bool:
        """Serve frames from ``fd`` until told to leave, then wind up, here and only once. False when work was cut off."""
        for raw_line in self._read_lines(fd):
            text = raw_line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except ValueError:
                self.writer.reply(None, error=(ERR_PARSE, "invalid JSON frame", None))
                continue
            if not isinstance(row, dict):
                self.writer.reply(None, error=(ERR_INVALID_REQUEST, "JSON-RPC frame must be an object", None))
                continue
            self.handle_frame(row)
        finished = self._driver.shutdown() if self._driver is not None else True
        self._pool.shutdown(wait=False, cancel_futures=True)
        return finished


def load_plugin_modules() -> dict[str, Any]:
    """Load all sibling plugin modules explicitly without modifying ``sys.path``."""
    return {
        "crypto": _load_sibling("wechat_ilink_crypto", "ilink_crypto.py"),
        "text": _load_sibling("wechat_ilink_text", "ilink_text.py"),
        "ref_cache": _load_sibling("wechat_ilink_ref_cache", "ilink_ref_cache.py"),
        "client": _load_sibling("wechat_ilink_client", "ilink_client.py"),
        "driver": _load_sibling("wechat_ilink_driver", "ilink_driver.py"),
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("--help", "-h"):
        sys.stdout.write("usage: plugin_main.py\nCovey wechat-ilink NDJSON JSON-RPC 2.0 subprocess plugin.\n")
        return 0

    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    modules = load_plugin_modules()
    writer = _RpcWriter(sys.stdout)
    server = _PluginServer(writer, modules)

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda _signum, _frame: server.request_exit())
    if not server.run_stdio(sys.stdin.fileno()):
        os._exit(0)  # The interpreter would wait for the stuck worker thread until the host's SIGKILL.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
