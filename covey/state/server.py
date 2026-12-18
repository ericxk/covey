"""The state service (docs/state-service.md): ``serve`` runs it for one state directory, in a session of its own (its
launcher, service/state_host.py, starts it so), until it is drained (``drain``, SIGTERM), marked stopped (``covey state
stop``), its state directory is gone, or its database can no longer be trusted.

Starting, in order: the stop mark and the damaged mark (it leaves at once: 0 and 76); the single-instance lock (place.py;
another service keeps it past INSTANCE_WAIT: 0); the database (db.py); ``state/meta.json`` with the tables' version;
``state/mode.json``, made as ``file`` when missing; the socket, bound under a temporary name in its directory, made 0600
and renamed over the path, so that a client finds the old service's or this one's, never none; ``state/service.json``.
A service that goes closes its socket and never removes the path: the one after it may already be there.

One database thread runs every request that reads or writes the database, in the order they came; ``hello`` and
``ping`` are answered by the connection's own thread from what the service knows. Every TICK seconds the database thread
checkpoints when one is due, looks for the stop mark and for the state directory, reads ``state/mode.json`` again (what
every answer's ``mode`` says), and the log is rotated past LOG_BYTES
(``Log``: the service keeps its own, whatever release its launcher runs).

A reason to leave that the launcher must know is written down before the exit, since the launcher is often not the
service's parent and never sees the exit code: every non-zero exit in ``<lock dir>/state-<key>.exit.json`` (the last
EXITS_KEPT), and a damaged database in ``state/corrupt.json`` too (``state-<key>.corrupt`` beside the exits when the
state directory's disk takes no write). Standard library and covey/state only."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import queue
import select
import signal
import socket
import sys
import threading
import time

from covey.state import db, place, version, wire

TICK = 10.0
LOG_BYTES = 4 * 1024 * 1024
LOG_KEEP = 3
INSTANCE_WAIT = 15.0  # Longer than DRAIN_WAIT + let_clients_go so a slow close still hands over cleanly.
CLIENTS_MAX = 256
DRAIN_WAIT = 10.0
EXITS_KEPT = 10
SLOW = 1.0  # A request that took longer is counted and logged: the disk, most likely.
FAILED = 1  # The exit code for what db.EXIT_CODES does not name: the database kept by another process, no socket.
SIGNALS = {signal.SIGTERM: "SIGTERM", signal.SIGINT: "SIGINT"}
RELEASE = Path(__file__).resolve().parents[2]
STOP = object()  # Last on the database thread's queue: what came before it is done, then the database is closed.


class Log:
    """The service's log, ``state/state.log``: its lines go to stderr, which the launcher points at that file. Past
    LOG_BYTES the file becomes ``state.log.1`` (the older ones a number up, LOG_KEEP kept) and a new one takes stdout and
    stderr; nothing is rotated when stderr is not that file (a service run in a terminal)."""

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
        self.error = None  # (code, message) of wire.CODES


def record_exit(lock_root: str | None, key: str, code: int, why: str, log: Log) -> None:
    """Write down a non-zero exit in ``state-<key>.exit.json``, for a launcher that cannot see the exit code."""
    path = place.exit_path(lock_root, key)
    try:
        try:
            kept = (place.load(path) or {}).get("exits") or []
        except ValueError:
            kept = []  # A file cut short by a crash: the exits start over.
        kept = [exit for exit in kept if isinstance(exit, dict)][-(EXITS_KEPT - 1):]
        place.save(path, {"exits": [*kept, {"code": code, "at": time.time(), "pid": os.getpid(),
                                             "why": place.clip(why, 300)}]})
    except OSError as exc:
        log(f"exit {code} not written down in {path}: {exc}")


class Service:
    """One state directory's service while it runs."""

    def __init__(self, state_dir: Path, lock_root: str | None, log: Log):
        self.state_dir, self.lock_root, self.log = Path(state_dir), lock_root, log
        self.key = place.service_key(self.state_dir)
        self.folder = place.folder(self.state_dir)
        self.jobs = queue.Queue()
        self.stopping = threading.Event()
        self.draining = threading.Event()
        self.closed = threading.Event()  # The database thread took STOP or ended: no job runs any more.
        self.code, self.why = 0, ""
        self.database = None
        self.mode = None  # mode.json's object, None when it cannot be read.
        self.started = time.time()
        self.last_request = time.monotonic()
        self.clients = set()
        self.clients_lock = threading.Lock()
        self.slow = 0
        self.socket = None
        self.signaled = None  # Signal name written by the async-signal-safe handler without taking any lock.
        self.wake_w = None
        self.wake_fd = None

    # -- what is known without the database thread --
    @property
    def mode_name(self) -> str | None:
        name = (self.mode or {}).get("mode")
        return name if name in ("file", "db") else None

    def is_draining(self) -> bool:
        return self.draining.is_set() or self.signaled is not None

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
            with contextlib.suppress(OSError):
                os.write(fd, b"1")

    def ping(self) -> dict:
        return {"pid": os.getpid(), "service_version": version.SERVICE_VERSION, "schema_version": version.SCHEMA_VERSION,
                "proto_min": version.PROTO_MIN, "proto_max": version.PROTO_MAX, "epoch": self.database.epoch,
                "generation": self.database.generation, "mode": self.mode_name, "busy": self.is_draining(),
                "warm": True, "uptime": round(time.time() - self.started, 1), "release": str(RELEASE)}

    def hello(self, args: dict) -> dict | None:
        """The handshake's answer: the highest protocol both speak, with what ``ping`` says; None when none is."""
        low, high = args.get("proto_min"), args.get("proto_max")
        if not isinstance(low, int) or isinstance(low, bool) or not isinstance(high, int) or isinstance(high, bool):
            return None
        proto = min(high, version.PROTO_MAX)
        return {"proto": proto, **self.ping()} if proto >= max(low, version.PROTO_MIN) else None

    def reply(self, request_id, result: dict | None = None, error: tuple[str, str] | None = None) -> dict:
        answer = {"id": request_id, "ok": error is None}
        if error is None:
            answer["result"] = result or {}
        else:
            answer["error"] = {"code": error[0], "message": error[1]}
        return {**answer, "epoch": self.database.epoch, "generation": self.database.generation, "mode": self.mode_name}

    def answer(self, request: dict, introduced: bool) -> tuple[dict, bool]:
        """The answer to ``request`` on a connection that said ``hello`` (``introduced``) or not, and whether it has said
        it after this one."""
        request_id, op, args = request.get("id"), request.get("op"), request.get("args", {})
        if not isinstance(op, str) or not isinstance(args, dict):
            return self.reply(request_id, error=("bad_request", "a request is {id, op, args}")), introduced
        if op == "ping":
            return self.reply(request_id, self.ping()), introduced
        if op == "hello":
            said = self.hello(args)
            if said is None:
                return self.reply(request_id, error=("proto_unsupported", f"this service speaks protocols "
                                                                         f"{version.PROTO_MIN}..{version.PROTO_MAX}")), introduced
            return self.reply(request_id, said), True
        if not introduced:
            return self.reply(request_id, error=("bad_request", "say hello first")), introduced
        if op == "drain":
            self.drain(f"asked by {args.get('by') or 'a client'}")
            return self.reply(request_id, {"draining": True}), introduced
        handler = DATABASE_OPS.get(op)
        if handler is None:
            return self.reply(request_id, error=("unknown_op", op)), introduced
        return self.reply(request_id, *self.on_database(op, lambda: handler(self, args))), introduced

    def on_database(self, op: str, run) -> tuple[dict | None, tuple[str, str] | None]:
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

    def status(self, args: dict) -> dict:
        rows, more = wire.page([{"k": key, "v": value} for key, value in sorted(self.database.meta.items())])
        with self.clients_lock:
            clients = len(self.clients)
        return {**self.ping(), **self.database.sizes(), "meta": rows, "meta_more": more, "lock_root": self.lock_root,
                "socket": str(self.socket), "log": str(self.log.path), "clients": clients, "slow_requests": self.slow,
                "checkpoint_seconds": self.database.checkpoint_seconds,
                "checkpoint_age": round(time.monotonic() - self.database.checkpointed_at, 1)}

    # -- the database thread --
    def database_loop(self) -> None:
        """The jobs in order, and the housekeeping once TICK seconds passed since the last, before the next job: requests
        that never stop coming do not put it off."""
        database = self.database
        ticked = time.monotonic()
        try:
            while True:
                job, wait = None, ticked + TICK - time.monotonic()
                if wait > 0:
                    with contextlib.suppress(queue.Empty):
                        job = self.jobs.get(timeout=wait)
                if job is None:
                    ticked = time.monotonic()
                if job is STOP:
                    database.close()
                    return
                if not self.work(job):
                    database.conn.close()  # No checkpoint on a connection no longer trusted.
                    return
        finally:
            self.closed.set()
            self.finish_queued()

    def work(self, job: Job | None) -> bool:
        """One job, or the TICK's housekeeping when ``job`` is None; False when the database can no longer be used."""
        try:
            if job is None:
                self.tick()
            else:
                job.result = job.run()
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
        if not self.state_dir.is_dir():
            self.drain(f"the state directory {self.state_dir} is gone")
            return
        if (self.folder / place.STOPPED).exists():
            self.drain("covey state stop marked it stopped")
            return
        self.mode = self.read_mode()
        done = self.database.checkpoint(time.monotonic() - self.last_request)
        if done and self.database.checkpoint_seconds > SLOW:
            self.log(f"slow checkpoint ({done}): {self.database.checkpoint_seconds:.1f}s")
        self.log.tidy()

    def fail(self, found: db.Fatal) -> None:
        self.code, self.why = found.code, str(found)
        try:
            if found.kind == "corrupt":
                self.mark_corrupt(str(found))
        finally:
            self.stopping.set()
            self.wake()
        self.log(f"leaving ({found.kind}, exit {found.code}): {found}")
        if found.kind == "full":
            self.log("the disk is full: the service stays down until there is room (docs/state-service.md)")

    def mark_corrupt(self, why: str) -> None:
        record = {"at": time.time(), "pid": os.getpid(), "error": place.clip(why, 500),
                  "epoch": self.database.epoch if self.database else None}
        try:
            place.save(self.folder / place.CORRUPT, record)
            return
        except OSError as first:
            primary_error = first
        try:
            place.save(place.corrupt_fallback(self.lock_root, self.key), record)
        except OSError as second:
            self.log(f"{place.CORRUPT} not written ({primary_error}); the damaged mark not written in the lock "
                     f"directory either: {second}")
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
        self.wake()
        if first:
            self.log(f"draining: {why}")

    # -- the run --
    def leave(self, code: int, why: str) -> int:
        if code:
            record_exit(self.lock_root, self.key, code, why, self.log)
        return code

    def read_mode(self) -> dict | None:
        path = self.folder / place.MODE
        try:
            found = place.load(path)
        except OSError as exc:
            if db.fatal(exc) is not None:
                raise
            self.log(f"{path} cannot be read ({exc}): the mode is reported as unknown")
            return None
        except ValueError as exc:
            self.log(f"{path} cannot be read ({exc}): the mode is reported as unknown")
            return None
        if found is None:
            found = {"mode": "file", "flip_hold": False, "mode_epoch": 0}
            place.save(path, found)
        return found

    def write_down(self) -> None:
        """``meta.json`` (when it says otherwise) and the mode: what a launcher and a client read without the service."""
        meta = {"schema_version": version.SCHEMA_VERSION, "generation": self.database.generation}
        path = self.folder / place.META
        try:
            same = place.load(path) == meta
        except ValueError:
            same = False
        if not same:
            place.save(path, meta)
        self.mode = self.read_mode()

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
        try:
            self.database = db.open_database(self.folder)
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
        try:
            place.save(self.folder / place.SERVICE, {
                "pid": os.getpid(), "socket": str(self.socket), "lock_root": self.lock_root, "started_at": self.started,
                "service_version": version.SERVICE_VERSION, "epoch": self.database.epoch,
                "generation": self.database.generation, "release": str(RELEASE)})
        except OSError as exc:
            self.log(f"{place.SERVICE} not written: {exc}")
        wake_r, wake_w = socket.socketpair()
        wake_r.setblocking(False)
        wake_w.setblocking(False)
        self.wake_w, self.wake_fd = wake_w, wake_w.fileno()
        previous = {sig: signal.signal(sig, self.handle_signal) for sig in SIGNALS}
        worker = threading.Thread(target=self.database_loop, name="state-database", daemon=True)
        worker.start()
        self.log(f"serving pid={os.getpid()} version={version.SERVICE_VERSION} epoch={self.database.epoch} "
                 f"generation={self.database.generation} mode={self.mode_name} socket={self.socket}")
        try:
            self.accept(listener, wake_r)
        finally:
            if self.signaled is not None:
                self.drain(self.signaled)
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


DATABASE_OPS = {"status": Service.status}


def serve(state_dir: Path, lock_root: str | None) -> int:
    """Run the state service of ``state_dir`` until it stops; its exit code."""
    state_folder = place.folder(state_dir)
    state_folder.mkdir(mode=0o700, exist_ok=True)
    log = Log(state_folder / place.LOG)
    code = Service(Path(state_dir), lock_root, log).run()
    log(f"stopped pid={os.getpid()} code={code}")
    return code
