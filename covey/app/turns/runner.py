"""The task runner process: one job of the Bridge, to completion (bin/covey_runner.py).

It rebuilds the Bridge from the arguments in the run directory's handoff.json, runs
the job there and serves the Bridge's forwarded clicks and answers from the inbox
until the job and the uploads and card updates it started have finished. The run
directory protocol is in core/run_dir.py, app/turns/runner_spawn.py and app/runner_ipc.py.
"""
from __future__ import annotations

import argparse
import dataclasses
import os
import select
import signal
import threading
import time
from pathlib import Path
from typing import Any

from covey.core import env as cenv
from covey.app import runner_ipc
from covey.app.turns import home_turn, live, runner_spawn
from covey.feishu import sdk
from covey.app.unified import UnifiedBridgeApp
from covey.core import home, page_copy, storage_watch, timing
from covey.core.background import CARD_CLOSE, CARD_UPDATES, FACT_CHECK, RECORDS, RELAY, UPLOAD, WARMUP
from covey.core.harness import backend_capabilities
from covey.core.jobs import context_for_job, jobs_dir
from covey.core.locks import configure_card_locks
from covey.app.runtime import print_log
from covey.core.run_dir import (HANDOFF, STOP_SIGNAL, WAKE_SIGNAL, hold_run_lock, mark_done, mark_exit, read_steady,
                                release_run_lock)
from covey.core.state import utc_now_iso
from covey.core.store import directory_store, flush_notes
from covey.core.task_processes import OWNER_BG_ENV, OWNER_JOB_ENV, OWNER_TOPIC_ENV, TASK_DIR_ENV, format_owner_job
from covey.core.topics import format_owner_topic
from covey.feishu.transport import configure_receipts

UPLOAD_GRACE = 30 * 60
UPDATE_GRACE = 60
FACT_GRACE = 10  # A reply's 实查 is git and a few stats: past this its disk is stuck, and its finding is dropped.
# A relay that goes after the topic is freed (a stopped turn's, app/butler/butler_relay.py _stopped): it read every topic of
# the chat for its links, up to 90 s on a slow disk (2026-12), and one cut off by the exit never goes.
RELAY_GRACE = 5 * 60
BACKGROUND = {UPLOAD, CARD_UPDATES, CARD_CLOSE, WARMUP, RELAY, FACT_CHECK}
RELEASE = Path(__file__).resolve().parents[3]  # covey/app/turns/runner.py -> the release's root


def warm_records(state_dir):
    """Bring this process's job and question stores (core/store.py) up to date on a background thread,
    from its first moment: from the Bridge's .index and the journal since, so later queries read only
    the records they select. Without .index it reads every record, 2.3 s from NAS for 927 job records
    (S34), which then slowed the runner's start by 0.3-0.8 s (S41). Building the prompt queried them
    before the backend started, and so did a 补充 click during the start; a query meanwhile waits for
    this instead of starting its own; a failed one changes nothing (the next query catches up)."""
    def warm():
        try:
            for folder in (jobs_dir(state_dir), state_dir / "questions"):
                directory_store(folder).catch_up()
        except Exception:  # noqa: BLE001 - only a head start
            pass
    thread = threading.Thread(target=warm, daemon=True, name=RECORDS)
    try:
        thread.start()
    except RuntimeError:
        return None
    return thread


PARTS_DELAY = 3.0


def warm_parts(gateway, stop, delay=PARTS_DELAY):
    """Build the Bridge's own parts (UnifiedBridgeApp.PARTS) once the job is under way, so the first forwarded click
    does not pay for their imports (about 0.1-0.2 s): a click earlier builds them itself, and a runner that ends
    sooner never does. Not one of ``BACKGROUND``: the exit does not wait for it; a failure only shows at the click."""
    if stop.wait(delay):
        return
    try:
        gateway.menu  # Any part: the first use builds them all.
    except Exception:  # noqa: BLE001 - only a head start
        pass


def _background(before: set) -> list:
    return [t for t in threading.enumerate()
            if t not in before and t.is_alive() and t.name in BACKGROUND and t is not threading.current_thread()]


