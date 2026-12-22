"""A client of the state service (docs/state-service.md), the standard library only: a Bridge, a task runner, a command,
or an extension's isolated interpreter can use it.

``Client`` keeps one connection per thread, so that no thread ever reads the answer to another's request; a request that
times out or fails on the wire closes that thread's connection, never to be used again (an answer arriving late would
otherwise be read as the next one's). A new connection says ``hello`` first. ``ping`` and ``request`` are one-shot
connections for a launcher or a command.

It never starts a service and never touches a lock: it connects to the socket path it is given, and nothing else. A
client in a Harness's sandbox, where the lock directory's parents show no owner, still connects (the checks of
core/file_lock.py are the service's launcher's, not a client's). Waiting for a service that is not there yet is the
caller's choice (``wait``): a request is never queued anywhere but in the service."""
from __future__ import annotations

from dataclasses import dataclass
import itertools
import os
from pathlib import Path
import socket
import threading
import time

from covey.state import version, wire

TIMEOUT = 5.0
BACKOFF = (0.05, 2.0)  # A waiting call's first pause, doubled up to the second.


class Unreachable(OSError):
    """No answer came: no service took the request, or the connection failed before its answer."""


class Uncertain(Unreachable):
    """The request went out whole but no answer came back: the service may have done it. A write that is not safe to do
    twice (``replay_safe``) is not sent again on its own; the caller decides."""


# Ops that read, or whose second run leaves what the first left (or, for counters, only a gap): asked again on their
# own after an answer that never came.
_REPLAY_SAFE = frozenset({
    "ping", "status", "kv.get", "kv.list", "table.get", "table.list", "table.count", "meta.get", "changes.since",
    "changes.watch", "kv.put", "kv.delete", "meta.put", "meta.next_seq", "meta.raise_seq",
    "client_op.finish", "client_op.put", "client_op.delete", "topic.mark_seen", "channel.delete", "page_op.put",
})


def _step_replay_safe(op: str, args: dict) -> bool:
    if op in ("table.upsert", "table.delete"):
        return args.get("expect_rev") is None
    if op == "client_op.claim":
        # The service hands the call naming the claim's attempt its own claim back; without one a resend would find
        # the claim it made taken.
        return bool(args.get("attempt"))
    if op == "channel.upsert":
        row = args.get("row") if isinstance(args.get("row"), dict) else {}
        return bool(row.get("message_id")) or args.get("match_empty_msg", True) is not False
    return op in _REPLAY_SAFE


def replay_safe(op: str, args: dict) -> bool:
    """Whether ``op`` may be sent again when its first answer was lost after the request went out."""
    if op != "tx.batch":
        return _step_replay_safe(op, args)
    steps = args.get("ops") if isinstance(args.get("ops"), list) else []
    names = {"upsert": "table.upsert", "delete": "table.delete", "channel_upsert": "channel.upsert",
             "meta_next_seq": "meta.next_seq", "meta_raise_seq": "meta.raise_seq", "meta_put": "meta.put",
             "client_op_claim": "client_op.claim", "client_op_finish": "client_op.finish",
             "client_op_put": "client_op.put", "client_op_delete": "client_op.delete", "topic_mark_seen": "topic.mark_seen",
             "page_op_put": "page_op.put"}
    return all(isinstance(step, dict) and isinstance(step.get("args"), dict)
               and _step_replay_safe(names.get(step.get("op"), ""), step["args"]) for step in steps)


