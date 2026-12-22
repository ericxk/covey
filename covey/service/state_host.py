"""Starting the state service (covey/state, docs/state-service.md) and finding it: for the Manager (``Manager.ensure_state``),
the Bridge (``watch``), ``covey doctor`` (``report``) and the switch of the lock directory (``drain``).

Its code is the release the service's manifest runs (the folder above its ``bin/covey_bridge.py``), whoever starts it:
the Manager is often of an older release than the Bridge, and starts the Bridge's code all the same. A manifest whose
command runs no release's ``bin/covey_bridge.py`` (a test's, one made by hand), or a release without the state service,
gets none. Its socket is in the manifest's COVEY_LOCK_ROOT, else the private directory (covey/state/place.py).

A ``Keeper`` is one launcher's look after one state directory's service: a pass takes at most PING seconds on the
caller's thread (the Manager's loop must not stall on a disk), and what it decides runs on a thread of its own:

- answering, with a lower ``service_version`` than the release's (read from its covey/state/version.py as text, never
  imported) and not busy: replaced, when the launcher's own code is at least as new (an old Bridge that reads a new
  manifest during a deploy leaves it to the new one). The old one is asked to drain; once it no longer answers (it has
  let its single instance go) the new one starts, and puts its socket over the old path. Never replaced by a lower one;
- not answering: started, unless it is marked stopped or damaged, ``state/meta.json`` says tables newer than the
  release's code, or its exits say to wait (``hold``: three lost locks within LOST_WINDOW seconds back off, a full disk
  waits FULL_WAIT, other failures BACKOFF), or one this launcher started ended early (BACKOFF too). While the one it
  started last still runs (waiting for the single instance or the database's lock), none other is started.

Every process started here is waited for on a thread of its own: none is left a zombie. The lock directory is made and
checked here (core/file_lock.py ``open_root``) before a start, by the launcher: a client never touches it."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import threading
import time

from covey.core import env as cenv
from covey.core import local_paths
from covey.core.file_lock import LOCK_ROOT_ENV, open_root
from covey.core.process import open_log_fd
from covey.core.state import read_json
from covey.state import client, db, place, version

CHECK = 5.0  # Seconds between two looks of the Manager or a Bridge.
PING = 1.0
BACKOFF = (1, 2, 5, 10, 30)
FENCED_BACKOFF = (60, 120, 240, 300)  # Independent long backoff for exit 78 (FENCED), never reset by STEADY.
FENCED_RECENT = 1800  # Dedicated lookback window covering the full 60+120+240+300+ fenced backoff chain.
STEADY = 300  # A service that ran this long and ended starts its backoff over.
RECENT = 600  # Exits older than this say nothing about now.
LOST_WINDOW = 30.0
LOST_LIMIT = 3
FULL_WAIT = 60.0
HANDOVER_WAIT = 35.0
SLOW_START = 60.0  # A service this launcher started that runs this long without answering is said in the log.
ENTRY = Path("bin") / "covey_state.py"
RELEASE = Path(__file__).resolve().parents[2]
CHILD_ENV = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ")  # All a process of the standard library needs.
NUMBER = re.compile(r"^(SERVICE_VERSION|SCHEMA_VERSION|CLIENT_PROTO) = (\d+)\s*$", re.M)
NUMBERS = {}  # {release: its numbers}: a release's files never change.
PAGE_SERVICE_VERSION = 7


@dataclass(frozen=True)
class Target:
    """What one state directory's service runs as: the release and interpreter of its code, its lock directory (None:
    the private one) and its process's environment."""
    state_dir: Path
    release: Path
    python: str
    lock_root: str | None
    env: tuple[tuple[str, str], ...]
    page: bool = False

    @property
    def socket(self) -> Path:
        return place.socket_path(self.lock_root, place.service_key(self.state_dir))


def release_numbers(release: Path) -> dict[str, int]:
    """SERVICE_VERSION, SCHEMA_VERSION and CLIENT_PROTO of ``release``'s covey/state/version.py, read as text once;
    {} for a release without the state service."""
    release = Path(release)
    if release not in NUMBERS:
        try:
            text = (release / "covey" / "state" / "version.py").read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        NUMBERS[release] = {name: int(value) for name, value in NUMBER.findall(text)}
    return NUMBERS[release]