def _wait_background(before: set, *, uploads=True) -> None:
    """Uploads and card updates the job started finish before the process ends; ``uploads`` False:
    all but the uploads, a relay waiting for others (RELAY) and the reply's 实查 (FACT_CHECK), which do not hold the
    topic. Each for at most its own grace from the start of this wait, the shortest grace first: a thread of a longer one
    waited for first never leaves one of a shorter one no wait at all."""
    def grace(thread):
        return (UPLOAD_GRACE if thread.name == UPLOAD else FACT_GRACE if thread.name == FACT_CHECK
                else RELAY_GRACE if thread.name == RELAY else min(UPDATE_GRACE, UPLOAD_GRACE))

    started = time.monotonic()
    for thread in sorted(_background(before), key=grace):
        if not uploads and thread.name in (UPLOAD, RELAY, FACT_CHECK):
            continue
        thread.join(max(0.0, started + grace(thread) - time.monotonic()))


def interrupt(job) -> None:
    """SIGTERM: the backend stops as for 停止, but the task is interrupted, not stopped. A container's
    shutdown sends every process one: read as the stop button, it ended a task "已停止" and its card
    offered only 重新投递结果. The worker leaves the turn unsettled and the
    record running; the Bridge marks it interrupted with 检查并继续, as after a runner that died. A stop
    already asked for stays a stop. Flags only: the handler runs in the middle of the butler's work."""
    if not job.cancel_event.is_set():
        job.interrupted = True
    job.cancel_event.set()


def apply_emergency_stop(job, log) -> bool:
    """Apply a SIGUSR2 emergency stop on the ``stop-guard`` thread (never inside a signal handler).

    Runs under ``job.execution_lock`` so ``cancel_requested_by/at``, ``signal_stopped``, ``hung_stop``
    takeover and ``job.cancel_event.set()`` are atomic with ``runner-inbox`` and ``runs.py``, and
    skips jobs whose turn is already finalized. Returns True when the job should be hard-stopped.
    """
    with job.execution_lock:
        if job.answer_finalized:
            return False
        if not job.cancel_event.is_set():
            if not job.cancel_requested_by:
                job.cancel_requested_by = "card"
            if not job.cancel_requested_at:
                job.cancel_requested_at = utc_now_iso()
            job.runtime.signal_stopped = True
            job.cancel_event.set()
        elif getattr(job, "hung_stop", None) and not job.hung_stop.get("ended"):
            job.hung_stop = None
            job.cancel_requested_by = job.cancel_requested_by or "card"
            job.cancel_requested_at = job.cancel_requested_at or utc_now_iso()
            job.runtime.signal_stopped = True
    log(f"task runner emergency stop signal job=#{job.job_id}")
    return True


@dataclasses.dataclass
class _Setup:
    """The handed-off job in this process: its Bridge (``gateway``), Harness app, job and context, and what the
    runner's end puts back (``previous_timing``, ``previous_card_locks``) or ends (``started``)."""
    gateway: Any
    app: Any
    job: Any
    ctx: Any
    started: Any
    previous_timing: Any
    previous_card_locks: Any


@dataclasses.dataclass
class _Inbox:
    """The thread that serves the run directory's inbox while the job runs (``_serve``); ``before``: the threads
    there were before the job, so its exit waits only for those it started (``_wait_background``)."""
    before: set
    stop: threading.Event
    thread: threading.Thread
    woken: Any
    stop_trigger: Any = None
    guard: Any = None
    inbox_trigger: Any = None
    demux: Any = None
    demux_quit: Any = None
    guard_timers: Any = None


