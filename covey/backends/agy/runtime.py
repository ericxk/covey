"""One job's turn of agy processes over stream-json (``run_stream``): the first with the prompt, the next ones going on
in the same conversation after a supplement, a hung model request or, in another environment, a failure."""
from __future__ import annotations

import logging
from pathlib import Path
import subprocess
import time

from covey.backends.agy import compaction as agy_compaction
from covey.backends.agy.control import AgyControl, StallWatch, stall_seconds
from covey.backends.agy.errors import (LONG_RESET, error_words, failed_turn, outcome, reset_of, said_words,
                                       stderr_lines)
from covey.backends.agy.events import AntigravityEventAdapter, StreamRows
from covey.backends.agy.words import (STALL_NOTE, STALL_SAID, STALL_SAID_ONCE, SWITCH_NOTE, next_words, quiet_words,
                                      resume_argv, stall_words, user_line)
from covey.core import home as covey_home
from covey.core.harness import JobCancelled
from covey.core.process import device_of, stop_group, stream_subprocess_lines
from covey.core.reply_state import ReplyState

# A process that failed as one of these may go on in another environment, when the agy_turn hook gives one (``switch``).
SWITCHED = ("quota_exhausted", "rate_limited", "authentication_error")
MAX_SWITCHES = 3  # How many times one turn goes on in another environment.
MAX_STALLS = 2  # Hung requests of one turn that go on in the same conversation; the next one fails it as server_fault.


