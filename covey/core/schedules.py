"""周期任务 (COVEY_SCHEDULES, on unless 0; docs/usage.md 周期任务): 到点回来看 made to repeat. The owner (on the web page, or
the butler for him with schedule_set) sets a rule, such as 工作日 09:00, and what to do; at each time the Bridge starts one
turn of the butler or of an ordinary topic with it (app/schedules.py).

A rule is ``{"every": "day"|"workday"|"week"|"hours", "at": "HH:MM", "days": [1..7], "hours": N}`` in UTC+8 (core/quiet_hours.py
ZONE, no summer time): ``days`` (1 Monday … 7 Sunday) only for ``week``, ``hours`` (1..HOURS_MAX) only for ``hours``, which is
every N hours of each day from ``at`` to the day's end. ``workday`` is Monday to Friday; no public holiday is known. ``text``
says a rule in words (工作日 09:00), ``next_after`` finds its next time, ``latest`` its last one so far, and web/client's
schedules.ts says and finds the same.

The record, one per schedule, ``schedules/<id>.json`` (only the Bridge writes it, under the ``schedule`` lock of its id; no
Feishu call under it): ``id``, ``chat_id``, ``title``, ``prompt`` (what to do, with the background its turn needs: it does not
see the chat it was set in), ``target`` (``{"kind": "butler"}``, the butler of ``chat_id`` whatever session it has when the time
comes, or ``{"kind": "topic", "topic_id": …}``), ``rule``, ``enabled``, ``paused_why`` (why the Bridge turned it off), ``next_at``
(None while off), ``created_at``, ``created_by`` (``web`` or ``butler``), ``updated_at``, ``current`` (the turn it queued last:
``occurrence``, ``message``, ``fired_at``, ``topic_id``) and ``runs`` (the last RUNS_KEPT, newest first: ``at`` the time it was
due, ``fired_at``, ``state`` FIRED / SKIPPED / FAILED, ``why``, ``message``, ``topic_id``, ``late``, ``missed``). Off, nothing
reads or writes the folder. Standard library and core only.
"""
from __future__ import annotations

import datetime
import re
import secrets
import time
from pathlib import Path

from covey.core.locks import resource_lock
from covey.core.process_env import env_flag
from covey.core.quiet_hours import ZONE
from covey.core.state import read_for_write, read_object, write_json

SWITCH = "COVEY_SCHEDULES"
FOLDER = "schedules"
PREFIX = "schedule-"  # A topic's schedule turn's message id: ``schedule-<id>-<due time>`` (``message_id``).
EVERY = ("day", "workday", "week", "hours")
HOURS_MAX = 12
TITLE_CHARS, PROMPT_CHARS, COUNT = 20, 2000, 30
RUNS_KEPT = 20
FIRED, SKIPPED, FAILED = "fired", "skipped", "failed"
BUTLER = "butler"
ID = re.compile(r"[0-9a-f]{8}")
TOPIC_ID = re.compile(r"[0-9a-f]{16,128}")
AT = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
DAY_NAMES = "一二三四五六日"
LOOK_DAYS = 8  # Days a search for the next or the last time looks through: every rule has one within a week.


def enabled() -> bool:
    """Whether 周期任务 is on: COVEY_SCHEDULES unset or anything but 0/off/false/no (read on every call)."""
    return env_flag(SWITCH, True)


# -- rules ---------------------------------------------------------------------------------------------------------------

def rule_of(raw) -> dict | str:
    """``raw`` as a rule (its fields in order, ``days`` sorted, ``hours`` 0 unless every N hours); a str that says what is
    wrong with it otherwise."""
    if not isinstance(raw, dict):
        return "规则要写成 {every, at}"
    every = raw.get("every")
    if every not in EVERY:
        return "规则的 every 只能是 day、workday、week、hours"
    at = str(raw.get("at") or "").strip()
    if len(at) == 4 and at[1] == ":":
        at = "0" + at
    if not AT.fullmatch(at):
        return "时间要写成 HH:MM（00:00 到 23:59）"
    days, hours = [], 0
    if every == "week":
        found = raw.get("days")
        if not isinstance(found, list) or not found or any(isinstance(d, bool) or not isinstance(d, int) or not 1 <= d <= 7
                                                           for d in found):
            return "每周要选星期几（1 是周一，7 是周日）"
        days = sorted(set(found))
    if every == "hours":
        found = raw.get("hours")
        if isinstance(found, bool) or not isinstance(found, int) or not 1 <= found <= HOURS_MAX:
            return f"每隔几小时要是 1 到 {HOURS_MAX} 的整数"
        hours = found
    return {"every": every, "at": at, "days": days, "hours": hours}


def text(rule) -> str:
    """The rule in words: 每天 09:00, 工作日 09:00, 周末 10:00, 每周一、三、五 18:30, 每天 09:00 起每 2 小时."""
    every, at = rule["every"], rule["at"]
    if every == "hours":
        return f"每天 {at} 起每 {rule['hours']} 小时"
    if every == "workday" or (every == "week" and rule["days"] == [1, 2, 3, 4, 5]):
        return f"工作日 {at}"
    if every == "day" or (every == "week" and len(rule["days"]) == 7):
        return f"每天 {at}"
    if rule["days"] == [6, 7]:
        return f"周末 {at}"
    return "每周" + "、".join(DAY_NAMES[d - 1] for d in rule["days"]) + f" {at}"


def _day_ok(rule, weekday) -> bool:
    every = rule["every"]
    return every in ("day", "hours") or (every == "workday" and weekday <= 5) or (every == "week" and weekday in rule["days"])


def _minutes(rule) -> list:
    """The minutes of a day the rule's times are at, in order."""
    hour, minute = (int(part) for part in rule["at"].split(":"))
    first = hour * 60 + minute
    if rule["every"] != "hours":
        return [first]
    return list(range(first, 24 * 60, rule["hours"] * 60))


