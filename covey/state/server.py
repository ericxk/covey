"""The state service (docs/state-service.md): single-process SQLite WAL server with automatic local/network tiering.

On a local disk, opens ``<state>/state/covey.sqlite`` directly and runs synchronous housekeeping ticks. On a network
disk, binds its local Unix socket first so ``ping``/``hello``/``status`` answer during observation and recovery, claims
an immutable epoch with preallocated dual-slot heartbeats (``lease.py``), recovers a local SQLite copy (``recover.py``),
and replicates chained-checksum WAL segments and cycle-boundary frozen snapshots in background threads (``wal_ship.py``).
Standard library and covey/state only.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import queue
import select
import signal
import socket
import sqlite3
import sys
import threading
import time
import urllib.parse
import uuid

from covey.state import db, fs, lease, ops, place, recover, schema, version, wal_ship, wire

TICK = 10.0
LOG_BYTES = 4 * 1024 * 1024
LOG_KEEP = 3
FLUSH_BUDGET = wal_ship.FLUSH_BUDGET  # 8.0s hard shutdown WAL flush budget.
DRAIN_WAIT = 15.0
INSTANCE_WAIT = 20.0  # Strictly greater than DRAIN_WAIT + 2 so slow handovers complete cleanly.
CLIENTS_MAX = 256
WATCHERS_MAX = 16
EXITS_KEPT = 10
SLOW = 1.0  # A request that took longer is counted and logged: the disk, most likely.
FAILED = 1  # The exit code for what db.EXIT_CODES does not name: lock contention or socket bind failure.
SIGNALS = {signal.SIGTERM: "SIGTERM", signal.SIGINT: "SIGINT"}
# An answer echoes its request's id and kv.put its names: kept short, they fit the margin a write's answer keeps under
# the frame (ops.RESULT_BUDGET), so no write commits and then fails to answer.
NAME_MAX = 1024
RELEASE = Path(__file__).resolve().parents[2]
STOP = object()  # Last on the database thread's queue: what came before it is done, then the database is closed.


class RpcError(Exception):
    """Typed protocol error mapped directly to ``wire.CODES`` without condemning the database."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