def target_of(manifest: dict, environ) -> Target | None:
    """The Target of the service of ``manifest`` in ``environ``, the environment its Bridge runs with (the lock directory
    is its); None when it is not meant to run, or its command runs no release's bin/covey_bridge.py that has the state
    service."""
    command = manifest.get("command")
    if manifest.get("desired_state") != "running" or not isinstance(command, list) or not command:
        return None
    bridge = next((Path(str(arg)) for arg in command if Path(str(arg)).parts[-2:] == ("bin", "covey_bridge.py")), None)
    if bridge is None or not release_numbers(bridge.parent.parent).get("SERVICE_VERSION"):
        return None
    return Target(Path(manifest["state_dir"]), bridge.parent.parent, str(command[0]),
                  cenv.get(LOCK_ROOT_ENV, None, environ) or None,
                  tuple(sorted((name, value) for name, value in environ.items() if name in CHILD_ENV)))


def page_target_of(manifest: dict, environ) -> Target | None:
    """The host-local page-database Target for ``manifest`` in ``environ`` (v7+ releases), or None."""
    main = target_of(manifest, environ)
    if main is None or release_numbers(main.release).get("SERVICE_VERSION", 0) < PAGE_SERVICE_VERSION:
        return None
    return Target(
        place.page_state_dir(main.state_dir),
        main.release,
        main.python,
        main.lock_root,
        main.env,
        page=True,
    )


def targets_of(manifest: dict, environ) -> tuple[Target, ...]:
    """Every state-service Target managed for ``manifest``: its main database and (on v7+) its host-local page DB."""
    main = target_of(manifest, environ)
    if main is None:
        return ()
    page = page_target_of(manifest, environ)
    return (main, page) if page is not None else (main,)


def launch(target: Target) -> subprocess.Popen:
    """``serve`` for ``target`` from its release, in a session of its own (a Manager or Bridge that goes leaves it
    running), with local-disk ``state.log`` and ``--local-dir``/``--log-dir`` passed for v2+ main targets; page-DB
    targets always live on local disk and have their 0700 state directory created before startup."""
    folder = place.folder(target.state_dir)
    if target.page:
        allow_tmp = target.state_dir.parts[:2] == ("/", "tmp")
        place.ensure_private_dir(target.state_dir, allow_unsticky_parent=allow_tmp)
        place.ensure_private_dir(folder, allow_unsticky_parent=allow_tmp)
        log_path = folder / place.LOG
        argv = [
            target.python,
            "-B",
            str(target.release / ENTRY),
            "serve",
            "--state-dir",
            str(target.state_dir),
            "--lock-root",
            target.lock_root or "",
        ]
    else:
        with contextlib.suppress(OSError):
            folder.mkdir(mode=0o700, exist_ok=True)
        try:
            log_path = local_paths.state_log(target.state_dir, probe_write=False)
        except OSError:
            log_path = folder / place.LOG
        try:
            local_dir = local_paths.state_db_dir(target.state_dir, probe_write=False)
        except OSError:
            local_dir = folder
        argv = [
            target.python,
            "-B",
            str(target.release / ENTRY),
            "serve",
            "--state-dir",
            str(target.state_dir),
            "--lock-root",
            target.lock_root or "",
        ]
        if release_numbers(target.release).get("SERVICE_VERSION", 0) >= 2:
            argv.extend(["--local-dir", str(local_dir), "--log-dir", str(log_path.parent)])
    with open_log_fd(log_path) as fd:
        return subprocess.Popen(
            argv,
            env=dict(target.env),
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            cwd="/",
        )