def runner_main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run one bridge job to completion in this process.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--await-handoff", default="", help=argparse.SUPPRESS)  # runner_spawn.prestart_runner
    parser.add_argument("--compact-only", action="store_true", help=argparse.SUPPRESS)  # app/butler/idle_compaction.py
    args = parser.parse_args(argv)
    if args.compact_only:  # No job: the butler's session compacted while it is idle, in its own directory.
        from covey.app.butler.compact_runner import compact_main
        return compact_main(args.run_dir)
    # A Bridge started from a topic's shell passes that turn's home variables on: this process's own lark-cli calls (the
    # images of ``show_images``) would go through 本机高危命令拦截's shim, refused as the topic's own sends.
    dropped = home.own_environment(os.environ)
    if dropped:
        print_log(f"task runner environment: a turn's {', '.join(dropped)} left out")
    original = cenv.get(runner_spawn.RUNNER_PYTHONPATH)
    for spelling in cenv.spellings(runner_spawn.RUNNER_PYTHONPATH):
        os.environ.pop(spelling, None)
    if original is not None:
        os.environ["PYTHONPATH"] = original  # See runner_env: the task's commands keep the bridge's.
    directory = args.run_dir.absolute()
    # A read or lock on the network disk that hangs is logged with its stack in runner.log, as at the Bridge: without it
    # a runner once waited 441 s on topic.json before its job started, and its log said nothing in between.
    storage_watch.start(print_log)
    # Inherited by the Harness and every command it starts, wherever they end up (core/task_processes.py).
    cenv.put(os.environ, TASK_DIR_ENV, str(directory))  # Both spellings: tools of an older release read the old one.
    handoff, early = _await(args, directory)
    if handoff is None:
        return 0  # No job came: nothing ran and nothing is left behind.
    if not _locked(handoff, directory):
        return 0  # Another runner runs this job: nothing ran here and nothing of its run directory changed.
    try:
        page_copy.start(directory.parents[1], role="runner", log=print_log)
        setup = _build(handoff, early, directory)
        os.environ.pop(OWNER_BG_ENV, None)
        owner_updates = {}
        topic_tag = format_owner_topic(setup.ctx.state_dir, getattr(setup.job, "topic_id", "") or getattr(setup.ctx, "topic_id", ""))
        if topic_tag:
            owner_updates[OWNER_TOPIC_ENV] = topic_tag
        job_tag = format_owner_job(getattr(setup.job, "job_id", None))
        if job_tag:
            owner_updates[OWNER_JOB_ENV] = job_tag
        if owner_updates:
            os.environ.update(owner_updates)
        export_home(setup.ctx)
        inbox = _serve(setup, directory)
        status = "finished"
        try:
            setup.gateway.process_reply_job(setup.job, setup.ctx)
        except BaseException as exc:  # noqa: BLE001 - always leave an exit record
            status = "error:" + type(exc).__name__
            setup.gateway.runtime.log(f"task runner failed: {type(exc).__name__}")
        finally:
            _finish(setup, directory, inbox, status)
    finally:
        page_copy.stop(timeout=page_copy.RUNNER_FLUSH_SECONDS)
        release_run_lock(directory)
    return 0


def export_home(ctx) -> None:
    """Put the job's cache variables (app/turns/home_turn.py ``env``: TMPDIR, XDG_CACHE_HOME … in its run directory) in this
    process's environment, which the Harness and every command it runs inherit. Not what only the turn's Harness gets
    (core/home.py ``TURN_ENV`` and ``<数据根>/bin`` first on ``PATH``): each backend puts those in its Harness's environment
    itself (core/home.py ``env``), and here they sent this process's own lark-cli calls through 本机高危命令拦截's shim, which
    refused every image of ``show_images`` as a topic's own send to Feishu. Nothing changes when they cannot be had."""
    try:
        found = home_turn.env(ctx)
    except (OSError, ValueError, AttributeError) as exc:
        print_log(f"task runner: home environment not set ({type(exc).__name__})")
        return
    os.environ.update({name: value for name, value in found.items() if name not in home.TURN_ENV and name != "PATH"})


def _locked(handoff, directory) -> bool:
    """This runner holds its run directory's lock (core/run_dir.py hold_run_lock), before it writes anything there: False
    when another process kept it the whole RUN_LOCK_WAIT, a runner of the same job that runs it, so this one leaves (T814:
    a Bridge that took a live runner for gone started a second one, and both wrote the job's card). A lock that cannot be
    taken at all leaves the runner as runners were before it."""
    held, job = hold_run_lock(directory), f"job=#{handoff['job']['fields'].get('job_id')} pid={os.getpid()}"
    if held is None:
        print_log(f"task runner {job} runs without a run lock: it could not be taken")
    elif held is False:
        print_log(f"task runner {job} ran nothing: another task runner holds its run directory")
    return held is not False


def _await(args, directory):
    """(the handoff, the Bridge built while waiting for it or None). A prestarted runner (``--await-handoff``)
    builds its Bridge while the Bridge writes the job's card and record, then waits; the handoff is None when no
    job came. Otherwise the handoff is already in the run directory."""
    if not args.await_handoff:
        return read_steady(directory / HANDOFF), None  # Written by the Bridge just before it started this process.
    # Started while the bridge writes the job's card and record: this runner's slow start (its
    # imports, the records, its Bridge) is done by the time the job is handed to it.
    warm_records(directory.parents[1])  # run_dir: <state>/runs/<job>/
    script = RELEASE / "bin" / "covey_bridge.py"
    early = (str(script), UnifiedBridgeApp(script_path=script, task_runner=True))
    return runner_spawn.await_handoff(directory, args.await_handoff), early


