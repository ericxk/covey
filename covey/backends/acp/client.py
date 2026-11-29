"""An ACP agent's process and its JSON-RPC over stdio (Connection): one request answered at a time, the agent's own
requests and notifications handed to the caller in between, nothing replayed.

ACP (Agent Client Protocol v1) is newline-delimited JSON-RPC 2.0 on the agent's stdin and stdout. The caller sends a
request (``request``) and ``wait``s for its answer; every row the agent sends meanwhile (a ``session/update`` notification,
a ``session/request_permission`` request) goes to ``on_message`` in the order it came, and the caller answers a request
with ``reply``. ``tick`` runs between rows and at least every ``POLL`` seconds, so a stop or a timeout is seen while the
agent is silent. Stdout lines that are no JSON object are counted (``invalid``) and dropped; stderr is read on a thread and
its last lines kept for a failure no answer explains.
"""
from __future__ import annotations

import collections
import contextlib
import json
import queue
import re
import signal
import subprocess
import threading

from covey.core.process import signal_group, spawn_process, stop_group

POLL = 0.2
STDERR_KEPT = 30
STDERR_CHARS = 300


class AcpError(Exception):
    """The agent answered a request with an error, or the connection ended: ``code`` is the JSON-RPC error code (None when
    there was no answer), ``data`` what it attached."""

    def __init__(self, message, code=None, data=None):
        super().__init__(message)
        self.code, self.data = code, data


class Closed(AcpError):
    """The agent's stdout ended before the answer came."""


class Connection:
    def __init__(self, argv, *, cwd, env, ctx=None, ignore=()):
        self.process = spawn_process(argv, ctx=ctx, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1)
        self.rows = queue.Queue()
        self.stderr = collections.deque(maxlen=STDERR_KEPT)
        self.ignore = [re.compile(each) for each in ignore]
        self.invalid = 0
        self.counter = 0
        self.lock = threading.Lock()
        self.readers = [threading.Thread(target=self._read, daemon=True), threading.Thread(target=self._read_stderr, daemon=True)]
        for reader in self.readers:
            reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    row = json.loads(line)
                except ValueError:
                    row = None
                if isinstance(row, dict):
                    self.rows.put(row)
                elif line.strip():
                    self.invalid += 1
        finally:
            self.rows.put(None)

    def _read_stderr(self):
        for line in self.process.stderr:
            line = line.strip()
            if line and not any(each.search(line) for each in self.ignore):
                self.stderr.append(line[:STDERR_CHARS])

    def send(self, row):
        with self.lock:
            try:
                self.process.stdin.write(json.dumps(row, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise Closed("ACP agent 的输入已关闭") from exc

    def request(self, method, params=None) -> int:
        """Send a request; its id, for ``wait``."""
        self.counter += 1
        self.send({"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params or {}})
        return self.counter

    def notify(self, method, params=None):
        self.send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def reply(self, rid, result=None, error=None):
        """Answer a request of the agent's: ``result``, or ``error`` as (code, message)."""
        row = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            row["error"] = {"code": error[0], "message": error[1]}
        else:
            row["result"] = result if result is not None else {}
        self.send(row)

    def wait(self, rid, on_message, tick=None):
        """The result of request ``rid``; ``AcpError`` for its error answer, ``Closed`` when the agent's output ends first."""
        while True:
            try:
                row = self.rows.get(timeout=POLL)
            except queue.Empty:
                row = False
            if row is None:
                raise Closed("ACP agent 的输出已结束")
            if row is not False:
                if row.get("method"):
                    on_message(row)
                elif row.get("id") == rid:
                    error = row.get("error")
                    if isinstance(error, dict):
                        raise AcpError(str(error.get("message") or "ACP agent 返回错误"), error.get("code"), error.get("data"))
                    result = row.get("result")
                    return result if isinstance(result, dict) else {}
            if tick is not None:
                tick()

    def said(self) -> str:
        """The agent's last stderr lines, for a failure no answer explains."""
        return " | ".join(list(self.stderr)[-5:])

    def close(self) -> bool:
        """End the process: its input closed, a few seconds to leave by itself, then its whole group stopped and anything a
        command of it left in the group killed. Whether the process is gone."""
        with contextlib.suppress(OSError, ValueError):
            self.process.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=3)
        gone = self.process.poll() is not None or stop_group(self.process, 5)
        signal_group(self.process, signal.SIGKILL)
        for reader in self.readers:
            reader.join(timeout=1)
        for stream in (self.process.stdout, self.process.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
        return gone