def _times(rule, day):
    """The rule's times (seconds) on ``day`` (a date in ZONE), in order; none on a day it skips."""
    if not _day_ok(rule, day.isoweekday()):
        return []
    midnight = datetime.datetime(day.year, day.month, day.day, tzinfo=ZONE).timestamp()
    return [midnight + minutes * 60 for minutes in _minutes(rule)]


def next_after(rule, after) -> float:
    """The rule's first time later than ``after`` (seconds)."""
    day = datetime.datetime.fromtimestamp(after, ZONE).date()
    for offset in range(LOOK_DAYS):
        for at in _times(rule, day + datetime.timedelta(days=offset)):
            if at > after:
                return at
    raise ValueError("no time within a week")  # Not for a rule ``rule_of`` gave.


def latest(rule, now) -> float | None:
    """The rule's last time at or before ``now``, None without one in the week before."""
    day = datetime.datetime.fromtimestamp(now, ZONE).date()
    for offset in range(LOOK_DAYS):
        found = [at for at in _times(rule, day - datetime.timedelta(days=offset)) if at <= now]
        if found:
            return found[-1]
    return None


def between(rule, start, end, limit=999) -> int:
    """How many of the rule's times are at or after ``start`` and before ``end`` (at most ``limit``)."""
    count, at = 0, start - 0.001
    while count < limit:
        at = next_after(rule, at)
        if at >= end:
            break
        count += 1
    return count


def when(at, now=None) -> str:
    """A time as the page and the cards say it: 今天 09:00, 明天 09:00, 昨天 09:00, 11-30 周一 09:00."""
    now = time.time() if now is None else now
    then = datetime.datetime.fromtimestamp(at, ZONE)
    days = (then.date() - datetime.datetime.fromtimestamp(now, ZONE).date()).days
    clock = then.strftime("%H:%M")
    if days == 0:
        return f"今天 {clock}"
    if days == 1:
        return f"明天 {clock}"
    if days == -1:
        return f"昨天 {clock}"
    return f"{then.strftime('%m-%d')} 周{DAY_NAMES[then.isoweekday() - 1]} {clock}"


# -- records -------------------------------------------------------------------------------------------------------------

def path(state_dir, schedule_id) -> Path:
    return Path(state_dir) / FOLDER / f"{schedule_id}.json"


def message_id(schedule_id, occurrence) -> str:
    """The message id of a topic's turn the schedule queues for its time ``occurrence``."""
    return f"{PREFIX}{schedule_id}-{int(occurrence)}"


def is_schedule(message) -> bool:
    """Whether a job's message id is a topic's schedule turn's (a butler's has the bot's message of its own)."""
    return isinstance(message, str) and message.startswith(PREFIX)


def new_id() -> str:
    return secrets.token_hex(4)


def read(state_dir, schedule_id) -> dict:
    if not isinstance(schedule_id, str) or not ID.fullmatch(schedule_id):
        return {}
    record = read_object(path(state_dir, schedule_id))
    return record if record.get("id") == schedule_id else {}


def records(state_dir, chat_id=None) -> list:
    """Every schedule (of ``chat_id`` when given): the ones on by their next time, then the ones off by when they were set."""
    folder = Path(state_dir) / FOLDER
    try:
        names = sorted(p.stem for p in folder.glob("*.json"))
    except OSError:
        return []
    found = [record for record in (read(state_dir, name) for name in names)
             if record and (chat_id is None or record.get("chat_id") == chat_id)]
    return sorted(found, key=lambda r: (not r.get("enabled"), float(r.get("next_at") or 0) if r.get("enabled") else 0,
                                        float(r.get("created_at") or 0)))


def stamps(state_dir) -> tuple:
    """What tells a change of any record: each file's name and mtime."""
    folder = Path(state_dir) / FOLDER
    try:
        return tuple(sorted((p.name, p.stat().st_mtime_ns) for p in folder.glob("*.json")))
    except OSError:
        return ()


def change(state_dir, schedule_id, edit):
    """``edit(record)`` under the schedule's lock: the record it returns is written (None removes it). What was written. A file
    that cannot be read is not written over (core/state.py Unreadable, a ValueError)."""
    target = path(state_dir, schedule_id)
    with resource_lock("schedule", schedule_id):
        found = read_for_write(target)
        current = found if found.get("id") == schedule_id else {}
        new = edit(dict(current))
        if new is None:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json(target, {"schema_version": 1, **new}, ensure_ascii=False)
        return new


def target_of(raw) -> dict | str:
    """``raw`` (``butler``, a topic id, or a target record) as a target record; a str that says what is wrong otherwise."""
    if isinstance(raw, dict):
        raw = BUTLER if raw.get("kind") == BUTLER else raw.get("topic_id")
    raw = str(raw or "").strip()
    if raw == BUTLER:
        return {"kind": BUTLER}
    if TOPIC_ID.fullmatch(raw):
        return {"kind": "topic", "topic_id": raw}
    return "交给谁要写 butler（管家）或话题"


def made(chat_id, title, prompt, target, rule, *, by, now, enabled_=True) -> dict:
    """A new schedule's record, its first time after ``now``."""
    return {"id": new_id(), "chat_id": chat_id, "title": title, "prompt": prompt, "target": target, "rule": rule,
            "enabled": bool(enabled_), "paused_why": "", "next_at": next_after(rule, now) if enabled_ else None,
            "created_at": now, "created_by": by, "updated_at": now, "current": {}, "runs": []}


def kept(runs, entry) -> list:
    """``entry`` before ``runs``, the last RUNS_KEPT."""
    return [entry, *(runs or [])][:RUNS_KEPT]