def hold(target: Target, now: float, include_exits: bool = True) -> tuple[str, float]:
    """Why ``target``'s service is not to be started now, and until when (time.time()); ("", 0) to start it. With
    ``include_exits=False``, only the hard stops (stopped, damaged, newer tables) are checked."""
    marks = place.marks(target.state_dir, target.lock_root)
    if marks["stopped"]:
        return "covey state stop marked it stopped (covey state start takes the mark away)", now + CHECK
    if marks["corrupt"]:
        return f"its database was found damaged ({marks['corrupt']}); docs/state-service.md says what to do", now + CHECK
    try:
        meta = place.load(place.folder(target.state_dir) / place.META) or {}
    except ValueError:
        meta = {}  # Rewritten by the next service that opens the database.
    knows = release_numbers(target.release).get("SCHEMA_VERSION", 0)
    schema = meta.get("schema_version")
    if isinstance(schema, int) and not isinstance(schema, bool) and schema > knows:
        return (f"its tables are version {schema}, newer than {target.release.name} knows ({knows})",
                now + CHECK)
    if not include_exits:
        return "", 0
    valid_exits = [
        item for item in reversed(marks["exits"])
        if isinstance(item, dict)
        and isinstance(item.get("at"), (int, float))
        and not isinstance(item.get("at"), bool)
    ]
    if not valid_exits:
        return "", 0
    newest = valid_exits[0]
    if newest.get("code") == db.FENCED and now - newest["at"] < FENCED_RECENT:
        fenced_streak = 0
        for item in valid_exits:
            if item.get("code") != db.FENCED or now - item["at"] >= FENCED_RECENT:
                break
            fenced_streak += 1
        wait = FENCED_BACKOFF[min(fenced_streak - 1, len(FENCED_BACKOFF) - 1)]
        until = newest["at"] + wait
        if until <= now:
            return "", 0
        return f"it was fenced {fenced_streak} times in a row: {newest.get('why')}", until
    recent = [item for item in valid_exits if now - item["at"] < RECENT]
    if not recent:
        return "", 0
    last = recent[0]
    if last.get("code") == db.FULL:
        until = last["at"] + FULL_WAIT
        if until <= now:
            return "", 0
        return f"the disk was full at its last exit: {last.get('why')}", until
    streak = []
    for item in recent:
        code = item.get("code")
        if last.get("code") == db.LOST:
            if code != db.LOST:
                break
        elif code in (db.LOST, db.FENCED, db.FULL):
            break
        streak.append(item)
    if last.get("code") == db.LOST:
        if len(streak) < LOST_LIMIT or streak[0]["at"] - streak[LOST_LIMIT - 1]["at"] > LOST_WINDOW:
            return "", 0  # A lost lock is taken again at once: the NFS server took back a lease.
        wait = BACKOFF[min(len(streak) - LOST_LIMIT, len(BACKOFF) - 1)]
        until = last["at"] + wait
        if until <= now:
            return "", 0
        return f"its lock was lost {len(streak)} times in a row: {last.get('why')}", until
    wait = BACKOFF[min(len(streak) - 1, len(BACKOFF) - 1)]
    until = last["at"] + wait
    if until <= now:
        return "", 0
    return f"it exited {last.get('code')} {len(streak)} times in a row: {last.get('why')}", until


