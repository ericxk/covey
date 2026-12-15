"""群日报's files under <state>/daily-briefings/ (docs/usage.md 群日报): what is read once at their edge and kept.

- ``config.json``, written by the owner (no file: no 群日报): ``chat_id``, the group the card goes to; ``project_id``, the project
  whose lead the picked features go to; ``cooldown_days`` (14), how long a feature skipped or picked stays off the candidates;
  ``max_bugs_per_day`` (5) and ``max_features_per_day`` (3, at most 3), how many of each a card lists; ``send_at`` ("10:00",
  Asia/Shanghai), when the day's card goes out (``config``).
- ``<YYYY-MM-DD>.json``: that day's 日报, written by the health scan (``parse``): ``date``; ``circuit_breaker``, ``true`` or
  ``{"tripped": true, "reason": "…"}`` when the automatic fixes are paused; ``yesterday``, what went live ([{kind: bug|feature,
  title, ref}]); ``today_bugs``, the hard bugs being fixed ([{slug, title, status}]); ``today_features``, the candidates the
  owner picks from ([{slug, title, why}]); ``fleet_note``, one optional line. Keys it does not name are left alone.
- ``cooldown.json``: ``{"version": 1, "items": {"<slug>": {"title", "status", "updated_at", "expires_at", "briefing_id"}}}``, a
  feature the owner skipped (``skipped``) or picked (``picked``) stays off the candidates until its ``expires_at`` (``cooling``).
  Read and written whole under its file lock, across processes (``cool_down``): the scan and the Bridge share it.
- ``cards/<YYYY-MM-DD>.json``: the card sent for that day and what came of it (app/panels/daily_briefing.py).

Standard library and core/ only.
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from pathlib import Path

from covey.core.locks import shared_file_lock
from covey.core.quiet_hours import ZONE
from covey.core.state import read_json, update_json

FOLDER = "daily-briefings"
VERSION = 1
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
MAX_FEATURES = 3  # What one card offers at most, whatever the config says.
TITLE_CHARS, NOTE_CHARS = 80, 160
SHIPPED_KINDS = ("bug", "feature")

# A card record's ``status``: PUBLISHING while it goes out; then OPEN (waits for the owner), NOTHING (no candidate to pick:
# nothing to wait for), NOT_SENT (surely not sent: tried again) or UNCERTAIN (may have gone: never sent again). OPEN ends
# CONFIRMED (the owner's click) or EXPIRED (no click by its ``deadline``: all skipped).
PUBLISHING, OPEN, NOTHING, NOT_SENT, UNCERTAIN, CONFIRMED, EXPIRED = (
    "publishing", "open", "nothing", "not_sent", "uncertain", "confirmed", "expired")
SKIPPED, PICKED = "skipped", "picked"  # A cooldown item's ``status``.


class Unusable(ValueError):
    """A config or a 日报 not of the shape above: what is wrong, in words the log and the command line print."""


@dataclass(frozen=True)
class Config:
    chat_id: str
    project_id: str
    cooldown_days: int = 14
    max_bugs_per_day: int = 5
    max_features_per_day: int = MAX_FEATURES
    send_at: int = 600  # Minutes after midnight, Asia/Shanghai.


@dataclass(frozen=True)
class Shipped:
    kind: str  # SHIPPED_KINDS
    title: str
    ref: str = ""  # A commit, an MR: what to look it up by.


@dataclass(frozen=True)
class Bug:
    slug: str
    title: str
    status: str = ""


@dataclass(frozen=True)
class Feature:
    slug: str
    title: str
    why: str = ""


@dataclass(frozen=True)
class Briefing:
    date: str
    tripped: bool  # The circuit breaker: the automatic fixes are paused.
    reason: str
    yesterday: tuple[Shipped, ...]
    bugs: tuple[Bug, ...]
    features: tuple[Feature, ...]
    fleet_note: str = ""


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
                  max_bugs_per_day=_count(data, "max_bugs_per_day", 5, 0, 20),
                  max_features_per_day=_count(data, "max_features_per_day", MAX_FEATURES, 0, MAX_FEATURES),
                  send_at=int(match.group(1)) * 60 + int(match.group(2)))


def _items(data, key):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise Unusable(f"日报的 {key} 要是对象的列表")
    return value


def _slug(value, where) -> str:
    if not isinstance(value, str) or SLUG.fullmatch(value) is None:
        raise Unusable(f"{where} 的 slug 要是 1 到 80 个字母、数字、点、横线或下划线，以字母或数字开头")
    return value


def parse(data) -> Briefing:
    """A 日报 as the health scan writes it (the module's docstring), checked once; Unusable when it is not of that shape:
    a slug twice among the candidates, too."""
    if not isinstance(data, dict):
        raise Unusable("日报要是一个 JSON 对象")
    date = data.get("date")
    if not isinstance(date, str) or DATE.fullmatch(date) is None:
        raise Unusable("日报的 date 要写成 YYYY-MM-DD")
    breaker = data.get("circuit_breaker", False)
    if isinstance(breaker, bool):
        tripped, reason = breaker, ""
    elif isinstance(breaker, dict) and isinstance(breaker.get("tripped", False), bool):
        tripped, reason = bool(breaker.get("tripped")), _text(breaker.get("reason"), "circuit_breaker.reason", NOTE_CHARS,
                                                              required=False)
    else:
        raise Unusable("日报的 circuit_breaker 要是 true/false，或 {\"tripped\": true, \"reason\": \"…\"}")
    yesterday = []
    for i, item in enumerate(_items(data, "yesterday")):
        if item.get("kind") not in SHIPPED_KINDS:
            raise Unusable(f"yesterday[{i}] 的 kind 要是 bug 或 feature")
        yesterday.append(Shipped(item["kind"], _text(item.get("title"), f"yesterday[{i}] 的 title", TITLE_CHARS),
                                 _text(item.get("ref"), f"yesterday[{i}] 的 ref", 40, required=False)))
    bugs = tuple(Bug(_slug(item.get("slug"), f"today_bugs[{i}]"), _text(item.get("title"), f"today_bugs[{i}] 的 title", TITLE_CHARS),
                     _text(item.get("status"), f"today_bugs[{i}] 的 status", 20, required=False))
                 for i, item in enumerate(_items(data, "today_bugs")))
    features = tuple(Feature(_slug(item.get("slug"), f"today_features[{i}]"),
                             _text(item.get("title"), f"today_features[{i}] 的 title", TITLE_CHARS),
                             _text(item.get("why"), f"today_features[{i}] 的 why", NOTE_CHARS, required=False))
                     for i, item in enumerate(_items(data, "today_features")))
    if len({feature.slug for feature in features}) != len(features):
        raise Unusable("today_features 里有重复的 slug")
    return Briefing(date=date, tripped=tripped, reason=reason, yesterday=tuple(yesterday), bugs=bugs, features=features,
                    fleet_note=_text(data.get("fleet_note"), "fleet_note", NOTE_CHARS, required=False))


def dump(briefing) -> dict:
    """``briefing`` in the shape ``parse`` reads: ``parse(dump(b)) == b``. What a card record keeps of its 日报."""
    return {"date": briefing.date, "circuit_breaker": {"tripped": briefing.tripped, "reason": briefing.reason},
            "yesterday": [{"kind": item.kind, "title": item.title, "ref": item.ref} for item in briefing.yesterday],
            "today_bugs": [{"slug": bug.slug, "title": bug.title, "status": bug.status} for bug in briefing.bugs],
            "today_features": [{"slug": item.slug, "title": item.title, "why": item.why} for item in briefing.features],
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


def cooling(state_dir, now) -> dict:
    """The cooldown ledger's items whose ``expires_at`` is still to come, by slug; {} without a ledger. Unusable when the
    ledger cannot be read or is of another shape: a card that cannot tell what cools offers nothing rather than all."""
    try:
        value = read_json(cooldown_path(state_dir))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Unusable(f"cooldown.json 读不了：{type(exc).__name__}") from exc
    if not isinstance(value, dict):
        raise Unusable("cooldown.json 要是一个 JSON 对象")
    items = _ledger(value)["items"]
    return {slug: item for slug, item in items.items()
            if isinstance(item, dict) and type(item.get("expires_at")) in (int, float) and item["expires_at"] > now}


def cool_down(state_dir, entries, *, briefing_id, now, days) -> None:
    """``entries`` ((Feature, status) pairs) written into the cooldown ledger, each until ``now`` + ``days`` days, in one
    write of the whole file under its lock (the scan writes it the same way). Unusable when the ledger there cannot be read
    or is of another shape: nothing is written then."""
    path = cooldown_path(state_dir)

    def change(value):
        ledger = _ledger(value)
        for feature, status in entries:
            ledger["items"][feature.slug] = {"title": feature.title, "status": status, "updated_at": now,
                                             "expires_at": now + days * 86400, "briefing_id": briefing_id}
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
    """The candidates of ``briefing`` a card lists: those not in ``cooled`` (``cooling``'s slugs), at most the config's
    ``max_features_per_day``, in the 日报's order."""
    fresh = [feature for feature in briefing.features if feature.slug not in cooled]
    limit = min(config.max_features_per_day, MAX_FEATURES)
    return Offer(tuple(fresh[:limit]), len(briefing.features) - len(fresh), max(0, len(fresh) - limit))
