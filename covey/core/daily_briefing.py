"""群日报's files under <state>/daily-briefings/ (docs/usage.md 群日报): what is read once at their edge and kept.

The daily health scan writes the day's 日报 and reads the cooldown ledger; the Bridge reads the 日报 and
writes the ledger. Both read the two files by this one contract:

- ``config.json``, written by the owner (no file: no 群日报): ``chat_id``, the group the card goes to; ``project_id``, the project
  whose lead the picked features go to; ``cooldown_days`` (14), how long a feature skipped or approved stays off the
  candidates; ``max_bugs_per_day`` (2) and ``max_features_per_day`` (3, at most 3), how many of each a card lists;
  ``send_at`` ("10:00", Asia/Shanghai), when the day's card goes out (``config``).
- ``<YYYY-MM-DD>.json``: that day's 日报 (``parse``): ``date``; ``circuit_breaker`` ``{"paused": bool, "reasons": [str]}``,
  the automatic fixes paused and why, no other key; ``yesterday``, what went live ([{kind: bug|feature, title, ref}]);
  ``today_bugs``, the scan's bug candidates ([{key, title, auto_fix, hard, why_not, status}]: the card lists those with
  ``auto_fix`` as the hard bugs being fixed) and ``today_bugs_more``, how many more it left out; ``today_features``, the
  candidates the owner picks from ([{key, title, why}]); ``fleet_note``, one optional line. Other keys (the scan's
  ``previous_outcomes``, ``cooled``, ``health``) are the scan's own and left alone.
- ``cooldown.json``: ``{"version": 1, "items": {"<key>": {"title", "status", "updated_at", "expires_at", "briefing_id"}}}``,
  a proposal the owner skipped (``skipped``) or approved (``approved``) stays off the candidates until its ``expires_at``,
  matched by its key or its title's ``fingerprint`` (``cooling``). Times are written ISO 8601 with the +08:00 offset and
  read as such or as epoch seconds. Read and written whole under its file lock, across processes (``cool_down``).
- ``cards/<YYYY-MM-DD>.json``: the card sent for that day and what came of it (app/panels/daily_briefing.py).

Standard library and core/ only.
"""
from __future__ import annotations

import datetime
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from covey.core.locks import shared_file_lock
from covey.core.quiet_hours import ZONE
from covey.core.state import read_json, update_json

FOLDER = "daily-briefings"
VERSION = 1
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
MAX_FEATURES = 3  # What one card offers at most, whatever the config says.
TITLE_CHARS, NOTE_CHARS = 80, 160
SHIPPED_KINDS = ("bug", "feature")
BREAKER_KEYS = {"paused", "reasons"}

# A card record's ``status``: PUBLISHING while it goes out; then OPEN (waits for the owner), NOTHING (no candidate to pick:
# nothing to wait for), NOT_SENT (surely not sent: tried again) or UNCERTAIN (may have gone: never sent again). OPEN ends
# CONFIRMED (the owner's click) or EXPIRED (no click by its ``deadline``: all skipped).
PUBLISHING, OPEN, NOTHING, NOT_SENT, UNCERTAIN, CONFIRMED, EXPIRED = (
    "publishing", "open", "nothing", "not_sent", "uncertain", "confirmed", "expired")
SKIPPED, APPROVED = "skipped", "approved"  # A cooldown item's ``status``, the scan's words for them too.


class Unusable(ValueError):
    """A config or a 日报 not of the shape above: what is wrong, in words the log and the command line print."""


@dataclass(frozen=True)
class Config:
    chat_id: str
    project_id: str
    cooldown_days: int = 14
    max_bugs_per_day: int = 2  # The scan fixes at most two hard bugs a day without asking: a card lists as many.
    max_features_per_day: int = MAX_FEATURES
    send_at: int = 600  # Minutes after midnight, Asia/Shanghai.


@dataclass(frozen=True)
class Shipped:
    kind: str  # SHIPPED_KINDS
    title: str
    ref: str = ""  # A commit, an MR: what to look it up by.


@dataclass(frozen=True)
class Bug:
    """One of the scan's bug candidates. ``auto_fix``: it is fixed today without asking (a hard bug, none while the
    circuit breaker is open); ``why_not`` says why not when it is not; ``status``, a word on how far the fix is."""
    key: str
    title: str
    auto_fix: bool
    hard: bool = False
    why_not: str = ""
    status: str = ""