class Keeper:
    """One launcher's look after one state directory's service (see the module)."""

    def __init__(self, log, own_version: int = version.SERVICE_VERSION, label: str = "state service"):
        self.log, self.own_version, self.label = log, own_version, label
        self.lock = threading.Lock()
        self.work = None  # The thread doing what the last pass decided.
        self.child, self.started = None, 0.0  # The process this launcher started last, and when (time.monotonic()).
        self.failures = 0
        self.fenced_streak = 0
        self.retry_at = 0.0  # time.monotonic() before which this launcher starts none.
        self.said = ""

    def say(self, text: str) -> None:
        """Log ``text`` once: a pass that finds the same again says nothing."""
        with self.lock:
            if text == self.said:
                return
            self.said = text
        self.log(f"{self.label}: {text}")

    def tend(self, target: Target) -> str:
        """One look at ``target``'s service; what it found or set going: running, busy (an earlier pass's work still
        runs), replacing, starting or waiting."""
        if self.work is not None and self.work.is_alive():
            return "busy"
        try:
            answer = client.ping(target.socket, PING)
        except (client.Unreachable, client.Refused):
            answer = None
        if answer is not None:
            wanted = release_numbers(target.release).get("SERVICE_VERSION", 0)
            raw_ver = answer.get("service_version")
            running = raw_ver if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) else 0
            if running < wanted <= self.own_version and not answer.get("busy") and answer.get("warm", True):
                self.run(self.replace, target, answer)
                return "replacing"
            return "running"
        with self.lock:
            child, started, retry_at = self.child, self.started, self.retry_at
        if child is not None:
            if time.monotonic() - started > SLOW_START:
                self.say(f"pid={child.pid} runs and has not answered for {SLOW_START:.0f}s: see its state.log")
            return "starting"  # Not answering yet (waiting for the lock of one that just went): no second one.
        if time.monotonic() < retry_at:
            return "waiting"
        self.run(self.start, target)
        return "starting"

    def run(self, work, *args) -> None:
        def guarded():
            try:
                work(*args)
            except Exception as exc:  # noqa: BLE001 - said, and the next pass looks again
                self.say(f"{work.__name__} failed: {type(exc).__name__}: {exc}")

        self.work = threading.Thread(target=guarded, daemon=True, name="state-keeper")
        self.work.start()

    def start(self, target: Target, include_exits: bool = True) -> None:
        why, until = hold(target, time.time(), include_exits)
        if why:
            self.say(f"not started: {why}")
            with self.lock:
                self.retry_at = time.monotonic() + max(0.0, until - time.time())
            return
        if target.lock_root:
            if target.lock_root != cenv.get(LOCK_ROOT_ENV, None):
                self.say(f"not started: its lock directory {target.lock_root} is not this process's "
                         f"({cenv.get(LOCK_ROOT_ENV, None)}): docs/runtime-locks.md")
                return
            os.close(open_root())  # Made and checked as every lock's directory is (owner-only, no writable ancestor).
        child = launch(target)
        now = time.monotonic()
        with self.lock:
            self.child, self.started = child, now
        self.say(f"started pid={child.pid} release={target.release.name}")
        threading.Thread(target=self.reap, args=(child, now), daemon=True, name="state-reaper").start()

    def reap(self, child: subprocess.Popen, started: float) -> None:
        """Wait for ``child`` (no zombie) and back off when it ended early: 0 is a drain or another service that took the
        single instance first, 75 a lost lock taken again at once (``hold`` limits 3 in 30s), 78 (FENCED) takes the
        independent FENCED_BACKOFF ladder and is never reset by STEADY."""
        code = child.wait()
        ran = time.monotonic() - started
        with self.lock:
            if child is not self.child:
                return
            self.child = None
            if code == db.FENCED:
                self.fenced_streak += 1
                wait = FENCED_BACKOFF[min(self.fenced_streak - 1, len(FENCED_BACKOFF) - 1)]
                self.retry_at = time.monotonic() + wait
            else:
                if ran >= STEADY:
                    self.failures = 0
                if code == 0:
                    self.fenced_streak = 0
                    return
                if code == db.LOST:
                    return
                self.fenced_streak = 0
                self.failures += 1
                wait = BACKOFF[min(self.failures, len(BACKOFF)) - 1]
                self.retry_at = time.monotonic() + wait
        self.say(f"pid={child.pid} exited {code} after {ran:.0f}s; started again in {wait}s at the earliest")

    def replace(self, target: Target, answer: dict) -> None:
        why, until = hold(target, time.time(), False)
        if why:
            self.say(f"not replaced: {why}")
            with self.lock:
                self.retry_at = time.monotonic() + max(0.0, until - time.time())
            return
        if target.lock_root and target.lock_root != cenv.get(LOCK_ROOT_ENV, None):
            self.say(f"not replaced: its lock directory {target.lock_root} is not this process's "
                     f"({cenv.get(LOCK_ROOT_ENV, None)}): docs/runtime-locks.md")
            return
        wanted = release_numbers(target.release).get("SERVICE_VERSION")
        self.say(f"pid={answer.get('pid')} runs version {answer.get('service_version')}: replaced by "
                 f"{target.release.name}'s {wanted}")
        try:
            client.request(target.socket, "drain", {"by": f"pid {os.getpid()}, to start version {wanted}"},
                           role="launcher", timeout=3)
        except (client.Unreachable, client.Refused) as exc:
            self.say(f"drain not asked ({exc}): waiting for it to go")
        if not gone(target.socket, HANDOVER_WAIT):
            self.say(f"pid={answer.get('pid')} still answers {HANDOVER_WAIT:.0f}s after the drain: left running")
            return
        self.start(target, False)