class Refused(Exception):
    """The service answered with an error: ``code`` (wire.CODES), its message and optional structured ``detail``."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.detail = code, message, detail


@dataclass
class Answer:
    """An answer as the wire carries it, checked once here."""
    ok: bool
    result: dict
    code: str
    message: str
    epoch: int | None
    generation: str | None = None
    mode: str | None = None
    detail: dict | None = None


def parse(raw: dict | None, request_id: int) -> Answer:
    if raw is None or raw.get("id") != request_id:
        raise Unreachable("the connection ended, or answered another request")
    error = raw.get("error") if isinstance(raw.get("error"), dict) else {}
    result = raw.get("result") if isinstance(raw.get("result"), dict) else {}
    raw_epoch = raw.get("epoch")
    epoch = raw_epoch if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) else None
    raw_gen = raw.get("generation")
    generation = raw_gen if isinstance(raw_gen, str) and raw_gen else None
    raw_mode = raw.get("mode")
    mode = raw_mode if isinstance(raw_mode, str) and raw_mode else None
    raw_detail = error.get("detail")
    detail = raw_detail if isinstance(raw_detail, dict) else None
    return Answer(bool(raw.get("ok")), result, str(error.get("code") or "internal"), str(error.get("message") or ""),
                  epoch, generation, mode, detail)


def _send_and_read(sock: socket.socket, frame: bytes, request_id: int, timeout: float) -> Answer:
    try:
        sock.settimeout(timeout)
        sock.sendall(frame)
    except OSError as exc:
        # A frame is length-prefixed: one that did not go out whole is never read as a request.
        raise Unreachable(f"{type(exc).__name__}: {exc}") from None
    try:
        raw = wire.receive(sock)
    except wire.TooLarge:
        raise
    except (OSError, ValueError) as exc:
        raise Uncertain(f"{type(exc).__name__}: {exc}") from None
    if raw is None or raw.get("id") != request_id:
        raise Uncertain("the connection ended, or answered another request")
    return parse(raw, request_id)


def exchange(sock: socket.socket, request_id: int, op: str, args: dict, timeout: float) -> Answer:
    """Send one request on ``sock`` and read its answer; wire.TooLarge when a frame is over the limit, Unreachable when
    the wire fails."""
    frame = wire.encode({"id": request_id, "op": op, "args": args})
    return _send_and_read(sock, frame, request_id, timeout)


def connect(path: Path | str, timeout: float) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(path))
    except OSError as exc:
        sock.close()
        raise Unreachable(f"{type(exc).__name__}: {exc}") from None
    return sock


def _watch_timeout(wait_ms: int, timeout: float | None) -> float:
    if timeout is not None:
        return timeout
    if isinstance(wait_ms, int) and not isinstance(wait_ms, bool):
        return TIMEOUT + max(0, min(wait_ms, wire.WATCH_WAIT_MAX_MS)) / 1000.0
    return TIMEOUT


def introduce(
    sock: socket.socket,
    role: str,
    release: str,
    timeout: float,
    *,
    proto_min: int = version.PROTO_MIN,
    proto_max: int = version.CLIENT_PROTO,
) -> dict:
    said = exchange(
        sock,
        0,
        "hello",
        {"proto_min": proto_min, "proto_max": proto_max, "role": role, "release": release, "pid": os.getpid()},
        timeout,
    )
    if not said.ok:
        raise Refused(said.code, said.message, said.detail)
    return said.result


def ping(path: Path | str, timeout: float = 1.0) -> dict:
    """What the service at ``path`` says of itself (no handshake: a launcher of any release asks so); Unreachable."""
    with connect(path, timeout) as sock:
        answer = exchange(sock, 1, "ping", {}, timeout)
    if not answer.ok:
        raise Refused(answer.code, answer.message, answer.detail)
    return answer.result


def request(
    path: Path | str,
    op: str,
    args: dict | None = None,
    *,
    role: str = "command",
    timeout: float = TIMEOUT,
    proto_min: int = version.PROTO_MIN,
    proto_max: int = version.CLIENT_PROTO,
) -> dict:
    """One request on a connection of its own (with its handshake), closed after: a command's or a launcher's."""
    with connect(path, timeout) as sock:
        introduce(sock, role, "", timeout, proto_min=proto_min, proto_max=proto_max)
        answer = exchange(sock, 1, op, args or {}, timeout)
    if not answer.ok:
        raise Refused(answer.code, answer.message, answer.detail)
    return answer.result


def changes_watch(
    path: Path | str,
    generation: str,
    after_seq: int = 0,
    *,
    limit: int = wire.PAGE_ROWS,
    wait_ms: int = wire.WATCH_WAIT_DEFAULT_MS,
    role: str = "watcher",
    timeout: float | None = None,
) -> dict:
    """One-shot ``changes.watch`` over a protocol v3 handshake (``hello(proto_min=3, proto_max=3)``)."""
    return request(
        path,
        "changes.watch",
        {"generation": generation, "after_seq": after_seq, "limit": limit, "wait_ms": wait_ms},
        role=role,
        timeout=_watch_timeout(wait_ms, timeout),
        proto_min=3,
        proto_max=3,
    )


class Client:
    """Requests to the service at ``path`` from any thread, each thread on its own connection (see the module)."""

    def __init__(
        self,
        path: Path | str,
        role: str,
        release: str = "",
        *,
        proto_min: int = version.PROTO_MIN,
        proto_max: int = version.CLIENT_PROTO,
    ):
        self.path, self.role, self.release = str(path), role, release
        self.proto_min, self.proto_max = proto_min, proto_max
        self.local = threading.local()
        self.ids = itertools.count(1)

    @property
    def epoch(self) -> int | None:
        """The service's epoch in this thread's last answer: another one means another process."""
        return getattr(self.local, "epoch", None)

    @property
    def epoch_changed(self) -> bool:
        """Whether this thread's last answer came from a different service epoch than its previous one."""
        return getattr(self.local, "epoch_changed", False)

    @property
    def generation(self) -> str | None:
        """The database's generation in this thread's last answer."""
        return getattr(self.local, "generation", None)

    @property
    def generation_changed(self) -> bool:
        """Whether this thread's last answer came from a different database generation than its previous one."""
        return getattr(self.local, "generation_changed", False)

    def connection(self, timeout: float) -> socket.socket:
        sock = getattr(self.local, "sock", None)
        if sock is not None:
            return sock
        sock = connect(self.path, timeout)
        try:
            introduce(sock, self.role, self.release, timeout, proto_min=self.proto_min, proto_max=self.proto_max)
        except Uncertain as exc:
            sock.close()
            raise Unreachable(f"no answer to hello: {exc}") from None  # The request itself never went out.
        except BaseException:
            sock.close()
            raise
        self.local.sock = sock
        return sock

    def close(self) -> None:
        """Close this thread's connection: the next request opens another."""
        sock = getattr(self.local, "sock", None)
        self.local.sock = None
        if sock is not None:
            sock.close()

    def call(self, op: str, args: dict | None = None, *, timeout: float = TIMEOUT, wait: float = 0.0) -> dict:
        """``op``'s result. With ``wait``, an unreachable or busy service is asked again, after a pause from 50 ms doubling
        up to 2 s, until ``wait`` seconds have passed; a request that went out with no answer back (Uncertain) is asked
        again only when ``replay_safe``. Unreachable (Uncertain), or Refused with the service's error."""
        deadline, pause = time.monotonic() + wait, BACKOFF[0]
        args = args or {}
        while True:
            try:
                return self.once(op, args, timeout)
            except (Unreachable, Refused) as exc:
                if (isinstance(exc, Refused) and exc.code != "busy") or time.monotonic() + pause > deadline:
                    raise
                if isinstance(exc, Uncertain) and not replay_safe(op, args):
                    raise
            time.sleep(pause)
            pause = min(pause * 2, BACKOFF[1])

    def changes_watch(
        self,
        generation: str,
        after_seq: int = 0,
        *,
        limit: int = wire.PAGE_ROWS,
        wait_ms: int = wire.WATCH_WAIT_DEFAULT_MS,
        timeout: float | None = None,
    ) -> dict:
        """Long-poll ``changes.watch`` on this thread's connection with socket timeout padded above ``wait_ms``."""
        return self.call(
            "changes.watch",
            {"generation": generation, "after_seq": after_seq, "limit": limit, "wait_ms": wait_ms},
            timeout=_watch_timeout(wait_ms, timeout),
        )

    def once(self, op: str, args: dict, timeout: float) -> dict:
        request_id = next(self.ids)
        frame = wire.encode({"id": request_id, "op": op, "args": args})
        sock = self.connection(timeout)
        try:
            answer = _send_and_read(sock, frame, request_id, timeout)
        except (Unreachable, wire.TooLarge):
            self.close()
            raise
        if answer.epoch is not None:
            previous = getattr(self.local, "epoch", None)
            self.local.epoch_changed = previous is not None and answer.epoch != previous
            self.local.epoch = answer.epoch
        if answer.generation is not None:
            prev_gen = getattr(self.local, "generation", None)
            self.local.generation_changed = prev_gen is not None and answer.generation != prev_gen
            self.local.generation = answer.generation
        if not answer.ok:
            raise Refused(answer.code, answer.message, answer.detail)
        return answer.result