@dataclass(frozen=True)
class Feature:
    key: str
    title: str
    why: str = ""


@dataclass(frozen=True)
class Briefing:
    date: str
    paused: bool  # The circuit breaker: the automatic fixes are paused.
    reasons: tuple[str, ...]
    yesterday: tuple[Shipped, ...]
    bugs: tuple[Bug, ...]
    features: tuple[Feature, ...]
    bugs_more: int = 0  # Candidates the scan found and left out of ``bugs``.
    fleet_note: str = ""

    @property
    def fixing(self) -> tuple[Bug, ...]:
        """The hard bugs being fixed today: what the card lists under 今天在修的硬 bug."""
        return tuple(bug for bug in self.bugs if bug.auto_fix)


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def briefing_path(state_dir, date) -> Path:
    return folder(state_dir) / f"{date}.json"


def card_path(state_dir, date) -> Path:
    return folder(state_dir) / "cards" / f"{date}.json"


def cooldown_path(state_dir) -> Path:
    return folder(state_dir) / "cooldown.json"


def today(now) -> str:
    return datetime.datetime.fromtimestamp(now, ZONE).strftime("%Y-%m-%d")


def at_minute(date, minute) -> float:
    """``date`` (YYYY-MM-DD) at ``minute`` after its midnight, Asia/Shanghai, in epoch seconds."""
    day = datetime.date.fromisoformat(date)
    return datetime.datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=ZONE).timestamp()