class Log:
    """The service's log (``state.log``): rotates at LOG_BYTES keeping LOG_KEEP archives and rebinds stdout/stderr."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.unrotated = None  # Why the last rotation failed, said once.

    def __call__(self, text: str) -> None:
        with self.lock:
            with contextlib.suppress(OSError):
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}", file=sys.stderr, flush=True)
            self.rotate()

    def tidy(self) -> None:
        with self.lock:
            self.rotate()

    def rotate(self) -> None:
        try:
            mine = os.fstat(2)
            if mine.st_size < LOG_BYTES or not os.path.samestat(mine, os.stat(self.path)):
                return
            for number in range(LOG_KEEP - 1, 0, -1):
                with contextlib.suppress(FileNotFoundError):
                    os.replace(f"{self.path}.{number}", f"{self.path}.{number + 1}")
            os.replace(self.path, f"{self.path}.1")
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            if self.unrotated != str(exc):
                with contextlib.suppress(OSError):
                    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} log not rotated: {exc}", file=sys.stderr, flush=True)
            self.unrotated = str(exc)
            return
        self.unrotated = None
        try:
            with contextlib.suppress(OSError):
                sys.stdout.flush()
            with contextlib.suppress(OSError):
                sys.stderr.flush()
            os.dup2(fd, 1)
            os.dup2(fd, 2)
        except OSError as exc:
            self.unrotated = str(exc)
        finally:
            os.close(fd)


class Job:
    """A request for the database thread, and what it came to once ``done``."""

    def __init__(self, run):
        self.run = run
        self.done = threading.Event()
        self.result = None
        self.error = None  # (code, message) or (code, message, detail) of wire.CODES


def record_exit(lock_root: str | None, key: str, code: int, why: str, log: Log) -> None:
    """Write down a non-zero exit in ``state-<key>.exit.json``, for a launcher that cannot see the exit code."""
    path = place.exit_path(lock_root, key)
    try:
        try:
            kept = (place.load(path) or {}).get("exits") or []
        except ValueError:
            kept = []  # A file cut short by a crash: the exits start over.
        kept = [item for item in kept if isinstance(item, dict)][-(EXITS_KEPT - 1):]
        place.save(
            path,
            {
                "exits": [
                    *kept,
                    {"code": code, "at": time.time(), "pid": os.getpid(), "why": place.clip(why, 300)},
                ]
            },
        )
    except OSError as exc:
        log(f"exit {code} not written down in {path}: {exc}")


class Service:
    """One state directory's service while it runs."""

    def __init__(
        self,
        state_dir: Path,
        lock_root: str | None,
        log: Log,
        local_dir: Path | None = None,
        log_dir: Path | None = None,
        tiered: bool | None = None,
    ):
        self.state_dir, self.lock_root, self.log = Path(state_dir), lock_root, log
        self.key = place.service_key(self.state_dir)
        self.folder = place.folder(self.state_dir)
        self.tiered = fs.inspect(self.state_dir).tier == "network" if tiered is None else bool(tiered)
        if local_dir is None or log_dir is None:
            default_local, default_log = place.default_local_dirs(self.state_dir)
            self.local_dir = Path(local_dir) if local_dir is not None else default_local
            self.log_dir = Path(log_dir) if log_dir is not None else default_log
        else:
            self.local_dir, self.log_dir = Path(local_dir), Path(log_dir)

        self.jobs: queue.Queue = queue.Queue()
        self.stopping = threading.Event()
        self.draining = threading.Event()
        self.closed = threading.Event()  # The database thread took STOP or ended: no job runs any more.
        self._sidecar_stop = threading.Event()
        self.code, self.why = 0, ""
        self.database: db.Database | None = None
        self.lease_mgr: lease.LeaseManager | None = None
        self.shipper: wal_ship.WalShipper | None = None
        self.mode: dict | None = None  # mode.json's object, None when it cannot be read.
        self.warm = not self.tiered
        self.recovering = self.tiered
        self.replica_state = "observing" if self.tiered else "local"
        self.meta_sync_pending = False
        self.wal_backlog_warn = False
        self._auth_epoch = 0
        self._sidecar_threads: list[threading.Thread] = []

        # Lightweight notification condition variable for change-stream subscribers.
        self.change_cond = threading.Condition()
        self.last_change_seq = 0
        self._watchers = 0

        self.started = time.time()
        self.last_request = time.monotonic()
        self.clients: set[socket.socket] = set()
        self.clients_lock = threading.Lock()
        self.slow = 0
        self.socket: Path | None = None
        self.signaled = None  # Signal name written by the async-signal-safe handler without taking any lock.
        self.wake_w: socket.socket | None = None
        self.wake_fd: int | None = None

    # -- what is known without the database thread --
    @property
    def mode_name(self) -> str | None:
        name = (self.mode or {}).get("mode")
        return name if name in ("file", "db") else None

    @property
    def current_epoch(self) -> int:
        if self.database is not None:
            return self.database.epoch
        if self.lease_mgr is not None:
            return self.lease_mgr.epoch
        return 0

    @property
    def current_generation(self) -> str:
        if self.database is not None:
            return self.database.generation
        return ""

    @property
    def lease_state(self) -> str:
        if not self.tiered:
            return "local"
        if self.lease_mgr is not None:
            return self.lease_mgr.lease_state
        return "observing"

    def is_draining(self) -> bool:
        return self.draining.is_set() or self.signaled is not None

    def notify_change(self, new_seq: int) -> None:
        with self.change_cond:
            if new_seq > self.last_change_seq:
                self.last_change_seq = new_seq
            self.change_cond.notify_all()

    def _notify_watchers(self) -> None:
        with self.change_cond:
            self.change_cond.notify_all()

    def wake(self) -> None:
        sock = self.wake_w
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.send(b"1")

    def handle_signal(self, number: int, _frame=None) -> None:
        """Async-signal-safe handler: records the signal without locks and wakes accept()."""
        if self.signaled is None:
            self.signaled = SIGNALS.get(number, f"signal {number}")
        fd = self.wake_fd
        if fd is not None:
            try:
                os.write(fd, b"1")
            except OSError:
                pass

    def ping(self) -> dict:
        info = {
            "pid": os.getpid(),
            "service_version": version.SERVICE_VERSION,
            "schema_version": version.SCHEMA_VERSION,
            "proto_min": version.PROTO_MIN,
            "proto_max": version.PROTO_MAX,
            "epoch": self.current_epoch,
            "generation": self.current_generation,
            "mode": self.mode_name,
            "busy": self.is_draining() or not self.warm,
            "warm": self.warm,
            "recovering": self.recovering,
            "tiered": self.tiered,
            "lease_state": self.lease_state,
            "replica_state": self.replica_state,
            "uptime": round(time.time() - self.started, 1),
            "release": str(RELEASE),
        }
        if self.tiered:
            info["lease_epoch"] = self.lease_mgr.epoch if self.lease_mgr is not None else 0
        return info

    def hello(self, args: dict) -> dict | None:
        """The handshake's answer: the highest protocol both speak, with what ``ping`` says; None when none is."""
        low, high = args.get("proto_min"), args.get("proto_max")
        if not isinstance(low, int) or isinstance(low, bool) or not isinstance(high, int) or isinstance(high, bool):
            return None
        proto = min(high, version.PROTO_MAX)
        return {"proto": proto, **self.ping()} if proto >= max(low, version.PROTO_MIN) else None

    def reply(
        self,
        request_id,
        result: dict | None = None,
        error: tuple[str, str] | tuple[str, str, dict | None] | None = None,
    ) -> dict:
        answer = {"id": request_id, "ok": error is None}
        if error is None:
            answer["result"] = result or {}
        else:
            err_body: dict = {"code": error[0], "message": error[1]}
            if len(error) > 2 and error[2] is not None:
                err_body["detail"] = error[2]
            answer["error"] = err_body
        return {
            **answer,
            "epoch": self.current_epoch,
            "generation": self.current_generation,
            "mode": self.mode_name,
        }

    def _status_snapshot(self) -> dict:
        """Non-blocking status metadata used during recovery (outside the database thread)."""
        with self.clients_lock:
            clients = len(self.clients)
        info = {
            **self.ping(),
            "db_bytes": 0,
            "wal_bytes": 0,
            "meta": [],
            "meta_more": False,
            "lock_root": self.lock_root,
            "local_dir": str(self.local_dir),
            "log_dir": str(self.log_dir),
            "socket": str(self.socket),
            "log": str(self.log.path),
            "clients": clients,
            "slow_requests": self.slow,
            "checkpoint_seconds": None,
            "checkpoint_age": 0.0,
            "last_change_seq": self.last_change_seq,
        }
        if self.tiered:
            info.update(self._tiered_metrics())
        return info

    def _tiered_metrics(self) -> dict:
        shipper = self.shipper
        mgr = self.lease_mgr
        return {
            "lease_epoch": mgr.epoch if mgr else 0,
            "wal_cycle": shipper.wal_cycle if shipper else 0,
            "shipped_offset": shipper.shipped_offset if shipper else 0,
            "unshipped_bytes": shipper.unshipped_bytes() if shipper else 0,
            "last_hb_age": mgr.hb_age() if mgr else None,
            "own_snapshot_published": shipper.own_snapshot_published if shipper else False,
            "pending_generation_publish": shipper.pending_generation_publish if shipper else False,
            "meta_sync_pending": self.meta_sync_pending,
            "wal_backlog_warn": self.wal_backlog_warn,
        }

    def answer(self, request: dict, introduced: bool) -> tuple[dict, bool]:
        """The answer to ``request`` on a connection that said ``hello`` (``introduced``) or not."""
        request_id, op, args = request.get("id"), request.get("op"), request.get("args", {})
        if not (request_id is None or (isinstance(request_id, int) and not isinstance(request_id, bool)
                                       and -ops.INT64 <= request_id < ops.INT64)
                or (isinstance(request_id, str) and len(request_id) <= 64)):
            return self.reply(None, error=("bad_request", "a request's id is an integer or at most 64 characters")), introduced
        if not isinstance(op, str) or not isinstance(args, dict):
            return self.reply(request_id, error=("bad_request", "a request is {id, op, args}")), introduced
        if op == "ping":
            return self.reply(request_id, self.ping()), introduced
        if op == "hello":
            said = self.hello(args)
            if said is None:
                return (
                    self.reply(
                        request_id,
                        error=(
                            "proto_unsupported",
                            f"this service speaks protocols {version.PROTO_MIN}..{version.PROTO_MAX}",
                        ),
                    ),
                    introduced,
                )
            return self.reply(request_id, said), True
        if not introduced:
            return self.reply(request_id, error=("bad_request", "say hello first")), introduced
        if op == "drain":
            self.drain(f"asked by {args.get('by') or 'a client'}")
            return self.reply(request_id, {"draining": True}), introduced
        if op == "status":
            if self.is_draining():
                return self.reply(request_id, error=("busy", "the service is draining")), introduced
            if not self.warm or self.database is None:
                return self.reply(request_id, self._status_snapshot()), introduced
            return self.reply(request_id, *self.on_database(op, lambda: self.status(args))), introduced
        if op == "changes.watch":
            return self.reply(request_id, *self.watch_changes(args)), introduced
        handler = DATABASE_OPS.get(op)
        if handler is None:
            return self.reply(request_id, error=("unknown_op", op)), introduced
        if not self.warm or self.database is None:
            return self.reply(request_id, error=("busy", "the service is recovering")), introduced
        if op == "backup.create":
            return self.reply(request_id, *self.backup_create(args)), introduced
        return self.reply(request_id, *self.on_database(op, lambda: handler(self, args))), introduced

    def watch_changes(
        self, args: dict
    ) -> tuple[dict | None, tuple[str, str] | tuple[str, str, dict | None] | None]:
        """Long-poll ``changes`` on the connection thread without holding the database thread or counting as SLOW."""
        if self.is_draining():
            return None, ("busy", "the service is draining")
        if self.closed.is_set():
            return None, ("busy", "the service is stopping")
        if not self.warm or self.database is None:
            return None, ("busy", "the service is recovering")
        req_gen = args.get("generation")
        after_seq = args.get("after_seq", 0)
        raw_limit = args.get("limit", wire.PAGE_ROWS)
        raw_wait = args.get("wait_ms", wire.WATCH_WAIT_DEFAULT_MS)
        if not isinstance(req_gen, str) or not req_gen:
            return None, ("bad_request", "changes.watch requires generation")
        if not isinstance(after_seq, int) or isinstance(after_seq, bool) or not -ops.INT64 <= after_seq < ops.INT64:
            return None, ("bad_request", "changes.watch after_seq must be a 64-bit integer")
        if not isinstance(raw_limit, int) or isinstance(raw_limit, bool):
            return None, ("bad_request", "changes.watch limit must be an integer")
        if not isinstance(raw_wait, int) or isinstance(raw_wait, bool):
            return None, ("bad_request", "changes.watch wait_ms must be an integer")
        limit = max(1, min(raw_limit, wire.PAGE_ROWS))
        wait_ms = max(0, min(raw_wait, wire.WATCH_WAIT_MAX_MS))
        query_args = {"generation": req_gen, "after_seq": after_seq, "limit": limit}

        with self.change_cond:
            if self._watchers >= WATCHERS_MAX:
                return None, ("busy", f"too many change watchers (max {WATCHERS_MAX})")
            self._watchers += 1
        try:
            result, error = self.on_database("changes.watch", lambda: self.op_changes_since(query_args))
            if error is not None or result is None or result["rows"] or wait_ms == 0:
                return result, error
            with self.change_cond:
                self.change_cond.wait_for(
                    lambda: (
                        self.last_change_seq > after_seq
                        or self.current_generation != req_gen
                        or self.is_draining()
                        or self.stopping.is_set()
                        or self.closed.is_set()
                    ),
                    timeout=wait_ms / 1000.0,
                )
            if self.is_draining():
                return None, ("busy", "the service is draining")
            if self.stopping.is_set() or self.closed.is_set():
                return None, ("busy", "the service is stopping")
            return self.on_database("changes.watch", lambda: self.op_changes_since(query_args))
        finally:
            with self.change_cond:
                self._watchers -= 1

    def on_database(
        self, op: str, run
    ) -> tuple[dict | None, tuple[str, str] | tuple[str, str, dict | None] | None]:
        """``run`` on the database thread: (result, None), or (None, error) when it failed or the service is closing."""
        if self.is_draining():
            return None, ("busy", "the service is draining")
        if self.closed.is_set():
            return None, ("busy", "the service is stopping")
        job = Job(run)
        started = time.monotonic()
        self.jobs.put(job)
        while not job.done.wait(0.5):
            if self.closed.is_set():
                return None, ("busy", "the service is stopping")
        took = time.monotonic() - started
        if took > SLOW:
            self.slow += 1
            self.log(f"slow request: {op} took {took:.1f}s")
        return job.result, job.error

    def _require_writable(self) -> None:
        """Pure in-memory write-transaction gate on the database thread (<45s lease renewal on network tier)."""
        if not self.tiered or self.lease_mgr is None:
            return
        decision = self.lease_mgr.check_write_gate()
        if decision == "allow":
            return
        if decision == "enter_ro" or decision == "reject_degraded_ro":
            self.replica_state = "degraded_ro"
            raise RpcError("busy", "replica_isolated")
        if decision == "reject_unclaimed_ro":
            self.replica_state = "unclaimed_ro"
            raise RpcError("busy", "replica_unclaimed_ro")
        if decision == "fenced":
            self._handle_fenced_on_db_thread()
            raise RpcError("busy", "replica_fenced")
        raise RpcError("busy", f"replica_{decision}")

    # -- RPC handlers (database thread) --
    def status(self, args: dict) -> dict:
        assert self.database is not None
        rows, more = wire.page([{"k": key, "v": value} for key, value in sorted(self.database.meta.items())])
        with self.clients_lock:
            clients = len(self.clients)
        result = {
            **self.ping(),
            **self.database.sizes(),
            "meta": rows,
            "meta_more": more,
            "lock_root": self.lock_root,
            "local_dir": str(self.local_dir),
            "log_dir": str(self.log_dir),
            "socket": str(self.socket),
            "log": str(self.log.path),
            "clients": clients,
            "slow_requests": self.slow,
            "checkpoint_seconds": self.database.checkpoint_seconds,
            "checkpoint_age": round(time.monotonic() - self.database.checkpointed_at, 1),
            "last_change_seq": self.last_change_seq,
        }
        if self.tiered:
            result.update(self._tiered_metrics())
        return result

    def op_mode_reload(self, args: dict) -> dict:
        self.mode = self.read_mode(allow_fallback=self.tiered)
        return {"mode": self.mode_name, "mode_doc": self.mode}

    def op_mode_flip(self, args: dict) -> dict:
        self._require_writable()
        target_mode = args.get("to")
        if target_mode is not None and target_mode not in ("file", "db"):
            raise RpcError("bad_request", f"mode.flip target must be 'file' or 'db', got {target_mode!r}")
        current = self.read_mode(allow_fallback=self.tiered) or {"mode": "file", "flip_hold": False, "mode_epoch": 0}
        expected = args.get("expected_mode")
        if expected is not None and current.get("mode") != expected:
            raise RpcError("mode_changed", f"expected mode {expected!r}, current is {current.get('mode')!r}")
        next_mode = target_mode if target_mode is not None else str(current.get("mode") or "file")
        next_epoch = int(current.get("mode_epoch", 0)) + (1 if next_mode != current.get("mode") else 0)
        if "flip_hold" in args:
            raw_hold = args["flip_hold"]
            # It stays in mode.json: a hold whose end place.flip_hold_active cannot compare would never end, or fail each
            # request that looks at it.
            ends = raw_hold.get("expires_at") if isinstance(raw_hold, dict) else None
            if not (raw_hold is None or isinstance(raw_hold, (bool, dict))) or not (
                    ends is None or (type(ends) in (int, float) and -ops.INT64 <= ends < ops.INT64)):
                raise RpcError("bad_request", "mode.flip flip_hold is true, false or an object whose expires_at is a time")
            next_hold = False if (raw_hold is False or raw_hold is None) else raw_hold
        else:
            next_hold = False if target_mode is not None else current.get("flip_hold", False)
        updated = {"mode": next_mode, "flip_hold": next_hold, "mode_epoch": next_epoch}
        if self.tiered:
            try:
                place.save(self.folder / place.MODE, updated)
            except OSError as exc:
                self.log(f"mode.flip write failed on network disk: {exc}")
                code = "busy" if exc.errno in lease.FULL_ERRNOS else "internal"
                raise RpcError(code, f"mode.flip write failed: {exc}") from None
        else:
            place.save(self.folder / place.MODE, updated)
        self.mode = updated
        return {"mode": self.mode_name, "mode_doc": updated}

    def op_reserve_card_seq(self, args: dict) -> dict:
        assert self.database is not None
        self._require_writable()
        channel_id = args.get("channel_id")
        card_id = args.get("card_id")
        field = args.get("field", "seq")
        if not isinstance(channel_id, str) or not channel_id or not isinstance(card_id, str) or not card_id:
            raise RpcError("bad_request", "channel.reserve_card_seq requires non-empty channel_id and card_id")
        if field not in ("seq", "config_seq"):
            raise RpcError("bad_request", f"invalid sequence field: {field!r}")
        return self.database.reserve_card_seq(channel_id, card_id, field)

    def _backup_dest(self, args: dict) -> Path:
        """``backup.create``'s ``dest``: the absolute path of a file that is not one of the service's own. A relative path
        would be taken from the service's working directory, which no client knows. A backup moved over the running
        database leaves the service writing to a file no longer there, its later writes gone at the next start; one moved
        over its socket leaves a service no client reaches, not even to drain it. And the folder a ``..`` follows would be
        made on the way (``mkdir(parents=True)``), in the service's own or not."""
        raw = args.get("dest")
        try:
            usable = isinstance(raw, str) and raw != "" and b"\0" not in os.fsencode(raw)
        except UnicodeEncodeError:
            usable = False
        if not usable:
            raise RpcError("bad_request", "backup.create requires dest path")
        dest = Path(raw)  # os.path below, not Path.is_dir: that raises for a name too long or a folder not to be read.
        if not dest.is_absolute() or ".." in dest.parts or raw.endswith(("/", "/.")) or os.path.isdir(dest):
            raise RpcError("bad_request", f"backup.create dest must be the absolute path of a file: {raw}")
        target = Path(os.path.realpath(dest.parent), dest.name)  # A link as dest is itself replaced, not what it names.
        own = (self.folder, self.local_dir, self.log_dir, place.lock_dir(self.lock_root))
        if any(target.is_relative_to(os.path.realpath(each)) for each in own):
            raise RpcError("bad_request", f"backup.create dest is among the service's own files: {raw}")
        return dest

    def _backup_failed(self, dest: Path, exc: BaseException) -> RpcError:
        self.log(f"backup.create to {dest} failed: {exc}")
        return RpcError("busy" if db.kind_of(exc) == "full" else "internal", f"backup.create failed: {exc}")

    def _backup_copy(self, tmp: Path, dest: Path) -> dict:
        assert self.database is not None
        try:
            return self.database.copy_to(tmp)
        except (OSError, sqlite3.Error) as exc:
            raise self._backup_failed(dest, exc) from None

    def _backup_seal(self, copied: dict, tmp: Path, dest: Path) -> dict:
        try:
            return {**db.seal_backup(tmp, dest), **copied}
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            raise self._backup_failed(dest, exc) from None

    def op_backup_create(self, args: dict) -> dict:
        """backup.create in one go on the calling thread; a client's request goes through ``backup_create``."""
        dest = self._backup_dest(args)
        tmp = db.backup_temp(dest)
        return self._backup_seal(self._backup_copy(tmp, dest), tmp, dest)

    def backup_create(self, args: dict) -> tuple[dict | None, tuple | None]:
        """backup.create from a client: only the copy waits on the database thread. Checking, hashing and moving the
        copy into place take seconds for a big database: they run on this connection's thread, so the requests of the
        other clients are not queued behind them."""
        try:
            dest = self._backup_dest(args)
            tmp = db.backup_temp(dest)
            copied, error = self.on_database("backup.create", lambda: self._backup_copy(tmp, dest))
            if error is not None:
                return None, error
            return self._backup_seal(copied, tmp, dest), None
        except RpcError as exc:
            return None, (exc.code, exc.message)

    def op_changes_since(self, args: dict) -> dict:
        assert self.database is not None
        req_gen = args.get("generation")
        after_seq = args.get("after_seq", 0)
        limit = args.get("limit", wire.PAGE_ROWS)
        if not isinstance(req_gen, str) or not req_gen:
            raise RpcError("bad_request", "changes.since requires generation")
        if not isinstance(after_seq, int) or isinstance(after_seq, bool) or not -ops.INT64 <= after_seq < ops.INT64:
            raise RpcError("bad_request", "changes.since after_seq must be a 64-bit integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            raise RpcError("bad_request", "changes.since limit must be a positive integer")
        verdict, payload = self.database.read_changes_since(req_gen, after_seq, limit)
        if verdict == "generation_changed":
            detail = {
                "reason": "generation_changed",
                "generation": payload["generation"],
                "min_seq": payload["min_changes_seq"],
                "head_seq": self.database.latest_change_seq(),
            }
            raise RpcError("generation_changed", f"generation {req_gen} != {payload['generation']}", detail=detail)
        if verdict == "cursor_expired":
            detail = {
                "reason": "trimmed",
                "generation": payload["generation"],
                "min_seq": payload["min_changes_seq"],
                "head_seq": self.database.latest_change_seq(),
            }
            raise RpcError(
                "cursor_expired",
                f"after_seq {after_seq} < min_changes_seq - 1 ({payload['min_changes_seq'] - 1})",
                detail=detail,
            )
        return payload

    def op_kv_put(self, args: dict) -> dict:
        assert self.database is not None
        self._require_writable()
        namespace = args.get("namespace")
        key = args.get("key")
        value = args.get("value")
        quiet = 1 if args.get("quiet") else 0
        if not isinstance(namespace, str) or not namespace or not isinstance(key, str) or not key:
            raise RpcError("bad_request", "kv.put requires non-empty namespace and key")
        if len(namespace) > NAME_MAX or len(key) > NAME_MAX:
            raise RpcError("bad_request", f"kv.put names are at most {NAME_MAX} characters")
        value_json = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        now = time.time()
        conn = self.database.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT revision FROM kv_settings WHERE namespace = ? AND key = ?",
                (namespace, key),
            ).fetchone()
            rev = int(row[0]) + 1 if row else 1
            conn.execute(
                "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
                "VALUES (?, ?, ?, 1, ?, ?) "
                "ON CONFLICT(namespace, key) DO UPDATE SET value_json = excluded.value_json, "
                "revision = excluded.revision, updated_at = excluded.updated_at",
                (namespace, key, value_json, rev, now),
            )
            seq = self.database.append_change("kv_settings", f"{namespace}:{key}", "upsert", rev, quiet)
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        self.database.dirty = True
        self.notify_change(seq)
        return {"namespace": namespace, "key": key, "revision": rev, "seq": seq}

    def op_kv_get(self, args: dict) -> dict:
        assert self.database is not None
        namespace = args.get("namespace")
        key = args.get("key")
        if not isinstance(namespace, str) or not namespace or not isinstance(key, str) or not key:
            raise RpcError("bad_request", "kv.get requires non-empty namespace and key")
        row = self.database.conn.execute(
            "SELECT value_json, revision, updated_at FROM kv_settings WHERE namespace = ? AND key = ?",
            (namespace, key),
        ).fetchone()
        if row is None:
            raise RpcError("not_found", f"kv_settings {namespace}:{key} not found")
        return {"namespace": namespace, "key": key, "value": json.loads(row[0]), "revision": int(row[1]), "updated_at": float(row[2])}

    def _run_read_op(self, handler, args: dict) -> dict:
        assert self.database is not None
        try:
            return handler(self.database, args)
        except ops.OpError as exc:
            raise RpcError(exc.code, exc.message, exc.detail) from None

    def _run_write_op(self, handler, args: dict) -> dict:
        assert self.database is not None
        self._require_writable()
        try:
            result, max_seq = handler(self.database, args)
        except ops.OpError as exc:
            raise RpcError(exc.code, exc.message, exc.detail) from None
        self.database.dirty = True
        if max_seq > 0:
            self.notify_change(max_seq)
        return result

    def op_load_staged(self, args: dict) -> dict:
        """Atomically swap a verified staged SQLite file into the running service (only in mode=file + active flip_hold)."""
        assert self.database is not None
        self.mode = self.read_mode(allow_fallback=self.tiered)
        if self.mode_name != "file":
            raise RpcError("mode_changed", f"database.load_staged requires mode='file', got {self.mode_name!r}")
        if not place.flip_hold_active(self.mode):
            raise RpcError("conflict", "database.load_staged requires an active flip_hold lease")

        raw_path = args.get("staging_path")
        expected_sha = args.get("expected_sha256")
        if not isinstance(raw_path, str) or not raw_path or not isinstance(expected_sha, str) or not expected_sha:
            raise RpcError("bad_request", "database.load_staged requires staging_path and expected_sha256")
        staging = Path(raw_path)
        if staging.is_symlink() or not staging.is_file():
            raise RpcError("bad_request", f"staging_path is not a regular file: {staging}")
        if (
            os.stat(staging).st_dev != os.stat(self.database.path).st_dev
            or os.stat(staging.parent).st_dev != os.stat(self.database.path.parent).st_dev
        ):
            raise RpcError("bad_request", "staging_path must reside on the same filesystem as the local database")
        if Path(f"{staging}-wal").exists() or Path(f"{staging}-shm").exists():
            raise RpcError("bad_request", "staging database must not have -wal or -shm sidecar files")

        actual_sha = wal_ship.sha256_file(staging)
        if actual_sha.lower() != expected_sha.strip().lower():
            raise RpcError("conflict", f"staging sha256 mismatch: expected {expected_sha}, got {actual_sha}")

        # Verify read-only integrity and schema version on the static (no -wal/-shm) staging file without spawning -shm.
        quoted_staging = urllib.parse.quote(os.fspath(staging.resolve()), safe="/")
        ro_conn = sqlite3.connect(f"file:{quoted_staging}?mode=ro&immutable=1", uri=True, timeout=0)
        try:
            if ro_conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RpcError("corrupt", "staging database failed PRAGMA integrity_check")
            row = ro_conn.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
            if row is None or str(row[0]) != str(version.SCHEMA_VERSION):
                raise RpcError("bad_request", f"staging schema_version must be {version.SCHEMA_VERSION}, got {row}")
            # Its version says nothing of how its tables were made: a column a migration adds and the staging lacks
            # would fail every call that names it once the staging is the database, and no start would add it then.
            missing = schema.missing_columns(ro_conn)
            if missing:
                raise RpcError("bad_request", f"staging tables lack {len(missing)} column(s): {', '.join(missing)}")
        except sqlite3.Error as exc:
            raise RpcError("corrupt", f"staging database unreadable: {exc}") from None
        finally:
            ro_conn.close()

        # Verify lease write gate (< 45s) and preempt any background snapshot before taking shipper locks.
        self._require_writable()
        cancel_acquired = False
        try:
            if self.shipper is not None:
                self.shipper.cancel_snapshot.set()
                cancel_acquired = True
                wait_until = time.monotonic() + 5.0
                while self.shipper.snapshot_in_flight and time.monotonic() < wait_until:
                    time.sleep(0.02)
                if self.shipper.snapshot_in_flight:
                    raise RpcError("busy", "background snapshot still in flight; retry database.load_staged")

            # Copy caller's staging file into an internal sibling before stamping meta so retries keep staging SHA-256 intact.
            new_generation = uuid.uuid4().hex
            next_epoch = self.database.epoch + 1
            staged_copy = self.local_dir / f".load_staged.{uuid.uuid4().hex}.sqlite"
            try:
                with open(staging, "rb") as src, open(staged_copy, "wb") as dst:
                    while True:
                        chunk = src.read(wal_ship.SNAP_CHUNK_BYTES)
                        if not chunk:
                            break
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.chmod(staged_copy, 0o600)

                rw_conn = sqlite3.connect(str(staged_copy), timeout=0, isolation_level=None)
                try:
                    rw_conn.execute("PRAGMA locking_mode=EXCLUSIVE")
                    rw_conn.execute("PRAGMA journal_mode=WAL")
                    rw_conn.execute("BEGIN IMMEDIATE")
                    try:
                        rw_conn.executemany(
                            "INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)",
                            [
                                ("schema_version", str(version.SCHEMA_VERSION)),
                                ("generation", new_generation),
                                ("epoch", str(next_epoch)),
                                ("min_changes_seq", "1"),
                            ],
                        )
                        rw_conn.execute("COMMIT")
                    except BaseException:
                        with contextlib.suppress(sqlite3.Error):
                            rw_conn.execute("ROLLBACK")
                        raise
                    rw_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                finally:
                    rw_conn.close()
                for suffix in ("-wal", "-shm"):
                    with contextlib.suppress(FileNotFoundError):
                        Path(f"{staged_copy}{suffix}").unlink()

                def swap_files() -> str:
                    assert self.database is not None
                    db_path = self.database.path
                    with contextlib.suppress(sqlite3.Error):
                        self.database.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    self.database.close()
                    try:
                        os.replace(staged_copy, db_path)
                        for stale in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), self.local_dir / place.SHIP_STATE):
                            with contextlib.suppress(FileNotFoundError):
                                stale.unlink()
                        place.fsync_dir(db_path.parent)
                        self.database = db.open_database(self.local_dir, tiered=self.tiered, skip_migrate=True)
                        self.last_change_seq = self.database.latest_change_seq()
                    except BaseException as swap_exc:
                        try:
                            self.database = db.open_database(self.local_dir, tiered=self.tiered, skip_migrate=True)
                            self.last_change_seq = self.database.latest_change_seq()
                        except Exception as reopen_exc:  # noqa: BLE001 - live database handle unrecoverable; service must exit fatal
                            self.database = None
                            raise db.Fatal(
                                "lost",
                                f"database.load_staged swap failed ({swap_exc}) and reopen failed: {reopen_exc}",
                            ) from None
                        if isinstance(swap_exc, OSError):
                            raise RpcError("busy", f"database.load_staged replace failed: {swap_exc}") from None
                        raise
                    with contextlib.suppress(OSError):
                        staging.unlink()
                    return self.database.generation

                if self.shipper is not None:
                    self.shipper.reset_for_staged_load(swap_files)
                else:
                    swap_files()
            finally:
                for leftover in (staged_copy, Path(f"{staged_copy}-wal"), Path(f"{staged_copy}-shm")):
                    with contextlib.suppress(OSError):
                        leftover.unlink()

            if self.tiered:
                lease_ep = self.lease_mgr.epoch if self.lease_mgr is not None else self.database.epoch
                recover.mark_local_dirty(self.local_dir, lease_ep, self.database.generation)
            self.notify_change(self.last_change_seq)
            meta_doc = {"schema_version": version.SCHEMA_VERSION, "generation": self.database.generation}
            try:
                place.save(self.folder / place.META, meta_doc)
                self.meta_sync_pending = False
            except OSError as exc:
                if not self.tiered:
                    raise
                self.meta_sync_pending = True
                self.log(f"deferred meta.json after load_staged: {exc}")

            snap_info = None
            if self.shipper is not None:
                if self.stopping.is_set() or self.is_draining():
                    raise RpcError("busy", "the service is draining")
                try:
                    snap_info = self.shipper.take_snapshot(
                        lambda: self.shipper.try_truncate_wal(self.database.conn, 0.0, force=True, pin_for_snapshot=True),
                        base_seq=self.last_change_seq,
                        clear_cancel=True,
                    )
                except OSError as exc:
                    if exc.errno in lease.FULL_ERRNOS and self.lease_mgr is not None:
                        if self.lease_mgr.transition_if(
                            lease.WRITABLE_LEASE_STATES, "degraded_quota", expected_epoch=self.lease_mgr.epoch
                        ):
                            self.replica_state = "degraded_quota"
                    self.log(f"baseline snapshot upload after load_staged failed: {exc}")
                    raise RpcError("busy", f"baseline snapshot upload after load_staged failed: {exc}") from None
                if snap_info is None:
                    raise RpcError("busy", "baseline snapshot upload after load_staged failed")
        finally:
            if (
                cancel_acquired
                and self.shipper is not None
                and self.shipper.cancel_snapshot.is_set()
                and not self.stopping.is_set()
                and not self.is_draining()
            ):
                self.shipper.cancel_snapshot.clear()

        result = {
            "loaded": True,
            "generation": self.database.generation,
            "epoch": self.database.epoch,
            "snapshot": snap_info,
        }
        if self.tiered and self.lease_mgr is not None:
            result["lease_epoch"] = self.lease_mgr.epoch
        return result

    # -- the database thread --
    def database_loop(self) -> None:
        """Process queued database jobs in arrival order, interspersing housekeeping ticks every TICK seconds."""
        ticked = time.monotonic()
        try:
            while True:
                if self.tiered and self.lease_mgr is not None and self.lease_mgr.fenced_event.is_set():
                    self._handle_fenced_on_db_thread()
                    if self.database is not None:
                        self.database.conn.close()
                    return
                job, wait = None, ticked + TICK - time.monotonic()
                if wait > 0:
                    with contextlib.suppress(queue.Empty):
                        job = self.jobs.get(timeout=wait)
                if job is None:
                    ticked = time.monotonic()
                if job is STOP:
                    self._close_database_on_stop()
                    return
                if not self.work(job):
                    if self.database is not None:
                        self.database.conn.close()  # No checkpoint on a connection no longer trusted.
                    return
        finally:
            self.closed.set()
            self._notify_watchers()
            self.finish_queued()

    def _close_database_on_stop(self) -> None:
        self._sidecar_stop.set()
        if self.shipper is not None:
            self.shipper.cancel_snapshot.set()
        join_deadline = time.monotonic() + 1.0
        for thread in list(self._sidecar_threads):
            remaining = max(0.0, join_deadline - time.monotonic())
            if thread.is_alive() and remaining > 0.0:
                thread.join(remaining)
        if self.tiered and self.database is not None:
            if self.lease_mgr is not None and self.lease_mgr.fenced_event.is_set():
                self._handle_fenced_on_db_thread()
                self.database.close()
                return
            flushed = False
            if (
                self.shipper is not None
                and self.lease_mgr is not None
                and self.lease_mgr.check_write_gate() == "allow"
            ):
                flushed = self.shipper.flush_sync(FLUSH_BUDGET, close_shipping=True)
            lease_ep = self.lease_mgr.epoch if self.lease_mgr is not None else self.database.epoch
            gen = self.database.generation
            self.database.close()
            if flushed:
                recover.mark_local_clean(self.local_dir, lease_ep, gen)
            return
        if self.database is not None:
            self.database.close()

    def _handle_fenced_on_db_thread(self) -> None:
        if self.code == db.FENCED:
            return
        epoch = self.lease_mgr.epoch if self.lease_mgr is not None else self.current_epoch
        if self.database is not None:
            try:
                recover.dump_orphan_db(self.database.conn, self.local_dir, epoch, self.log)
            except (OSError, sqlite3.Error) as exc:
                self.log(f"orphan database export failed: {exc}")
        self.fail(db.Fatal("fenced", f"fenced by newer epoch claim past ep-{epoch:08d}"))

    def work(self, job: Job | None) -> bool:
        """One job, or TICK housekeeping when ``job`` is None; False when the database can no longer be used."""
        try:
            if job is None:
                self.tick()
            else:
                job.result = job.run()
            return True
        except RpcError as exc:
            if job is not None:
                job.error = (exc.code, exc.message, exc.detail) if exc.detail is not None else (exc.code, exc.message)
            return True
        except Exception as exc:  # noqa: BLE001 - every failure is answered, and one that condemns the database ends the service
            found = exc if isinstance(exc, db.Fatal) else db.fatal(exc)
            if job is not None:
                job.error = ("corrupt" if found and found.kind == "corrupt" else "internal", f"{type(exc).__name__}: {exc}")
            if found is not None:
                self.fail(found)
                return False
            self.log(f"{'housekeeping' if job is None else 'request'} failed: {type(exc).__name__}: {exc}")
            return True
        finally:
            if job is not None:
                job.done.set()

    def finish_queued(self) -> None:
        """Answer what is still queued as busy: the database thread has ended."""
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            if job is not STOP:
                job.error = ("busy", "the service is stopping")
                job.done.set()

    def tick(self) -> None:
        """Housekeeping tick: synchronous on local disk; offloaded to sidecars on network disk."""
        if self.tiered:
            self._tiered_tick()
            return
        if not self.state_dir.is_dir():
            self.drain(f"the state directory {self.state_dir} is gone")
            return
        if (self.folder / place.STOPPED).exists():
            self.drain("covey state stop marked it stopped")
            return
        self.mode = self.read_mode()
        assert self.database is not None
        done = self.database.checkpoint(time.monotonic() - self.last_request)
        if done and self.database.checkpoint_seconds > SLOW:
            self.log(f"slow checkpoint ({done}): {self.database.checkpoint_seconds:.1f}s")
        self.log.tidy()

    def _tiered_tick(self) -> None:
        """Local-disk-only housekeeping on the database thread when running on a network-backed state directory."""
        if self.lease_mgr is not None and self.lease_mgr.fenced_event.is_set():
            self._handle_fenced_on_db_thread()
            return
        if self.database is not None and self.shipper is not None:
            idle_s = time.monotonic() - self.last_request
            self.shipper.try_truncate_wal(self.database.conn, idle_s, force=False, pin_for_snapshot=False)
            unshipped = self.shipper.unshipped_bytes()
            if unshipped >= wal_ship.WAL_BACKLOG_WARN_BYTES:
                if not self.wal_backlog_warn:
                    self.log(f"high wal backlog warning: {unshipped // (1024 * 1024)} MiB unshipped")
                self.wal_backlog_warn = True
            else:
                self.wal_backlog_warn = False
        local_fs = fs.inspect(self.local_dir)
        if 0 <= local_fs.avail_bytes < wal_ship.LOCAL_LOW_SPACE_BYTES:
            raise db.Fatal(
                "full",
                f"local database disk low space: {local_fs.avail_bytes // (1024 * 1024)} MiB available at {self.local_dir}",
            )
        self.log.tidy()

    # -- tiered bootstrap and background NFS sidecar threads --
    def _tiered_worker_main(self) -> None:
        try:
            if not self._tiered_bootstrap():
                self.stopping.set()
                self._notify_watchers()
                self.wake()
                self.closed.set()
                self.finish_queued()
                return
            self.database_loop()
        except Exception as exc:  # noqa: BLE001 - startup failure must be recorded for launcher
            found = exc if isinstance(exc, db.Fatal) else db.fatal(exc)
            if found is not None:
                self.fail(found)
            else:
                self.code, self.why = FAILED, f"{type(exc).__name__}: {exc}"
                self.stopping.set()
                self._notify_watchers()
                self.wake()
                self.log(f"tiered bootstrap failed: {type(exc).__name__}: {exc}")
            self.closed.set()
            self._notify_watchers()
            self.finish_queued()
        finally:
            self._sidecar_stop.set()
            if self.lease_mgr is not None:
                self.lease_mgr.close()

    def _tiered_bootstrap(self) -> bool:
        place.ensure_private_dir(self.local_dir, allow_unsticky_parent=(self.local_dir.parts[:2] == ("/", "tmp")))
        self.lease_mgr = lease.LeaseManager(place.epochs_dir(self.state_dir), lease.current_identity(), self.log)
        self.lease_mgr.set_fenced_wake(lambda: self.jobs.put(Job(self._handle_fenced_on_db_thread)))
        claimed, target_epoch = self.lease_mgr.observe_and_claim(self.stopping)
        if self.stopping.is_set() or self.signaled is not None:
            return False

        outcome = recover.recover_network_db(
            self.state_dir,
            self.local_dir,
            self.lock_root,
            self.key,
            claimed,
            target_epoch,
            self.log,
        )
        self.database = outcome.database
        self.last_change_seq = self.database.latest_change_seq()
        self._auth_epoch = outcome.auth_epoch
        shipper_epoch = target_epoch if claimed else outcome.auth_epoch
        self.shipper = wal_ship.WalShipper(
            self.local_dir,
            place.epochs_dir(self.state_dir),
            epoch=shipper_epoch,
            generation=self.database.generation,
            log=self.log,
            wal_cycle=outcome.wal_cycle,
            base_snapshot=outcome.base_snapshot,
            inherited_wal_segments=list(outcome.inherited_wal_segments),
            own_snapshot_published=outcome.own_snapshot_published,
            pending_generation_publish=outcome.pending_generation_publish,
        )
        self.shipper.check_ship_state_continuity()

        if claimed:
            if outcome.source == "replica":
                try:
                    self.shipper.write_manifest(clean_shutdown=False)
                    if self.lease_mgr.promote_writable(target_epoch, "healthy"):
                        self.replica_state = "healthy"
                except OSError as exc:
                    self.shipper.manifest_pending = True
                    state_kind = "degraded_quota" if exc.errno in lease.FULL_ERRNOS else "degraded_io"
                    if self.lease_mgr.promote_writable(target_epoch, state_kind):
                        self.replica_state = state_kind
                    self.log(f"inherited manifest write deferred ({state_kind}): {exc}")
            else:
                try:
                    snap = self.shipper.take_snapshot(
                        lambda: self.shipper.try_truncate_wal(self.database.conn, 0.0, force=True, pin_for_snapshot=True),
                        base_seq=self.last_change_seq,
                    )
                    if snap is not None:
                        if self.lease_mgr.promote_writable(target_epoch, "healthy"):
                            self.replica_state = "healthy"
                    else:
                        self.shipper.needs_resync_snapshot = True
                        if self.lease_mgr.promote_writable(target_epoch, "degraded_quota"):
                            self.replica_state = "degraded_quota"
                except OSError as exc:
                    state_kind = "degraded_quota" if exc.errno in lease.FULL_ERRNOS else "degraded_io"
                    self.shipper.needs_resync_snapshot = True
                    if self.lease_mgr.promote_writable(target_epoch, state_kind):
                        self.replica_state = state_kind
                    self.log(f"initial baseline snapshot deferred ({state_kind}): {exc}")
            if self.shipper.own_snapshot_published or outcome.source == "replica":
                self.meta_sync_pending = not recover.finalize_legacy_state(self.folder, self.database.generation, self.log)
            else:
                self.meta_sync_pending = True
        else:
            self.lease_mgr.set_state("unclaimed_ro")
            self.replica_state = "unclaimed_ro"
            self.meta_sync_pending = True

        self.mode = self.read_mode(allow_fallback=True)
        self._write_service_file()
        self.warm = True
        self.recovering = False
        self._start_sidecars()
        self.log(
            f"serving tiered pid={os.getpid()} version={version.SERVICE_VERSION} epoch={self.database.epoch} "
            f"lease_epoch={self.lease_mgr.epoch} generation={self.database.generation} mode={self.mode_name} "
            f"lease={self.lease_state} socket={self.socket}"
        )
        return True

    def _start_sidecars(self) -> None:
        self._sidecar_stop.clear()
        for name, target in (("state-nfs-watch", self._nfs_watch_loop), ("state-wal-ship", self._wal_ship_loop)):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._sidecar_threads.append(thread)

    def _nfs_watch_loop(self) -> None:
        while not self._sidecar_stop.wait(TICK):
            if self.stopping.is_set():
                return
            try:
                os.stat(self.state_dir)
            except FileNotFoundError:
                self.drain(f"the state directory {self.state_dir} is gone")
                return
            except OSError as exc:
                self.log(f"nfs state_dir probe failed (staying alive): {exc}")
            else:
                with contextlib.suppress(OSError):
                    if (self.folder / place.STOPPED).exists():
                        self.drain("covey state stop marked it stopped")
                        return
                self.mode = self.read_mode(allow_fallback=True)
                if (
                    self.meta_sync_pending
                    and self.database is not None
                    and self.shipper is not None
                    and self.lease_state in lease.WRITABLE_LEASE_STATES
                    and (self.shipper.own_snapshot_published or self.shipper.base_snapshot is not None)
                ):
                    self.meta_sync_pending = not recover.finalize_legacy_state(self.folder, self.database.generation, self.log)

            if self.lease_mgr is not None:
                cur_state = self.lease_mgr.lease_state
                if cur_state == "degraded_ro":
                    outcome = self.lease_mgr.try_reclaim_from_ro()
                    if outcome == "fenced":
                        self.jobs.put(Job(self._handle_fenced_on_db_thread))
                        return
                    if outcome == "reclaimed" and self.shipper is not None and self.database is not None:
                        new_epoch = self.lease_mgr.epoch
                        manifest_ok = self.shipper.retarget_epoch(new_epoch, self.database.generation)
                        recover.mark_local_dirty(self.local_dir, new_epoch, self.database.generation)
                        if manifest_ok and self.lease_mgr.promote_writable(new_epoch, "catching_up"):
                            self.replica_state = "catching_up"
                elif cur_state == "recovering" and self.warm and self.shipper is not None:
                    if self.shipper.manifest_pending:
                        try:
                            self.shipper.write_manifest(clean_shutdown=False)
                        except OSError as exc:
                            self.log(f"deferred manifest write while recovering ep-{self.lease_mgr.epoch:08d}: {exc}")
                        else:
                            if self.lease_mgr.promote_writable(self.lease_mgr.epoch, "catching_up"):
                                self.replica_state = "catching_up"
                    elif self.shipper.base_snapshot is None and self.shipper.needs_resync_snapshot:
                        self._run_async_snapshot(self.lease_mgr.epoch)
                        if self.shipper.own_snapshot_published and self.lease_mgr.promote_writable(
                            self.lease_mgr.epoch, "catching_up"
                        ):
                            self.replica_state = "catching_up"
                elif cur_state == "unclaimed_ro":
                    outcome = self.lease_mgr.try_reclaim_from_ro()
                    if outcome == "claimed":
                        self._promote_from_unclaimed_ro()

    def _promote_from_unclaimed_ro(self) -> None:
        """After claiming an epoch from ``unclaimed_ro``, catch up any newer manifest < new_epoch before opening writes."""
        if self.lease_mgr is None or self.shipper is None or self.database is None:
            return
        new_epoch = self.lease_mgr.epoch

        def apply_promotion() -> dict:
            assert self.database is not None and self.shipper is not None and self.lease_mgr is not None
            epochs = place.epochs_dir(self.state_dir)
            prior_claims = [(ep, p) for ep, p in lease.list_claims(epochs) if ep < new_epoch]
            manifests = recover.load_manifests(epochs, prior_claims)
            auth_ep, _ = recover.pick_authority(prior_claims, manifests)
            if auth_ep is not None and auth_ep > self._auth_epoch:
                self.database.close()
                outcome = recover.recover_network_db(
                    self.state_dir, self.local_dir, self.lock_root, self.key, True, new_epoch, self.log
                )
                self.database = outcome.database
                with self.change_cond:
                    self.last_change_seq = self.database.latest_change_seq()
                    self.change_cond.notify_all()
                self._auth_epoch = outcome.auth_epoch
                self.shipper.base_snapshot = outcome.base_snapshot
                self.shipper.inherited_wal_segments = list(outcome.inherited_wal_segments)
                self.shipper.wal_cycle = outcome.wal_cycle

            if self.shipper.base_snapshot is None:
                self.shipper.retarget_epoch(new_epoch, self.database.generation)
                recover.mark_local_dirty(self.local_dir, new_epoch, self.database.generation)
                try:
                    snap = self.shipper.take_snapshot(
                        lambda: self.shipper.try_truncate_wal(self.database.conn, 0.0, force=True, pin_for_snapshot=True),
                        base_seq=self.last_change_seq,
                    )
                except OSError as exc:
                    state_kind = "degraded_quota" if exc.errno in lease.FULL_ERRNOS else "degraded_io"
                    self.shipper.needs_resync_snapshot = True
                    if self.lease_mgr.promote_writable(new_epoch, state_kind):
                        self.replica_state = state_kind
                    self.log(f"baseline snapshot on unclaimed_ro promotion deferred ({state_kind}): {exc}")
                else:
                    if snap is not None:
                        if self.lease_mgr.promote_writable(new_epoch, "healthy"):
                            self.replica_state = "healthy"
                    else:
                        self.shipper.needs_resync_snapshot = True
                        if self.lease_mgr.promote_writable(new_epoch, "degraded_quota"):
                            self.replica_state = "degraded_quota"
            else:
                manifest_ok = self.shipper.retarget_epoch(new_epoch, self.database.generation)
                recover.mark_local_dirty(self.local_dir, new_epoch, self.database.generation)
                if manifest_ok and self.lease_mgr.promote_writable(new_epoch, "healthy"):
                    self.replica_state = "healthy"
            return {"epoch": new_epoch}

        self.on_database("promote_unclaimed", apply_promotion)

    def _wal_ship_loop(self) -> None:
        backoff = wal_ship.SHIP_INTERVAL
        while not self._sidecar_stop.wait(backoff):
            if self.stopping.is_set() or self.shipper is None or self.lease_mgr is None:
                return
            state = self.lease_mgr.lease_state
            epoch = self.lease_mgr.epoch
            if state == "fenced":
                self.jobs.put(Job(self._handle_fenced_on_db_thread))
                return
            if state not in lease.WRITABLE_LEASE_STATES:
                backoff = wal_ship.SHIP_INTERVAL
                continue

            outcome = self.shipper.ship_once()
            if outcome == "shipped":
                backoff = wal_ship.SHIP_INTERVAL
                if state in ("degraded_quota", "degraded_io", "catching_up") and self.shipper.unshipped_bytes() == 0:
                    if self.lease_mgr.transition_if(
                        ("degraded_quota", "degraded_io", "catching_up"), "healthy", expected_epoch=epoch
                    ):
                        self.replica_state = "healthy"
                continue
            if outcome == "quota":
                if self.lease_mgr.transition_if(lease.WRITABLE_LEASE_STATES, "degraded_quota", expected_epoch=epoch):
                    self.replica_state = "degraded_quota"
                backoff = min(max(backoff * 2.0, wal_ship.SHIP_INTERVAL), wal_ship.QUOTA_RETRY_CAP)
                continue
            if outcome == "io":
                if self.lease_mgr.transition_if(lease.WRITABLE_LEASE_STATES, "degraded_io", expected_epoch=epoch):
                    self.replica_state = "degraded_io"
                backoff = min(max(backoff * 2.0, wal_ship.SHIP_INTERVAL), wal_ship.QUOTA_RETRY_CAP)
                continue

            # Idle: if catching_up / degraded_quota finished catching up (and no resync snapshot pending), transition to healthy.
            backoff = wal_ship.SHIP_INTERVAL
            if state in ("degraded_quota", "degraded_io", "catching_up") and not self.shipper.needs_resync_snapshot:
                if self.lease_mgr.transition_if(
                    ("degraded_quota", "degraded_io", "catching_up"), "healthy", expected_epoch=epoch
                ):
                    self.replica_state = "healthy"

            # Publish async baseline snapshot when needed (inherited recovery, pending generation or resync).
            if (
                not self.shipper.own_snapshot_published
                or self.shipper.pending_generation_publish
                or self.shipper.needs_resync_snapshot
            ) and not self.shipper.snapshot_in_flight:
                self._run_async_snapshot(epoch)

    def _run_async_snapshot(self, expected_epoch: int | None = None) -> None:
        if self.shipper is None or self.database is None:
            return

        def pin_via_db_thread() -> tuple[bool, int]:
            res, err = self.on_database(
                "snapshot_pin",
                lambda: {
                    "res": self.shipper.try_truncate_wal(self.database.conn, 0.0, force=True, pin_for_snapshot=True)
                },
            )
            if err is not None or not res:
                return False, self.shipper.wal_cycle
            return res["res"]

        try:
            snap = self.shipper.take_snapshot(pin_via_db_thread, base_seq=self.last_change_seq)
            if snap is not None and self.lease_mgr is not None:
                if self.lease_mgr.transition_if(
                    ("degraded_quota", "degraded_io", "catching_up"),
                    "healthy",
                    expected_epoch=expected_epoch,
                ):
                    self.replica_state = "healthy"
        except OSError as exc:
            if exc.errno in lease.FULL_ERRNOS and self.lease_mgr is not None:
                if self.lease_mgr.transition_if(
                    lease.WRITABLE_LEASE_STATES, "degraded_quota", expected_epoch=expected_epoch
                ):
                    self.replica_state = "degraded_quota"
            self.log(f"async snapshot failed: {exc}")

    def fail(self, found: db.Fatal) -> None:
        self.code, self.why = found.code, str(found)
        try:
            if found.kind == "corrupt" and not self.tiered:
                self.mark_corrupt(str(found))
        finally:
            self.stopping.set()
            self._notify_watchers()
            self.wake()
        self.log(f"leaving ({found.kind}, exit {found.code}): {found}")
        if found.kind == "full":
            self.log("the disk is full: the service stays down until there is room (docs/state-service.md)")

    def mark_corrupt(self, why: str) -> None:
        record = {
            "at": time.time(),
            "pid": os.getpid(),
            "error": place.clip(why, 500),
            "epoch": self.database.epoch if self.database else None,
        }
        try:
            place.save(self.folder / place.CORRUPT, record)
            return
        except OSError as first:
            primary_error = first
        try:
            place.save(place.corrupt_fallback(self.lock_root, self.key), record)
        except OSError as second:
            self.log(
                f"{place.CORRUPT} not written ({primary_error}); the damaged mark not written in the lock "
                f"directory either: {second}"
            )
            return
        self.log(f"{place.CORRUPT} not written ({primary_error}): marked in the lock directory instead")

    # -- connections --
    def serve_client(self, conn: socket.socket) -> None:
        introduced = False
        try:
            while not self.stopping.is_set() and self.signaled is None:
                try:
                    request = wire.receive(conn)
                except wire.TooLarge as exc:
                    wire.send(conn, self.reply(None, error=("too_large", str(exc))))
                    return
                except ValueError as exc:
                    wire.send(conn, self.reply(None, error=("bad_request", f"not a frame: {exc}")))
                    return
                if request is None:
                    return
                self.last_request = time.monotonic()
                answer, introduced = self.answer(request, introduced)
                try:
                    wire.send(conn, answer)
                except wire.TooLarge as exc:
                    wire.send(conn, self.reply(answer["id"], error=("too_large", str(exc))))
        except OSError:
            return  # The client went: its connection ends here.
        finally:
            with self.clients_lock:
                self.clients.discard(conn)
            conn.close()

    def accept(self, listener: socket.socket, wake_r: socket.socket | None = None) -> None:
        listener.setblocking(False)
        watched = [listener, wake_r] if wake_r is not None else [listener]
        refused = False
        while not self.stopping.is_set() and self.signaled is None:
            try:
                ready, _, _ = select.select(watched, [], [], 0.5)
            except InterruptedError:
                continue
            except OSError as exc:
                self.log(f"accept failed: {exc}")
                time.sleep(0.5)
                continue
            if self.stopping.is_set() or self.signaled is not None:
                break
            if listener not in ready:
                continue
            try:
                conn, _ = listener.accept()
            except BlockingIOError:
                continue
            except OSError as exc:
                self.log(f"accept failed: {exc}")
                time.sleep(0.5)
                continue
            conn.settimeout(None)
            with self.clients_lock:
                full = len(self.clients) >= CLIENTS_MAX
                if not full:
                    self.clients.add(conn)
            if full:
                conn.close()
                if not refused:
                    self.log(f"{CLIENTS_MAX} connections open: new ones are closed until some end")
                refused = True
                continue
            refused = False
            threading.Thread(target=self.serve_client, args=(conn,), daemon=True, name="state-client").start()

    def listen(self) -> socket.socket:
        """The listening socket, put at its path by a rename (see the module's docstring)."""
        path = place.socket_path(self.lock_root, self.key)
        temporary = path.with_name(f".state-{os.getpid()}.sock")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(temporary))
            os.chmod(temporary, 0o600)
            listener.listen(64)
            os.replace(temporary, path)
        except BaseException:
            listener.close()
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise
        self.socket = path
        return listener

    def drain(self, why: str) -> None:
        first = not self.draining.is_set()
        self.draining.set()
        self.stopping.set()
        if self.shipper is not None:
            self.shipper.cancel_snapshot.set()
        self._notify_watchers()
        self.wake()
        if first:
            self.log(f"draining: {why}")

    # -- the run --
    def leave(self, code: int, why: str) -> int:
        if code:
            record_exit(self.lock_root, self.key, code, why, self.log)
        return code

    def read_mode(self, allow_fallback: bool = False) -> dict | None:
        path = self.folder / place.MODE
        try:
            found = place.load(path)
        except OSError as exc:
            if allow_fallback:
                self.log(f"{path} cannot be read on network disk ({exc}): keeping in-memory mode")
                return self.mode if self.mode is not None else {"mode": "file", "flip_hold": False, "mode_epoch": 0}
            if db.fatal(exc) is not None:
                raise
            self.log(f"{path} cannot be read ({exc}): the mode is reported as unknown")
            return None
        except ValueError as exc:
            self.log(f"{path} cannot be read ({exc}): the mode is reported as unknown")
            return None
        if found is None:
            found = {"mode": "file", "flip_hold": False, "mode_epoch": 0}
            try:
                place.save(path, found)
            except OSError as exc:
                if not allow_fallback:
                    raise
                self.log(f"deferred creating default {place.MODE}: {exc}")
        return found

    def write_down(self) -> None:
        """``meta.json`` (when it says otherwise) and the mode: what a launcher and a client read without the service."""
        assert self.database is not None
        meta = {"schema_version": version.SCHEMA_VERSION, "generation": self.database.generation}
        path = self.folder / place.META
        try:
            same = place.load(path) == meta
        except ValueError:
            same = False
        if not same:
            place.save(path, meta)
        self.mode = self.read_mode()

    def _write_service_file(self) -> None:
        doc = {
            "pid": os.getpid(),
            "socket": str(self.socket),
            "lock_root": self.lock_root,
            "local_dir": str(self.local_dir),
            "log_dir": str(self.log_dir),
            "started_at": self.started,
            "service_version": version.SERVICE_VERSION,
            "epoch": self.current_epoch,
            "generation": self.current_generation,
            "tiered": self.tiered,
            "release": str(RELEASE),
        }
        if self.tiered and self.lease_mgr is not None:
            doc["lease_epoch"] = self.lease_mgr.epoch
        try:
            place.save(self.folder / place.SERVICE, doc)
        except OSError as exc:
            self.log(f"{place.SERVICE} not written: {exc}")

    def run(self) -> int:
        if (self.folder / place.STOPPED).exists():
            self.log("not started: covey state stop marked it stopped (covey state start takes the mark away)")
            return 0
        if (self.folder / place.CORRUPT).exists() or place.corrupt_fallback(self.lock_root, self.key).exists():
            self.log("not started: its database was found damaged; docs/state-service.md says what to do")
            return db.CORRUPT
        try:
            directory = place.private(place.lock_dir(self.lock_root))
        except (OSError, ValueError) as exc:
            self.log(f"not started: {exc}")
            return FAILED  # Not written down: the directory of the exit record is what failed.
        held = place.instance_lock(self.key, directory, INSTANCE_WAIT)
        if held is None:
            self.log("not started: another state service of this state directory runs")
            return 0
        try:
            return self.run_held()
        finally:
            held.close()

    def run_held(self) -> int:
        if self.tiered:
            return self._run_held_tiered()
        try:
            self.database = db.open_database(self.folder)
            self.last_change_seq = self.database.latest_change_seq()
        except Exception as exc:  # noqa: BLE001 - each way of failing to open is written down for the launcher
            found = exc if isinstance(exc, db.Fatal) else db.fatal(exc)
            if found is not None and found.kind == "corrupt":
                self.mark_corrupt(str(found))
            code = self.leave(found.code if found else FAILED, f"{type(exc).__name__}: {exc}")
            self.log(f"not started: {type(exc).__name__}: {exc}")
            return code
        try:
            self.write_down()
            listener = self.listen()
        except Exception as exc:  # noqa: BLE001 - written down for the launcher, as an open that failed
            self.database.close()
            found = db.fatal(exc)
            code = self.leave(found.code if found else FAILED, f"{type(exc).__name__}: {exc}")
            self.log(f"not started: {type(exc).__name__}: {exc}")
            return code
        self.warm = True
        self.recovering = False
        self._write_service_file()
        return self._serve_loop(listener, self.database_loop, announce=True)

    def _run_held_tiered(self) -> int:
        """Listen on local socket BEFORE observation/recovery so ping/hello/status stay responsive."""
        with contextlib.suppress(OSError):
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            listener = self.listen()
        except Exception as exc:  # noqa: BLE001 - written down for the launcher
            found = db.fatal(exc)
            code = self.leave(found.code if found else FAILED, f"{type(exc).__name__}: {exc}")
            self.log(f"not started: {type(exc).__name__}: {exc}")
            return code
        self._write_service_file()
        return self._serve_loop(listener, self._tiered_worker_main, announce=False)

    def _serve_loop(self, listener: socket.socket, worker_target, announce: bool) -> int:
        wake_r, wake_w = socket.socketpair()
        wake_r.setblocking(False)
        wake_w.setblocking(False)
        self.wake_w, self.wake_fd = wake_w, wake_w.fileno()
        previous = (
            {sig: signal.signal(sig, self.handle_signal) for sig in SIGNALS}
            if threading.current_thread() is threading.main_thread()
            else {}
        )
        worker = threading.Thread(target=worker_target, name="state-database", daemon=True)
        worker.start()
        if announce and self.database is not None:
            self.log(
                f"serving pid={os.getpid()} version={version.SERVICE_VERSION} epoch={self.database.epoch} "
                f"generation={self.database.generation} mode={self.mode_name} socket={self.socket}"
            )
        try:
            self.accept(listener, wake_r)
        finally:
            if self.signaled is not None:
                self.drain(self.signaled)
            self._notify_watchers()
            listener.close()  # The path stays: the next service may have put its own there already.
            self.jobs.put(STOP)
            worker.join(DRAIN_WAIT)
            if worker.is_alive():
                self.log(f"the database thread did not end within {DRAIN_WAIT:.0f}s")
            self.let_clients_go()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            self.wake_fd, self.wake_w = None, None
            wake_r.close()
            wake_w.close()
        return self.leave(self.code, self.why)

    def let_clients_go(self) -> None:
        """Stop reading from every connection, and give their threads a second to send the answers they owe."""
        with self.clients_lock:
            clients = list(self.clients)
        for conn in clients:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RD)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            with self.clients_lock:
                if not self.clients:
                    return
            time.sleep(0.02)