def run_stream(request, argv, stdin, env, switch=None):
    """One job's turn: agy processes, the first with the prompt, each next one resuming the same conversation with
    the supplements that stopped the one before (AgyControl), or, after one that failed as SWITCHED, in the environment
    ``switch`` gives for the failure (the agy_turn hook's ``(env, note)``; None: the turn fails as it did)."""
    ctx, expected_session = request.context, request.session_id
    state = ReplyState(ctx.options, request.inputs.run_id, request.publish)
    adapter = AntigravityEventAdapter(lambda kind, data: request.emit(kind, data, None))
    control = AgyControl(lambda kind, data: request.emit(kind, data, control), device=bool(device_of(ctx)))
    adapter.control = control
    cancel_event = request.inputs.cancel_event
    deadline = time.monotonic() + ctx.timeout if ctx.timeout > 0 else None
    rows = StreamRows(request, adapter, expected_session, control)
    rc, stderr, forced_cleanup = None, "", False
    status, code, text = "failed", "root_incomplete", ""
    switches = 0
    # A process on a device is not this machine's to stop (AgyControl): no StallWatch there.
    stall, stalls, hung = (0.0 if device_of(ctx) else stall_seconds()), 0, False
    start = covey_home.external_cwd(ctx)  # Its workdir, or a topic's outputs directory (``external_cwd``).
    try:
        request.observers.control(control)
    except Exception:
        pass
    try:
        state.invalidate()
        if ctx.options.get("compact_first") and expected_session:
            # A compaction the butler's idle one did not take in time: before the turn, in its environment.
            agy_compaction.compact_before_turn(ctx, argv, env, expected_session, adapter.steps,
                                               add_usage=lambda usage: adapter.add_usage(usage, context=False),
                                               cancel_event=cancel_event, process_observer=request.observers.process)
        while True:
            left = 0 if deadline is None else max(1, int(deadline - time.monotonic()))
            # Where this process keeps its conversations (its HOME, the account the agy_turn hook gave it): a tool step's
            # summary is read there (tool_summary); a device's are on the device.
            adapter.home = None if device_of(ctx) else (env or {}).get("HOME") or str(Path.home())
            adapter.fresh = rows.expected_session is None  # Not resuming a conversation: its result.usage is the turn's.
            watch = StallWatch(control, rows, stall).start()
            try:
                rc, stderr = stream_subprocess_lines(argv, stdin_text=stdin, timeout=left, on_line=rows.on_line,
                                                     env=env, cwd=start, cancel_event=cancel_event,
                                                     process_observer=rows.observe, ctx=ctx)
            finally:
                watch.stop()
            message, event_ids = control.take()
            stalled = control.take_stall()
            if cancel_event.is_set() or rows.invalid or control.closing:
                break
            if stalled:
                # Its model request hung: the same conversation goes on (with the supplements held), or the turn fails.
                if stalls >= MAX_STALLS or (message and "user_input" not in rows.kinds.values()):
                    hung = True
                    break
                stalls += 1
                argv, stdin = stall_words(rows, argv, stdin, stall, message)
                rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                  resumed=rows.resumed or rows.sid is not None)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-stall-{stalls}", "received_at": now,
                                               "text": STALL_NOTE.format(quiet=quiet_words(stall), n=stalls)})
                for event_id in event_ids:
                    control.emit("steer_read", {"event_id": event_id})
                continue
            if message and rows.sid is None:
                break
            if message:
                # Stopped for a supplement (or one came as it ended): the same conversation goes on with it.
                argv, stdin = resume_argv(argv, rows.sid), user_line(message)
                rows = StreamRows(request, adapter, rows.sid, control, resumed=True)
                adapter.stopped(time.time())
                for event_id in event_ids:
                    control.emit("steer_read", {"event_id": event_id})
                continue
            status, code = outcome(rows, rc, stderr, cancel_event)
            if switch is None or switches >= MAX_SWITCHES or status != "failed" or code not in SWITCHED:
                break
            try:
                found = switch({"code": code, "error": str((rows.result or {}).get("error") or ""),
                                "stderr": stderr_lines(stderr), "model": ctx.model, "conversation": rows.sid or ""})
            except Exception:
                logging.getLogger(__name__).warning("agy_turn switch failed", exc_info=True)
                found = None
            if found is None or cancel_event.is_set() or control.closing:
                break
            env, note = found
            switches += 1
            # The same conversation goes on in the other environment.
            argv, stdin = next_words(rows, argv, stdin)
            rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                              resumed=rows.resumed or rows.sid is not None)
            now = time.time()
            adapter.stopped(now)
            adapter.emit("progress_note", {"id": f"agy-switch-{switches}", "text": str(note or SWITCH_NOTE)[:300],
                                           "received_at": now})
        status, code = outcome(rows, rc, stderr, cancel_event)
        if hung and status != "completed" and not cancel_event.is_set():
            status, code = "failed", "server_fault"  # app/turns/auto_retry.py tries again later.
        if status == "completed":
            text = rows.reply()
            state.preserve(rows.sid, ("antigravity-stream", rows.sid, state.run_id), ("final:" + state.run_id,), text)
    except JobCancelled:
        if not state.enabled:
            raise
        status, code = "cancelled", "cancelled"
    except subprocess.TimeoutExpired:
        if not state.enabled:
            raise subprocess.TimeoutExpired("agy", ctx.timeout) from None
        status, code = "timed_out", "timeout"
    except OSError:
        code = "process_exit" if rc is None else "transport_error"
    except Exception:
        code = "storage_failed" if state.storage_failed else "protocol_error"
    finally:
        with control.lock:
            control.closing, control.ready = True, False
        # Only an exceptional exit leaves the process unreaped; signal its private group.
        process = rows.process
        if process is not None and process.poll() is None:
            forced_cleanup = True
            stop_group(process, 5)
        try:
            request.observers.control(None)
        except Exception:
            pass
    if status != "completed":
        try:
            request.emit("backend_failure", {"status": status, "code": code, "stage": "turn",
                                             **({"exit_code": rc} if type(rc) is int else {}),
                                             "stderr": stderr_lines(stderr)}, None)
        except Exception:
            pass
    observed = process.poll() if process is not None else None
    now = time.time()
    words = error_words(rows, stderr) if status == "failed" else ""
    reset = reset_of(words, now) if code in ("rate_limited", "quota_exhausted") else None
    if reset is not None and reset - now > LONG_RESET:
        # "Individual quota reached … Resets in 157h33m41s" (T872): back in days, not minutes; retried every few minutes
        # as a passing limit it was, each failing. Spent, it is retried only at a reset within app/turns/auto_retry.py's wait.
        code = "quota_exhausted"
    result = state.finish(text, rows.sid or expected_session, status, code,
                          identity=bool(rows.sid and rows.result is not None and not rows.invalid),
                          cleanup=not forced_cleanup and type(observed) is int and (rc is None or observed == rc),
                          cancel_event=cancel_event, emit=request.emit)
    said = ("" if status != "failed" else said_words(rows, stderr, rc) if not (hung and code == "server_fault")
            else STALL_SAID.format(n=stalls + 1, quiet=quiet_words(stall)) if stalls
            else STALL_SAID_ONCE.format(quiet=quiet_words(stall)))
    return failed_turn(result, ctx, code, words, reset, now, said)
