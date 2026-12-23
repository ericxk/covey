"""首包长静默: a running turn whose model has not answered anything yet, which stage it is held at, and why.

The task monitor (core/longtask.py) keeps the stage on the job's record as ``model_wait`` (WAIT) until the backend's first
output, from what it knows already: no clock or thread of its own. ``wait_of`` works it out in the task runner; ``silence`` reads
it back in the Bridge for the web page's 看诊断 (docs/web.md ``progress.silence``), beside what the availability watch last saw
of the same route. A model that began to reason is at work: it is named so, and never offered another model for it.

The page says 已静默 once SILENT_SECONDS passed without output, the same line it draws itself (web/client/src/cv/topicText.ts
PRE_OUTPUT_QUIET_WARN_SEC); what is read here is ready LEAD_SECONDS earlier, so it is on the page by then: a record is
written, and so pushed, at least that often while a turn runs (core/longtask.py PERSIST_HEARTBEAT).
"""
from __future__ import annotations

from covey.core import assist, failure
from covey.core.metrics import run_start

SILENT_SECONDS = 180
LEAD_SECONDS = 60
REASON_CHARS = 200  # Of the upstream's own words on a retry, as the page shows them.
WAIT = "model_wait"  # The job record's field: {stage, since, ...}, None once the backend answered.
SWITCH = "silence_switch"  # The job record's field: 切备用重试 asked of this turn, {at, by} (app/turns/silent_switch.py).
PREPARING, QUEUED, RETRYING, STARTING, WAITING, THINKING = "preparing", "queued", "retrying", "starting", "waiting", "thinking"
# The stages another model gets past. One still being prepared has asked no model, and one that reasons is answering.
SWITCHABLE = frozenset({QUEUED, RETRYING, STARTING, WAITING})
WORDS = {PREPARING: "还在准备运行环境，没有把请求发给模型", QUEUED: "在排队等这条线路的空位", RETRYING: "上游在报错，正在自动重试",
         STARTING: "后端程序还在启动，没有发出模型请求", WAITING: "请求已经发出，这条线路一直没有返回内容",
         THINKING: "模型已经在思考，还没有输出文字"}
# The same in a few words, for the running line (``label``).
LABELS = {PREPARING: "还在准备环境", QUEUED: "在排队等空位", RETRYING: "上游报错，重试中", STARTING: "后端还在启动",
          WAITING: "线路一直没返回", THINKING: "模型在思考，还没输出"}
ROUTE_ERRORS = assist.BREAKS | assist.PASSING  # What a turn's end says of its route, not of what it was asked (a refusal, a stop).
SEEN_SECONDS = 1800  # An error of the same route the availability watch saw longer ago says nothing of this wait.


def answered(job) -> bool:
    """Whether the backend of ``job`` said anything yet: its first output, or that its model reasons."""
    monitor = getattr(job, "activity_monitor", None)
    return ("first_output" in (getattr(job, "timings", None) or {})
            or monitor is not None and (monitor.output_at is not None or monitor.reasoning_at is not None))


def _seconds(value):
    """A retry's or a queue's ``since`` (ms since the epoch) in seconds, None when it says none."""
    return int(value / 1000) if type(value) in (int, float) and value > 0 else None


def wait_of(job, *, output_at, reasoning_at, requested_at, starting) -> dict | None:
    """What ``job``'s running turn waits for before its first output ({stage, since} and the retry's or the queue's own
    numbers), None once there is some. ``output_at``, ``reasoning_at``, ``requested_at``: when the monitor heard of each;
    ``starting``: whether this backend says when its first model call starts (``requested_at``)."""
    timings = getattr(job, "timings", None) or {}
    if "first_output" in timings or output_at is not None:
        return None
    begun = int(run_start(timings) or 0)
    if reasoning_at is not None:
        return {"stage": THINKING, "since": int(reasoning_at)}
    if "backend_started" not in timings:
        return {"stage": PREPARING, "since": begun}
    retry, queue = job.backend_retry, job.backend_queue
    if retry:
        return {"stage": RETRYING, "since": _seconds(retry.get("since")) or begun, "attempt": int(retry.get("attempt") or 0),
                **({"reason": retry["reason"]} if retry.get("reason") else {})}
    if queue:
        return {"stage": QUEUED, "since": _seconds(queue.get("since")) or begun,
                **({"ahead": int(queue["ahead"])} if "ahead" in queue else {})}
    if starting and requested_at is None:
        return {"stage": STARTING, "since": begun}
    return {"stage": WAITING, "since": int(requested_at or begun)}


def last_error(observations, backend: str, model: str, now: float) -> dict | None:
    """The newest error the availability watch (app/availability.py ``snapshot``) has of ``backend`` at ``model``, not older than
    SEEN_SECONDS: {code, at}; None without one, or when the route worked since."""
    rows = [row for row in observations or () if isinstance(row, dict) and row.get("backend") == backend
            and str(row.get("model") or "") == model and type(row.get("checked_at")) in (int, float)]
    newest = max(rows, key=lambda row: row["checked_at"], default=None)
    if newest is None or newest.get("error") not in ROUTE_ERRORS or now - newest["checked_at"] > SEEN_SECONDS:
        return None
    return {"code": str(newest["error"]), "at": int(newest["checked_at"])}


def silence(record, *, answered: bool, activity_at, observations=(), now: float) -> dict | None:
    """Why the running turn of job ``record`` has said nothing for (nearly) SILENT_SECONDS: {job_id, since, stage, label,
    words, switchable} and, when known, ``detail`` (the retry's count and reason, the queue ahead) and ``code``, ``code_words``,
    ``code_at`` (the route's last error); None for a turn that answered, is not silent that long, or does not run.
    ``answered``: whether any output or step of it is known; ``activity_at``: when it last gave a sign of life. ``since`` is
    that moment, but a retry's or a queue's beginning when it is earlier: each of their notes is no answer. No field changes
    with the clock alone, so the page is pushed only when something did."""
    wait = record.get(WAIT)
    if answered or record.get("status") != "running" or not isinstance(wait, dict):
        return None  # Without WAIT it answered, or an older release's task runner runs it: nothing to say why.
    stage = str(wait.get("stage") or "")
    since = int(activity_at or run_start(record.get("timings")) or wait.get("since") or 0)
    if stage in (RETRYING, QUEUED) and wait.get("since"):
        since = min(since or int(wait["since"]), int(wait["since"]))
    if stage not in WORDS or not since or now - since < SILENT_SECONDS - LEAD_SECONDS:
        return None
    found = {"job_id": record.get("job_id"), "since": since, "stage": stage, "label": LABELS[stage], "words": WORDS[stage],
             "switchable": stage in SWITCHABLE}
    if stage == RETRYING:
        said = str(wait.get("reason") or "")
        found["detail"] = f"已重试 {int(wait.get('attempt') or 0)} 次" + (
            f"，上游返回：{said[:REASON_CHARS]}{'…' if len(said) > REASON_CHARS else ''}" if said else "")
    elif stage == QUEUED and "ahead" in wait:
        found["detail"] = f"前面还有 {int(wait['ahead'])} 个"
    error = last_error(observations, str(record.get("backend") or ""), str(record.get("model") or ""), now)
    if error is not None:
        found.update(code=error["code"], code_words=assist.words(error["code"]), code_at=failure.clock(error["at"], now))
    return found
