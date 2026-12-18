"""Covey 自驱账: of the work on the 群日报's project in the whole China days before (the last seven and the seven before
them), how much the owner raised himself and how much Covey found and pushed on its own, counted read only from
metadata, for 每日健康巡检 (core/health_scan.py ``scan``, its ``self_drive`` part).

What counts, one way on every machine (no setting):

- The project's rooms: its lead's topic and its topics, as ``projects/<id>.json`` names them (``lead_topic_id`` and
  ``threads``); nothing else of that record is read, not its name, goal or notes.
- ``owner``: the turns there the owner's own words started, one per message (a turn retried or edited from one message
  counts once): his message to the lead (``lead``) or in one of its topics (``topics``), a LEGACY turn whose key is one of
  his message ids (core/channel_ids.py ``is_owner_direct_message_id``) or an ``owner``-stamped one; and the butler passing
  his words on (``relay`` at the owner's level, core/turn_source.py ``level``). The lead handing his words on to a topic
  (``lead``) is the same message again and is not counted twice; an answer to a question card and a supplement into a
  running turn raise nothing new and are left out.
- ``covey``: what Covey found and pushed without being asked: the 群日报 candidates the owner ticked (``picked``: the card
  records confirmed, their ``picked``; the lead's turn they started is not counted again), the hard bugs the 日报 fixed
  without asking (``auto_fix``: each day's ``today_bugs`` with ``auto_fix``, each key once a window), and the turns a
  周期任务 started there or the butler or another lead handed there on its own (``relayed``: ``schedule``; ``relay`` at
  the agent's level).
- ``share``: covey / (owner + covey), None when both are 0. ``offered``: the candidates the cards listed, ticked or not.

Of a job record only its topic, key, creation time, ``never_started``, handoff kind and 轮次来源 are read; of a card
record its date, project, status, offered and ticked keys; of a 日报 its date and its bugs' keys and ``auto_fix``.
Nothing is written. The job record reads share one time limit; what it leaves unread is said in ``notes`` and the counts
are low then.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

from covey.core import attention_scan, turn_source
from covey.core.channel_ids import is_owner_direct_message_id, unwrap_edit_wrapper
from covey.core.quiet_hours import ZONE
from covey.core.scan_io import Reads, epoch, job_names, read_json

VERSION = 1
BRIEFINGS = "daily-briefings"  # core/daily_briefing.py FOLDER: one 日报 a day and cards/<date>.json, the card sent for it.
WINDOWS = ("last7", "prev7")
OWNER_PARTS = ("lead", "topics")
COVEY_PARTS = ("picked", "auto_fix", "relayed")
SENT = frozenset({"open", "confirmed", "expired"})  # core/daily_briefing.py: a card that went out with its candidates.
CONFIRMED = "confirmed"


@dataclass(frozen=True)
class Raised:
    """One piece of work begun in the project's rooms: whose (``part``: one of OWNER_PARTS, or ``relayed``), when, and
    what it came of (the owner's message, else the job itself), so one message makes one."""
    part: str
    at: float
    of: str


def raised_of(raw: dict, lead: str) -> Raised | None:
    """The ``Raised`` of a parsed job record of the project's rooms (``lead``: its lead's topic); None for a turn that never
    started or that neither the owner's words nor Covey's own loop began."""
    created = epoch(raw.get("created_at"))
    job_id = raw.get("job_id")
    if created is None or raw.get("never_started") or isinstance(job_id, bool) or not isinstance(job_id, int):
        return None
    kind = turn_source.kind(raw)
    owner = "lead" if raw.get("topic_id") == lead else "topics"
    own = f"job-{job_id}"
    if kind == turn_source.LEGACY:
        key = raw.get("key")
        return Raised(owner, created, unwrap_edit_wrapper(key)) if is_owner_direct_message_id(key) else None
    if kind == turn_source.SCHEDULE:
        return Raised("relayed", created, own)
    said = unwrap_edit_wrapper(turn_source.origin(raw).get("message_id")) or own
    if kind == turn_source.OWNER:
        handoff = raw.get("handoff")
        ticked = isinstance(handoff, dict) and handoff.get("kind") == attention_scan.DAILY_BRIEFING
        return None if ticked else Raised(owner, created, said)
    if kind == turn_source.RELAY:
        by_owner = turn_source.level(raw) == turn_source.LEVEL_OWNER
        return Raised(owner, created, said) if by_owner else Raised("relayed", created, own)
    return None


def rooms(state_dir: Path, project_id: str) -> tuple[str, frozenset] | None:
    """(the lead's topic, every room of the project) as ``projects/<id>.json`` names them; None without that record."""
    raw = read_json(Path(state_dir) / "projects" / f"{project_id}.json")
    if raw is None:
        return None
    lead = raw.get("lead_topic_id") if isinstance(raw.get("lead_topic_id"), str) else ""
    threads = raw.get("threads") if isinstance(raw.get("threads"), list) else []
    return lead, frozenset({lead, *(topic for topic in threads if isinstance(topic, str))} - {""})


def read_raised(state_dir: Path, since: float, places: tuple[str, frozenset], reads: Reads,
                index: dict | None) -> tuple:
    """(the ``Raised`` of the job records of the project's rooms changed since ``since``, what kept some from being read,
    in words). With jobs/.index a record the index says is of another topic is not opened."""
    lead, wanted = places
    folder = Path(state_dir) / "jobs"
    names, _, notes = job_names(folder, since, reads, index)
    entries = index.get("entries") if index else None
    if isinstance(entries, dict):
        def elsewhere(name):
            row = entries.get(name)
            topic = row[1].get("topic_id") if isinstance(row, list) and len(row) == 2 and isinstance(row[1], dict) else None
            return isinstance(topic, str) and topic not in wanted
        names = [name for name in names if not elsewhere(name)]
    bad = []

    def one(name):
        try:
            raw = json.loads((folder / name).read_bytes())
        except FileNotFoundError:  # Archived or replaced since it was listed.
            return None
        except (OSError, ValueError):
            bad.append(name)
            return None
        if not isinstance(raw, dict) or raw.get("topic_id") not in wanted:
            return None
        return raised_of(raw, lead)
    found = reads.run(names, one)
    return found, notes + ([f"{len(bad)} 份任务记录读不出"] if bad else [])


def days_of(first: dt.date, last: dt.date) -> list:
    return [(first + dt.timedelta(days=offset)).isoformat() for offset in range((last - first).days + 1)]


def briefing_counts(state_dir: Path, project_id: str, days: list) -> dict:
    """``picked``, ``offered`` and ``auto_fix`` of the 群日报 of ``days`` (YYYY-MM-DD): the cards sent for the project
    (``cards/<date>.json``), their ticked and listed keys; the 日报 of those days, the distinct keys of the bugs they fixed
    without asking. A file missing or of another shape counts nothing."""
    folder = Path(state_dir) / BRIEFINGS
    picked = offered = 0
    fixed = set()
    for day in days:
        card = read_json(folder / "cards" / f"{day}.json") or {}
        if card.get("project_id") == project_id and card.get("status") in SENT:
            keys = card.get("features") if isinstance(card.get("features"), list) else []
            ticked = card.get("picked") if isinstance(card.get("picked"), list) else []
            offered += len(keys)
            picked += len(ticked) if card["status"] == CONFIRMED else 0
        bugs = (read_json(folder / f"{day}.json") or {}).get("today_bugs")
        fixed |= {bug["key"] for bug in bugs if isinstance(bug, dict) and bug.get("auto_fix") is True
                  and isinstance(bug.get("key"), str)} if isinstance(bugs, list) else set()
    return {"picked": picked, "offered": offered, "auto_fix": len(fixed)}


def window(raised: list, lo: float, hi: float, counts: dict) -> dict:
    """One window's ledger: the owner's work by where he raised it, Covey's by how it came, ``share`` of Covey's."""
    seen = {(item.part, item.of): item for item in raised if lo <= item.at < hi}
    parts = {part: 0 for part in (*OWNER_PARTS, "relayed")}
    for part, _ in seen:
        parts[part] += 1
    owner = {part: parts[part] for part in OWNER_PARTS}
    covey = {"picked": counts["picked"], "auto_fix": counts["auto_fix"], "relayed": parts["relayed"]}
    mine, theirs = sum(owner.values()), sum(covey.values())
    return {"owner": {"total": mine, **owner}, "covey": {"total": theirs, **covey}, "offered": counts["offered"],
            "share": round(theirs / (mine + theirs), 4) if mine + theirs else None}


def part(state_dir: Path, project_id: str, now: float, reads: Reads, index: dict | None) -> dict:
    """The 自驱账 of ``project_id`` for the whole days before ``now``, JSON-ready: per window of WINDOWS its ``from``,
    ``to`` and ``window``'s counts; ``notes``, what kept some from being read. ``reads``: the scan's, with its time limit;
    ``index``: jobs/.index as the scan read it."""
    spans = attention_scan.windows(now)
    empty = {name: {"from": spans[name][0].isoformat(), "to": spans[name][1].isoformat(),
                    **window([], 0, 0, {"picked": 0, "offered": 0, "auto_fix": 0})} for name in WINDOWS}
    out = {"version": VERSION, "date": dt.datetime.fromtimestamp(now, ZONE).date().isoformat(),
           "project_known": False, "windows": empty, "notes": []}
    places = rooms(state_dir, project_id)
    if places is None:
        out["notes"].append("日报配置里的专项记录读不到，自驱账没有算")
        return out
    unread, failed = reads.unread, reads.failed
    raised, notes = read_raised(state_dir, attention_scan.midnight(spans["prev7"][0]), places, reads, index)
    if reads.unread - unread:
        notes.append(f"{reads.unread - unread} 份任务记录到读取时限还没读完，计数偏少")
    if reads.failed - failed:
        notes.append(f"{reads.failed - failed} 份任务记录读的时候出错（{reads.error}），没算进来")
    windows = {}
    for name in WINDOWS:
        first, last = spans[name]
        counts = briefing_counts(state_dir, project_id, days_of(first, last))
        windows[name] = {"from": first.isoformat(), "to": last.isoformat(),
                         **window(raised, attention_scan.midnight(first),
                                  attention_scan.midnight(last + dt.timedelta(days=1)), counts)}
    return {**out, "project_known": True, "windows": windows, "notes": notes}