def gone(path: Path, wait: float) -> bool:
    """Whether the service at ``path`` stops answering within ``wait`` seconds."""
    deadline = time.monotonic() + wait
    while True:
        try:
            client.ping(path, PING)
        except (client.Unreachable, client.Refused):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def watch(state_dir: Path, stopping: threading.Event, log, environ=None) -> threading.Thread | None:
    """The Bridge's look after its state directory's service, every CHECK seconds until ``stopping``: it starts the
    service when no Manager does (a Manager of a release before the state service knows none) and replaces it by its own
    release's when that is newer. Only under a Manager (COVEY_MANAGED) and for a service registered with a release's
    bin/covey_bridge.py: its manifest is read once, here. A Bridge run by hand, or by a test, looks after none."""
    environ = os.environ if environ is None else environ
    if cenv.get("COVEY_MANAGED", "", environ) != "1":
        return None
    from covey.core.paths import service_root
    path = service_root() / "services" / f"{place.service_key(state_dir)}.json"
    try:
        manifest = read_json(path, None)
    except (OSError, ValueError) as exc:
        log(f"state service: not looked after, {path} cannot be read: {exc}")
        return None
    targets = targets_of(manifest, environ) if isinstance(manifest, dict) else ()
    if not targets:
        return None
    keepers = [
        (target, Keeper(log, label="page state service" if target.page else "state service"))
        for target in targets
    ]

    def loop():
        while not stopping.is_set():
            for target, keeper in keepers:
                try:
                    keeper.tend(target)
                except Exception as exc:  # noqa: BLE001 - the Bridge goes on; the next look tries again
                    keeper.say(f"look failed: {type(exc).__name__}: {exc}")
            stopping.wait(CHECK)

    thread = threading.Thread(target=loop, daemon=True, name="state-service")
    thread.start()
    return thread


def report(state_dir: Path, environment, release: Path | None = None) -> dict:
    """``covey doctor``'s row of the state service of ``state_dir`` run with ``environment`` (its manifest's): what it
    says of itself, and ``behind`` when ``release`` has a newer one; or why it is down. Never blocks a report."""
    lock_root = cenv.get(LOCK_ROOT_ENV, None, environment) or None
    path = place.socket_path(lock_root, place.service_key(state_dir))
    try:
        answer = client.ping(path, PING)
    except (client.Unreachable, client.Refused) as exc:
        marks = place.marks(state_dir, lock_root)
        exits = marks["exits"]
        return {"status": "down", "socket": str(path), "problem": str(exc), "stopped": marks["stopped"],
                "corrupt": marks["corrupt"], "exits": exits[-3:], "exits_total": len(exits)}
    row = {
        "status": "up",
        "socket": str(path),
        **{
            name: answer.get(name)
            for name in ("pid", "service_version", "epoch", "generation", "mode", "uptime", "busy")
        },
    }
    for extra in ("warm", "lease_state", "replica_state"):
        if extra in answer:
            row[extra] = answer[extra]
    wanted = release_numbers(release).get("SERVICE_VERSION") if release else None
    running = row["service_version"]
    if wanted and isinstance(running, int) and not isinstance(running, bool) and running < wanted:
        row["behind"] = wanted
    return row


def drain(state_dir: Path, lock_root: str | None, wait: float = HANDOVER_WAIT) -> bool:
    """Ask the state service of ``state_dir`` to drain, without marking it stopped, and wait up to ``wait`` seconds for
    it to go: the switch of the lock directory (scripts/lock_root_switch.py), whose launchers start it again in the new
    one. True once none answers."""
    path = place.socket_path(lock_root, place.service_key(state_dir))
    try:
        client.request(path, "drain", {"by": "the lock directory's switch"}, role="launcher", timeout=3)
    except (client.Unreachable, client.Refused):
        return gone(path, 0)
    return gone(path, wait)