def _build(handoff, early, directory) -> _Setup:
    """The handed-off job ready to run here: this runner registered first, its Bridge (the early one when it runs
    the same script), timing, the context, the job loaded and registered, SIGTERM interrupting it."""
    fields = handoff["job"]["fields"]
    me = (directory, os.getpid(), RELEASE, fields.get("job_id"), fields.get("message_id", ""),
          handoff["harness"])
    # First, before anything slow: a bridge stopped mid-handoff still finds this runner alive. Not when runner.json says
    # so already, as the Bridge writes it before a prestarted runner's handoff: the two replacing it at once made the
    # Bridge's read of it fail on ByteFuse, and the Bridge took this runner for dead (T740).
    if not runner_spawn.registered(*me):
        runner_spawn.register_runner(*me)
    if early is None:
        warm_records(directory.parents[1])
    if early is not None and early[0] == handoff["script_path"]:
        gateway = early[1]
    else:
        gateway = UnifiedBridgeApp(script_path=Path(handoff["script_path"]), task_runner=True)
    previous_timing = timing.configure(gateway.runtime.log)  # Millisecond timing lines (core/timing.py).
    # This runner's start, from the bridge writing its handoff to its first Feishu call, on any thread.
    started = timing.begin("runner", started=timing.at(handoff["created_at"]) if handoff.get("created_at") else None,
                           process=True, until_call=True, job=f"#{fields.get('job_id')}", harness=handoff["harness"],
                           **({"prestarted": "yes"} if early is not None else {}))
    timing.mark("app")
    gateway.runtime.runner = runner_ipc.RunnerLink(directory)
    ctx = gateway.build_context(gateway.build_parser().parse_args(handoff["argv"]))
    timing.mark("built")
    # Its record writes to the Bridge as they are written, when the 本机实时通道 is on (app/turns/live.py); nothing otherwise.
    live.runner_start(ctx.state_dir, directory.name, gateway.runtime.log)
    gateway.runtime.owner_open_id = handoff.get("owner") or None
    configure_receipts(ctx.state_dir)
    previous_card_locks = configure_card_locks(ctx.state_dir)  # The bot locks this job's cards too (repo review E4).
    app = gateway.apps[handoff["harness"]]
    app.harness.started = True  # The bridge already ran the backend's startup check.
    job = runner_spawn.load_job(handoff["job"])
    job.harness_capabilities = backend_capabilities(app.backend, context_for_job(app.harness.context, job))
    page_copy.remember_job_chat(directory.name, str(getattr(job, "chat_id", "") or ""))
    gateway.runtime.jobs.register(job)
    signal.signal(signal.SIGTERM, lambda *_: interrupt(job))
    return _Setup(gateway, app, job, ctx, started, previous_timing, previous_card_locks)


def _serve(setup, directory) -> _Inbox:
    """Start serving the inbox (clicks, 补充, answers for this job) on ``runner-inbox``, a non-disk-touching
    ``signal-demux`` thread reading CPython's ``set_wakeup_fd`` pipe to route WAKE_SIGNAL to ``runner-inbox``
    and STOP_SIGNAL to ``stop-guard`` (100% async-signal-safe, works even if main/inbox threads are in NFS D-state),
    and the SDK warm-up after taking ``before``, so the exit waits for it too."""
    gateway, app, job, ctx = setup.gateway, setup.app, setup.job, setup.ctx
    stop = threading.Event()
    inbox_trigger = threading.Event()
    stop_trigger = threading.Event()
    guard_timers: list[Any] = []
    woken = runner_ipc.accept_wake(directory, stop_signal=True)
    demux_quit = None
    demux = None

    if woken is not None:
        quit_r, quit_w = os.pipe()
        os.set_blocking(quit_r, False)
        os.set_blocking(quit_w, False)
        demux_quit = (quit_r, quit_w)
        wake_byte = int(WAKE_SIGNAL)
        stop_byte = int(STOP_SIGNAL)

        def demux_signals():
            while not stop.is_set():
                try:
                    ready, _, _ = select.select([woken, quit_r], [], [], 0.3)
                except (OSError, ValueError):
                    break
                if quit_r in ready or stop.is_set():
                    break
                if woken in ready:
                    try:
                        data = os.read(woken, 512)
                    except BlockingIOError:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    if stop_byte in data:
                        stop_trigger.set()
                    if wake_byte in data:
                        inbox_trigger.set()

        demux = threading.Thread(target=demux_signals, daemon=True, name="signal-demux")

    def guard_stop():
        armed = False
        while True:
            stop_trigger.wait()
            if stop.is_set():
                return
            stop_trigger.clear()
            if not apply_emergency_stop(job, gateway.runtime.log):
                continue
            if not armed:
                from covey.app.clicks.task_controls import hard_stop_later
                timer = hard_stop_later(job, gateway.runtime.log, wait_for_process=True)
                if timer is not None:
                    guard_timers.append(timer)
                    armed = True

    def serve():
        while not stop.is_set():
            try:
                runner_ipc.take_inbox(gateway, app, job, ctx, directory)
            except OSError as exc:  # The run directory's disk failed for a moment: a thread that ended here takes no 停止 any more.
                gateway.runtime.log(f"runner inbox not read, asked again: {type(exc).__name__} errno={exc.errno}")
            if inbox_trigger.wait(0.3):
                inbox_trigger.clear()
    before = set(threading.enumerate())
    if gateway.runtime.feishu_enabled:
        sdk.warm_sdk(ctx.profile, gateway.runtime.log)  # After ``before``: the exit waits for it too.
    guard = threading.Thread(target=guard_stop, daemon=True, name="stop-guard")
    guard.start()
    if demux is not None:
        demux.start()
    thread = threading.Thread(target=serve, daemon=True, name="runner-inbox")
    thread.start()
    threading.Thread(target=warm_parts, args=(gateway, stop), daemon=True, name="runner-parts").start()
    gateway.runtime.log(f"task runner job=#{job.job_id} harness={app.spec.name} pid={os.getpid()}")
    return _Inbox(before, stop, thread, woken, stop_trigger, guard, inbox_trigger, demux, demux_quit, guard_timers)


