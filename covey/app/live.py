"""The 本机实时通道 at the Bridge and in a task runner (core/live_channel.py, docs/runtime-locks.md 本机实时通道): the Bridge's
socket and what comes over it put in memory, its record stores following the disk; a runner's hello, signals and resync.

Off unless core/live_channel.py ``enabled``: then no socket, no thread, and every function here returns at once."""
from __future__ import annotations

import collections
import threading
import time
from pathlib import Path

from covey.core import live_channel
from covey.core.store import directory_store

RELEASE = Path(__file__).resolve().parents[2].name  # A runner's release, in its hello (the diagnostics).
LOG_EVERY = 60.0  # A failure handling a message is logged once in this long.

_hub = None


class Hub:
    """The Bridge's end of the channel: the socket (core/live_channel.py Receiver), the ``live-channel`` thread that
    takes each message to the record stores (JsonDirectoryStore.apply), and what the diagnostics say of it."""

    def __init__(self, state_dir, log):
        self.state = Path(state_dir)
        self.log = log
        self.receiver = live_channel.Receiver(state_dir)
        self.stopped = threading.Event()
        self.counts = collections.Counter()  # Messages taken, by type; "failed": handling one raised.
        self.runners = {}  # job key -> {"pid", "release", "why", "at"} of each runner's latest hello
        self.dropped = {}  # pid -> how many messages that runner said it dropped (its latest ``d``)
        self.last_at = None  # monotonic time of the latest message
        self.logged_at = 0.0
        self.thread = None

    def start(self):
        self.receiver.bind()
        live_channel.serve_local(self.state, self.local)
        self.thread = threading.Thread(target=self.run, name="live-channel", daemon=True)
        self.thread.start()
        return self

    def follow(self):
        """The record stores of the channel's folders follow the disk on their own threads (JsonDirectoryStore.follow):
        once the start's first read of the records is done (app/unified.py warm_records)."""
        for folder in sorted(live_channel.FOLDERS):
            directory_store(self.state / folder).follow()

    def store(self, folder):
        return directory_store(self.state / folder)

    def local(self, folder, name, data, mono):
        """This process's own write (core/state.py atomic_write_bytes): into memory at once, before its listeners hear."""
        self.store(folder).apply(name, data, mono=mono, origin="local")

    def run(self):
        while not self.stopped.is_set():
            try:
                got = self.receiver.receive(1.0)
            except (OSError, AttributeError):  # Closed by stop().
                if self.stopped.is_set():
                    return
                time.sleep(0.5)
                continue
            if got is None or self.stopped.is_set():
                continue
            try:
                self.dispatch(*got)
            except Exception as exc:  # noqa: BLE001 - one message never stops the channel
                self.counts["failed"] += 1
                now = time.monotonic()
                if now - self.logged_at > LOG_EVERY:
                    self.logged_at = now
                    self.log(f"live channel: a {got[0].get('t')} message failed: {type(exc).__name__}")

    def dispatch(self, header, body, pid):
        kind = header["t"]
        self.counts[kind] += 1
        self.last_at = time.monotonic()
        self.dropped[pid] = int(header.get("d") or 0)
        if kind == "rec":
            self.store(header["f"]).apply(header["r"], body, rev=header.get("rev"), mono=header["m"], origin="live")
        elif kind == "hello":
            self.runners[header["key"]] = {"pid": pid, "release": header.get("rel", ""), "why": header["why"],
                                           "at": time.time()}
            while len(self.runners) > 256:
                self.runners.pop(next(iter(self.runners)))

    def stop(self):
        self.stopped.set()
        live_channel.reset()
        self.receiver.wake()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
        self.receiver.close()


def start_hub(state_dir, log):
    """The Bridge's channel, started (app/unified.py main, before the records are read): the Hub, or None when it is off
    or cannot be had (said in one line, never in the way of the start)."""
    global _hub
    if not live_channel.enabled():
        if live_channel.wanted_without_root():
            log("live channel off: COVEY_LIVE_CHANNEL=1 needs COVEY_LOCK_ROOT (docs/runtime-locks.md)")
        return None
    try:
        hub = Hub(state_dir, log).start()
    except (OSError, ValueError) as exc:
        log(f"live channel off: {type(exc).__name__}: {exc}")
        return None
    _hub = hub
    log(f"live channel on at {hub.receiver.path}")
    return hub


def hub():
    """The Bridge's Hub while it runs; None without one (off, or a task runner)."""
    return _hub


def stop_hub():
    global _hub
    if _hub is not None:
        _hub.stop()
    _hub = None


# A task runner's side ----------------------------------------------------------------------------------------------

def runner_start(state_dir, key, log=None):
    """A runner sends its writes from now on, and says hello: app/runner.py _build, before the job runs."""
    sender = live_channel.connect(state_dir, log=log)
    if sender is not None:
        sender.hello(key, RELEASE, "start")
    return sender


def resync(key):
    """The Bridge restarted (the inbox's bridge_restarted): what this runner last sent, again."""
    sender = live_channel.sender()
    if sender is not None:
        sender.resync(key)


def signal(key, what):
    """``done``, ``exit`` (app/runner.py _finish) or ``request`` (app/runner_ipc.py RunnerLink.enqueue) to the Bridge."""
    sender = live_channel.sender()
    if sender is not None:
        sender.run(key, what)


def flush(timeout=0.5):
    """What is still kept, sent before the runner exits: ``timeout`` seconds at most, none when no Bridge is there."""
    sender = live_channel.sender()
    if sender is not None:
        sender.flush(timeout)