DATABASE_OPS = {
    "status": Service.status,
    "mode.reload": Service.op_mode_reload,
    "mode.flip": Service.op_mode_flip,
    "channel.reserve_card_seq": Service.op_reserve_card_seq,
    "backup.create": Service.op_backup_create,
    "changes.since": Service.op_changes_since,
    "database.load_staged": Service.op_load_staged,
    "kv.put": Service.op_kv_put,
    "kv.get": Service.op_kv_get,
    "kv.list": lambda svc, args: svc._run_read_op(ops.kv_list, args),
    "kv.delete": lambda svc, args: svc._run_write_op(ops.kv_delete, args),
    "table.get": lambda svc, args: svc._run_read_op(ops.table_get, args),
    "table.list": lambda svc, args: svc._run_read_op(ops.table_list, args),
    "table.count": lambda svc, args: svc._run_read_op(ops.table_count, args),
    "table.upsert": lambda svc, args: svc._run_write_op(ops.table_upsert, args),
    "table.delete": lambda svc, args: svc._run_write_op(ops.table_delete, args),
    "tx.batch": lambda svc, args: svc._run_write_op(ops.tx_batch, args),
    "meta.get": lambda svc, args: svc._run_read_op(ops.meta_get, args),
    "meta.put": lambda svc, args: svc._run_write_op(ops.meta_put, args),
    "meta.next_seq": lambda svc, args: svc._run_write_op(ops.meta_next_seq, args),
    "meta.raise_seq": lambda svc, args: svc._run_write_op(ops.meta_raise_seq, args),
    "client_op.claim": lambda svc, args: svc._run_write_op(ops.client_op_claim, args),
    "client_op.finish": lambda svc, args: svc._run_write_op(ops.client_op_finish, args),
    "client_op.put": lambda svc, args: svc._run_write_op(ops.client_op_put, args),
    "client_op.delete": lambda svc, args: svc._run_write_op(ops.client_op_delete, args),
    "topic.mark_seen": lambda svc, args: svc._run_write_op(ops.topic_mark_seen, args),
    "channel.upsert": lambda svc, args: svc._run_write_op(ops.channel_upsert, args),
    "channel.delete": lambda svc, args: svc._run_write_op(ops.channel_delete, args),
}