def _stop_demux(inbox) -> None:
    quit_fds = inbox.demux_quit
    if quit_fds is not None:
        try:
            os.write(quit_fds[1], b"x")
        except OSError:
            pass
    if inbox.demux is not None:
        inbox.demux.join(timeout=2)
    if quit_fds is not None:
        for fd in quit_fds:
            try:
                os.close(fd)
            except OSError:
                pass
        inbox.demux_quit = None


def _cancel_guard_timers(inbox) -> None:
    for timer in inbox.guard_timers or ():
        try:
            timer.cancel()
        except Exception:  # noqa: BLE001 - best-effort timer cleanup at runner exit
            pass


def _finish(setup, directory, inbox, status) -> None:
    """How the runner ends, in this order; a step that raises ends it there, leaving the ones after it undone.
    Clicks are still served meanwhile: this process owns the card. Its last card writes first; then the bridge
    may free the topic (done.json) while the uploads finish; then the inbox stops and what came last is served."""
    gateway, app, job, ctx, before = setup.gateway, setup.app, setup.job, setup.ctx, inbox.before
    if job.interrupted and status == "finished":
        status = "interrupted"  # The Bridge's "task runner ended" line says so.
    for step in (
            lambda: _wait_background(before, uploads=False),
            # The journal has this turn's record writes before the Bridge frees the topic: the next runner of the topic
            # catches up from it (core/store.py note_change appends them on a thread of its own).
            flush_notes,
            lambda: mark_done(directory, status),
            lambda: live.signal(directory.name, "done"),  # The Bridge frees the topic now, not at its next look.
            lambda: _wait_background(before),
            inbox.stop.set,
            lambda: inbox.inbox_trigger.set() if inbox.inbox_trigger is not None else None,
            lambda: inbox.stop_trigger.set() if inbox.stop_trigger is not None else None,
            lambda: _stop_demux(inbox),
            lambda: inbox.thread.join(timeout=5),
            lambda: inbox.guard.join(timeout=2) if inbox.guard is not None else None,
            lambda: _cancel_guard_timers(inbox),
            lambda: runner_ipc.release_wake(inbox.woken),
            lambda: runner_ipc.take_inbox(gateway, app, job, ctx, directory),
            # One held as the job left the registry (its process_reply_job settled those before): marked before
            # exit.json, so the Bridge's finish_detached queues the butler's.
            lambda: app.steering.settle_held_at_end(context_for_job(app.harness.context, job), job),
            lambda: _wait_background(before),
            flush_notes,
            lambda: mark_exit(directory, status),
            lambda: live.signal(directory.name, "exit"),
            lambda: live.flush(0.5),  # What the channel still kept, at most this long, none with no Bridge there.
            lambda: timing.end(setup.started),
            timing.flush,
            lambda: timing.configure(setup.previous_timing),
            lambda: configure_card_locks(setup.previous_card_locks)):
        step()