def deadline(config, date) -> float:
    """When a card of ``date`` left unanswered counts as all skipped: the next day's ``send_at``."""
    following = (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat()
    return at_minute(following, config.send_at)


def iso(seconds) -> str:
    """``seconds`` as the cooldown ledger writes a time: ISO 8601 in Asia/Shanghai, ``2026-12-16T10:05:00+08:00``."""
    return datetime.datetime.fromtimestamp(seconds, ZONE).isoformat(timespec="seconds")


def epoch(value) -> float | None:
    """A ledger's time as epoch seconds: an ISO 8601 time (``Z`` or an offset; none is Asia/Shanghai) or a number. None
    for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    try:
        at = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=ZONE)).timestamp()


def fingerprint(title) -> str:
    """The same 12 characters for two titles of one thing, as the scan computes them: Unicode-folded, lower case, only
    the letters kept (a count or a date in a title changes from day to day). '' for a title with no letter, which matches
    nothing."""
    kept = "".join(ch for ch in unicodedata.normalize("NFKC", str(title or "")).lower() if ch.isalpha())
    return hashlib.sha1(kept.encode()).hexdigest()[:12] if kept else ""


def _text(value, where, limit, *, required=True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise Unusable(f"{where} 要是{'非空' if required else ''}字符串")
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _count(data, key, default, low, high) -> int:
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise Unusable(f"config.json 的 {key} 要是 {low} 到 {high} 之间的整数")
    return value


def _flag(value, where, required=True) -> bool:
    if value is None and not required:
        return False
    if not isinstance(value, bool):
        raise Unusable(f"{where} 要是 true 或 false")
    return value


def config(state_dir) -> Config | None:
    """config.json as a Config; None when there is no such file (群日报 is off). Unusable when it cannot be read or is not
    of the shape the module's docstring says."""
    path = folder(state_dir) / "config.json"
    try:
        data = read_json(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Unusable(f"config.json 读不了：{type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise Unusable("config.json 要是一个 JSON 对象")
    match = TIME.fullmatch(str(data.get("send_at", "10:00")))
    if match is None:
        raise Unusable("config.json 的 send_at 要写成 HH:MM")
    return Config(chat_id=_text(data.get("chat_id"), "config.json 的 chat_id", 128),
                  project_id=_text(data.get("project_id"), "config.json 的 project_id", 128),
                  cooldown_days=_count(data, "cooldown_days", 14, 1, 365),
                  max_bugs_per_day=_count(data, "max_bugs_per_day", 2, 0, 20),
                  max_features_per_day=_count(data, "max_features_per_day", MAX_FEATURES, 0, MAX_FEATURES),
                  send_at=int(match.group(1)) * 60 + int(match.group(2)))


def _items(data, key, words):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise Unusable(f"日报的 {key} 要是{words}（对象的列表）")
    return value


def _key(value, where) -> str:
    if not isinstance(value, str) or KEY.fullmatch(value) is None:
        raise Unusable(f"{where} 的 key 要是 1 到 80 个字母、数字、点、横线或下划线，以字母或数字开头")
    return value


def _breaker(value) -> tuple[bool, tuple[str, ...]]:
    """``circuit_breaker`` as (paused, reasons): ``{"paused": bool, "reasons": [str]}`` and nothing else, so a key the
    two sides spell differently fails here instead of reading as not paused."""
    if not isinstance(value, dict) or set(value) - BREAKER_KEYS or "paused" not in value:
        raise Unusable('日报的 circuit_breaker 要是 {"paused": true/false, "reasons": ["…"]}，不带别的键')
    reasons = value.get("reasons", [])
    if not isinstance(reasons, list):
        raise Unusable("circuit_breaker.reasons 要是字符串的列表")
    return (_flag(value["paused"], "circuit_breaker.paused"),
            tuple(_text(reason, f"circuit_breaker.reasons[{i}]", NOTE_CHARS) for i, reason in enumerate(reasons)))


def parse(data) -> Briefing:
    """A 日报 as the health scan writes it (the module's docstring), checked once; Unusable when it is not of that shape:
    a key twice among the candidates, too."""
    if not isinstance(data, dict):
        raise Unusable("日报要是一个 JSON 对象")
    if data.get("version", VERSION) != VERSION:
        raise Unusable(f"日报的 version 是 {data.get('version')!r}，这里只认 {VERSION}")
    date = data.get("date")
    if not isinstance(date, str) or DATE.fullmatch(date) is None:
        raise Unusable("日报的 date 要写成 YYYY-MM-DD")
    paused, reasons = _breaker(data.get("circuit_breaker"))
    yesterday = []
    for i, item in enumerate(_items(data, "yesterday", "昨天上线的列表 [{kind, title, ref}]")):
        if item.get("kind") not in SHIPPED_KINDS:
            raise Unusable(f"yesterday[{i}] 的 kind 要是 bug 或 feature")
        yesterday.append(Shipped(item["kind"], _text(item.get("title"), f"yesterday[{i}] 的 title", TITLE_CHARS),
                                 _text(item.get("ref"), f"yesterday[{i}] 的 ref", 40, required=False)))
    bugs = tuple(Bug(key=_key(item.get("key"), f"today_bugs[{i}]"),
                     title=_text(item.get("title"), f"today_bugs[{i}] 的 title", TITLE_CHARS),
                     auto_fix=_flag(item.get("auto_fix"), f"today_bugs[{i}] 的 auto_fix"),
                     hard=_flag(item.get("hard"), f"today_bugs[{i}] 的 hard", required=False),
                     why_not=_text(item.get("why_not"), f"today_bugs[{i}] 的 why_not", NOTE_CHARS, required=False),
                     status=_text(item.get("status"), f"today_bugs[{i}] 的 status", 20, required=False))
                 for i, item in enumerate(_items(data, "today_bugs", "巡检的 bug 候选 [{key, title, auto_fix, …}]")))
    more = data.get("today_bugs_more", 0)
    if type(more) is not int or more < 0:
        raise Unusable("日报的 today_bugs_more 要是不小于 0 的整数")
    features = tuple(Feature(_key(item.get("key"), f"today_features[{i}]"),
                             _text(item.get("title"), f"today_features[{i}] 的 title", TITLE_CHARS),
                             _text(item.get("why"), f"today_features[{i}] 的 why", NOTE_CHARS, required=False))
                     for i, item in enumerate(_items(data, "today_features", "待选的 feature [{key, title, why}]")))
    if len({feature.key for feature in features}) != len(features):
        raise Unusable("today_features 里有重复的 key")
    return Briefing(date=date, paused=paused, reasons=reasons, yesterday=tuple(yesterday), bugs=bugs, features=features,
                    bugs_more=more, fleet_note=_text(data.get("fleet_note"), "fleet_note", NOTE_CHARS, required=False))


def dump(briefing) -> dict:
    """``briefing`` in the shape ``parse`` reads: ``parse(dump(b)) == b``. What a card record keeps of its 日报."""
    return {"version": VERSION, "date": briefing.date,
            "circuit_breaker": {"paused": briefing.paused, "reasons": list(briefing.reasons)},
            "yesterday": [{"kind": item.kind, "title": item.title, "ref": item.ref} for item in briefing.yesterday],
            "today_bugs": [{"key": bug.key, "title": bug.title, "auto_fix": bug.auto_fix, "hard": bug.hard,
                            "why_not": bug.why_not, "status": bug.status} for bug in briefing.bugs],
            "today_bugs_more": briefing.bugs_more,
            "today_features": [{"key": item.key, "title": item.title, "why": item.why} for item in briefing.features],
            "fleet_note": briefing.fleet_note}


def read_briefing(path) -> Briefing:
    """The 日报 in ``path``; FileNotFoundError when there is none, Unusable when it cannot be read or parsed."""
    try:
        data = read_json(Path(path))
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as exc:
        raise Unusable(f"{Path(path).name} 读不了：{type(exc).__name__}") from exc
    return parse(data)


def _ledger(value) -> dict:
    """The cooldown ledger as read for a write: {} for a new one; Unusable for one of another version or shape."""
    if not value:
        return {"version": VERSION, "items": {}}
    if value.get("version") != VERSION or not isinstance(value.get("items"), dict):
        raise Unusable(f"cooldown.json 不是 version {VERSION} 的格式")
    return value


@dataclass(frozen=True)
class Cooled:
    """What the cooldown ledger keeps off the candidates now: the ``keys`` and title ``prints`` (``fingerprint``) of its
    items still cooling; ``unread``, how many items it has whose status or ``expires_at`` cannot be read."""
    keys: frozenset = frozenset()
    prints: frozenset = frozenset()
    unread: int = 0

    def holds(self, feature) -> bool:
        print_ = fingerprint(feature.title)
        return feature.key in self.keys or bool(print_ and print_ in self.prints)


def cooling(state_dir, now) -> Cooled:
    """The cooldown ledger's items whose ``expires_at`` is still to come; an empty Cooled without a ledger. Unusable when
    the ledger cannot be read or is of another shape: a card that cannot tell what cools offers nothing rather than all."""
    try:
        value = read_json(cooldown_path(state_dir))
    except FileNotFoundError:
        return Cooled()
    except (OSError, ValueError) as exc:
        raise Unusable(f"cooldown.json 读不了：{type(exc).__name__}") from exc
    if not isinstance(value, dict):
        raise Unusable("cooldown.json 要是一个 JSON 对象")
    keys, prints, unread = set(), set(), 0
    for key, item in _ledger(value)["items"].items():
        until = epoch(item.get("expires_at")) if isinstance(item, dict) else None
        if until is None or item.get("status") not in (SKIPPED, APPROVED):
            unread += 1
        elif until > now:
            keys.add(key)
            prints.add(fingerprint(item.get("title")))
    prints.discard("")
    return Cooled(frozenset(keys), frozenset(prints), unread)


def cool_down(state_dir, entries, *, briefing_id, now, days) -> None:
    """``entries`` ((Feature, status) pairs) written into the cooldown ledger, each until ``now`` + ``days`` days, in one
    write of the whole file under its lock. Unusable when the ledger there cannot be read or is of another shape: nothing
    is written then."""
    path = cooldown_path(state_dir)

    def change(value):
        ledger = _ledger(value)
        for feature, status in entries:
            ledger["items"][feature.key] = {"title": feature.title, "status": status, "updated_at": iso(now),
                                            "expires_at": iso(now + days * 86400), "briefing_id": briefing_id}
        return ledger

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with shared_file_lock(path):
            update_json(path, change, ensure_ascii=False, indent=2)
    except OSError as exc:  # state.Unreadable too: a ledger there that cannot be read is not written over.
        raise Unusable(f"cooldown.json 写不了：{exc}") from exc


@dataclass(frozen=True)
class Offer:
    """What a card offers of a 日报's candidates: ``features``; left out, ``cooling`` in their cooldown and ``beyond`` over
    the day's limit."""
    features: tuple[Feature, ...]
    cooling: int
    beyond: int


def offer(briefing, config, cooled) -> Offer:
    """The candidates of ``briefing`` a card lists: those ``cooled`` (``cooling``) does not hold, at most the config's
    ``max_features_per_day``, in the 日报's order."""
    fresh = [feature for feature in briefing.features if not cooled.holds(feature)]
    limit = min(config.max_features_per_day, MAX_FEATURES)
    return Offer(tuple(fresh[:limit]), len(briefing.features) - len(fresh), max(0, len(fresh) - limit))