def _redirect_log_off_network(log_path: Path) -> None:
    """When running on a network state directory without explicit ``--log-dir``, move stdout/stderr onto local disk."""
    try:
        place.ensure_private_dir(log_path.parent, allow_unsticky_parent=(log_path.parent.parts[:2] == ("/", "tmp")))
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    except (OSError, ValueError):
        return
    try:
        with contextlib.suppress(OSError):
            sys.stdout.flush()
        with contextlib.suppress(OSError):
            sys.stderr.flush()
        os.dup2(fd, 1)
        os.dup2(fd, 2)
    finally:
        os.close(fd)


def serve(
    state_dir: Path,
    lock_root: str | None,
    local_dir: Path | None = None,
    log_dir: Path | None = None,
) -> int:
    """Run the state service of ``state_dir`` until it stops; its exit code."""
    state_folder = place.folder(state_dir)
    with contextlib.suppress(OSError):
        state_folder.mkdir(mode=0o700, exist_ok=True)
    tiered = fs.inspect(state_dir).tier == "network"
    default_local, default_log = place.default_local_dirs(state_dir)
    resolved_local = Path(local_dir) if local_dir is not None else default_local
    resolved_log_dir = Path(log_dir) if log_dir is not None else default_log
    log_path = resolved_log_dir / place.LOG
    if tiered and log_dir is None and resolved_log_dir != state_folder:
        _redirect_log_off_network(log_path)
    log = Log(log_path)
    code = Service(
        Path(state_dir),
        lock_root,
        log,
        local_dir=resolved_local,
        log_dir=resolved_log_dir,
        tiered=tiered,
    ).run()
    log(f"stopped pid={os.getpid()} code={code}")
    return code
