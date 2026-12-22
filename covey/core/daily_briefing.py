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
  candidates the owner picks from ([{key, title, why, plan_url}]: ``plan_url``, optional, the https link of the plan
  drafted for it, linked under it on the card and handed to the lead with it); ``fleet_note``, one optional line;
  ``attention``, optional 人参与率 summary (``scope`` "all"|"local", ``yesterday``, ``last7``, ``prev7``, ``daily`` <= 7,
  ``top_sources`` <= 3, ``members``, ``idle_members``, ``group``, ``missing_machines``, ``notes``); ``self_drive``,
  optional Covey 自驱账 of the config's project (``last7`` and ``prev7``, each ``{"owner": {total, lead, topics},
  "covey": {total, picked, auto_fix, relayed}, "offered", "share"}``, and ``notes``: core/self_drive.py); ``repeats``,
  optional 返工与重跑 of that project (``days``, ``rework`` {returns, missing, corrected, top <= 3 [{reason, times}]},
  ``flaky`` [{module, times, topics}], ``notes``: core/repeat_scan.py); ``ui_patrol``, optional, that day's UI 巡检 (``date``, ``at`` HH:MM, ``checked``, ``pages``, ``sizes``, ``hard_total``, ``hard`` <= 5
  [{key, title}], ``candidates``, ``shots``, ``notes``: scripts/daily_ui_patrol.py). Other keys (the scan's
  ``previous_outcomes``, ``cooled``, ``attention_candidates``, ``ui_candidates``, ``health``) are the scan's own and
  left alone.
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
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from covey.core import rework, state_adapter
from covey.core.locks import shared_file_lock
from covey.core.quiet_hours import ZONE
from covey.core.state import read_json, update_json

FOLDER = "daily-briefings"
VERSION = 1
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
MAX_FEATURES = 3  # What one card offers at most, whatever the config says.
TITLE_CHARS, NOTE_CHARS, NAME_CHARS = 80, 160, 40
SHIPPED_KINDS = ("bug", "feature")
BREAKER_KEYS = {"paused", "reasons"}
SCOPE_ALL, SCOPE_LOCAL = "all", "local"
ATTENTION_SCOPES = (SCOPE_ALL, SCOPE_LOCAL)
MAX_DAILY, MAX_TOP_SOURCES = 7, 3
MAX_REASONS = 3  # Of 返工与重跑: the reasons a 日报 names.
TEST_MODULE = re.compile(r"test_[A-Za-z0-9_]+")
TOPIC_NUMBER = re.compile(r"T\d+")
MAX_UI_HARD, MAX_UI_SIZES, MAX_UI_NOTES = 5, 6, 3
UI_SIZE = re.compile(r"\d{3,4}x\d{3,4}")
UI_AT = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
UI_SHOTS = re.compile(r"ui-patrol/\d{4}-\d{2}-\d{2}")  # Under the state directory's daily-briefings/: no other path.
DRIVE_WINDOWS = ("last7", "prev7")
# A plan's link goes onto the card inside a Markdown link and to the lead as words, so it is taken only as an https URL
# of a host name (no user info, no port) and the characters a cloud document's link uses: nothing in it can close the
# link, open a tag, spell an entity (no ';') or break the line.
URL_CHARS = 512
HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
PLAN_URL = re.compile(rf"https://{HOST_LABEL}(?:\.{HOST_LABEL})+(?:[/?#][A-Za-z0-9._~:/?#&=+%,-]*)?")
BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")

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
    plan_url: str = ""  # The plan drafted for it, for the owner to read before picking it: '' when there is none.


@dataclass(frozen=True)
class AttentionWindow:
    """One window's 人参与率 counts and shares (0..1, or None when ``active`` is 0); ``date`` is set on ``yesterday``."""
    active: int
    touched: int
    share: float | None = None
    strict_touched: int = 0
    strict_share: float | None = None
    date: str = ""


@dataclass(frozen=True)
class AttentionDay:
    """One day's 人参与率 in ``attention.daily``."""
    date: str
    active: int
    touched: int
    share: float | None = None


@dataclass(frozen=True)
class AttentionSource:
    """One interruption source in ``attention.top_sources``."""
    key: str
    label: str
    events: int
    topics: int


@dataclass(frozen=True)
class AttentionMember:
    """One colleague's 7-day and yesterday 人参与率 in ``attention.members``."""
    name: str
    active: int
    touched: int
    share: float | None = None
    prev_share: float | None = None
    strict_share: float | None = None
    yesterday_active: int = 0
    yesterday_touched: int = 0
    yesterday_share: float | None = None


@dataclass(frozen=True)
class Attention:
    """Optional 人参与率 summary attached to a 日报."""
    scope: str  # ATTENTION_SCOPES
    yesterday: AttentionWindow
    last7: AttentionWindow
    prev7: AttentionWindow
    daily: tuple[AttentionDay, ...] = ()
    top_sources: tuple[AttentionSource, ...] = ()
    members: tuple[AttentionMember, ...] = ()
    idle_members: tuple[str, ...] = ()
    group: AttentionWindow = AttentionWindow(0, 0)
    missing_machines: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class DriveWindow:
    """One window of the Covey 自驱账: the work the owner raised himself (``owner``: to the lead, ``lead``; in its topics,
    ``topics``) against what Covey found and pushed on its own (``covey``: the 日报 candidates he ticked, ``picked``; the
    hard bugs put on fixing without asking, ``auto_fix``; what the butler handed over on its own, ``relayed``);
    ``offered``, the candidates the cards listed; ``share``, covey / (owner + covey), None when both are 0."""
    owner: int
    lead: int
    topics: int
    covey: int
    picked: int
    auto_fix: int
    relayed: int
    offered: int = 0
    share: float | None = None


@dataclass(frozen=True)
class SelfDrive:
    """Optional Covey 自驱账 of the config's project attached to a 日报."""
    last7: DriveWindow
    prev7: DriveWindow
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FlakyModule:
    """A test module that passed only when run again: how often, and the topics whose batches it happened in."""
    module: str
    times: int
    topics: tuple[str, ...] = ()


@dataclass(frozen=True)
class Repeats:
    """Optional 返工与重跑 of the config's project over ``days``: how often its work was returned, the reasons most often
    named (``top``), how many returns named none, how many problems the owner named himself (``corrected``), and the
    test modules retried too often. Reasons, counts and names alone: the card goes to a group."""
    days: int
    returns: int
    missing: int
    corrected: int
    top: tuple[tuple[str, int], ...] = ()
    flaky: tuple[FlakyModule, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class UiDefect:
    key: str
    title: str


@dataclass(frozen=True)
class UiPatrol:
    """Optional UI 巡检 of the 日报's day: when it ran (``at``, HH:MM or ''), how many pages it opened (``checked``) of how
    many scenes (``pages``) at which ``sizes``; its hard defects (``hard_total``, the first ``hard``), how many
    candidates it proposed, where its screenshots are under daily-briefings/ (``shots``, '' for none) and its notes."""
    date: str
    checked: int
    pages: int
    sizes: tuple[str, ...]
    hard_total: int
    hard: tuple[UiDefect, ...] = ()
    candidates: int = 0
    at: str = ""
    shots: str = ""
    notes: tuple[str, ...] = ()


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
    attention: Attention | None = None
    self_drive: SelfDrive | None = None
    repeats: Repeats | None = None
    ui_patrol: UiPatrol | None = None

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


def _plan_url(value, where) -> str:
    """An optional plan link: '' when absent or empty, else the URL as PLAN_URL takes it (outer blanks dropped)."""
    if value is None or value == "":
        return ""
    url = value.strip() if isinstance(value, str) else ""
    if len(url) > URL_CHARS or PLAN_URL.fullmatch(url) is None or BAD_ESCAPE.search(url):
        raise Unusable(f"{where} 要是 https:// 开头、不超过 {URL_CHARS} 个字符的网址：域名后面只用字母、数字和 "
                       "- . _ ~ : / ? # & = + % , 这些字符，不带账号、端口、空格、括号、尖括号或引号")
    return url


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


def _date(value, where) -> str:
    if not isinstance(value, str) or DATE.fullmatch(value) is None:
        raise Unusable(f"{where} 要写成 YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise Unusable(f"{where} 不是有效日期") from exc
    return value


def _nonneg(value, where) -> int:
    if type(value) is not int or value < 0:
        raise Unusable(f"{where} 要是不小于 0 的整数")
    return value


def _ratio(value, where) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise Unusable(f"{where} 要是 0 到 1 之间的数或 null")
    return float(value)


def _records(data, key, where, limit=None) -> list:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise Unusable(f"{where} 要是对象的列表")
    if limit is not None and len(value) > limit:
        raise Unusable(f"{where} 最多 {limit} 项")
    return value


def _strings(data, key, where, limit) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise Unusable(f"{where} 要是字符串的列表")
    return tuple(_text(item, f"{where}[{i}]", limit) for i, item in enumerate(value))


def _window(value, where, dated=False) -> AttentionWindow:
    if not isinstance(value, dict):
        raise Unusable(f"{where} 要是一个 JSON 对象")
    date = _date(value.get("date"), f"{where}.date") if dated else ""
    active = _nonneg(value.get("active"), f"{where}.active")
    touched = _nonneg(value.get("touched"), f"{where}.touched")
    strict_touched = _nonneg(value.get("strict_touched", 0), f"{where}.strict_touched")
    if touched > active:
        raise Unusable(f"{where}.touched 不能大于 active")
    if strict_touched > touched:
        raise Unusable(f"{where}.strict_touched 不能大于 touched")
    share = _ratio(value.get("share"), f"{where}.share")
    strict_share = _ratio(value.get("strict_share"), f"{where}.strict_share")
    if active == 0 and (share is not None or strict_share is not None):
        raise Unusable(f"{where} 没有任务时 share 和 strict_share 要为 null")
    return AttentionWindow(active=active, touched=touched, share=share,
                           strict_touched=strict_touched, strict_share=strict_share, date=date)


def _attention(value) -> Attention | None:
    """Optional ``attention`` section of a 日报, checked once at the edge; None when absent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise Unusable("日报的 attention 要是一个 JSON 对象")
    scope = value.get("scope")
    if scope not in ATTENTION_SCOPES:
        raise Unusable("attention.scope 要是 all 或 local")
    yesterday = _window(value.get("yesterday"), "attention.yesterday", dated=True)
    last7 = _window(value.get("last7"), "attention.last7")
    prev7 = _window(value.get("prev7"), "attention.prev7")
    daily = []
    for i, item in enumerate(_records(value, "daily", "attention.daily", MAX_DAILY)):
        where = f"attention.daily[{i}]"
        active = _nonneg(item.get("active"), f"{where}.active")
        touched = _nonneg(item.get("touched"), f"{where}.touched")
        if touched > active:
            raise Unusable(f"{where}.touched 不能大于 active")
        share = _ratio(item.get("share"), f"{where}.share")
        if active == 0 and share is not None:
            raise Unusable(f"{where} 没有任务时 share 要为 null")
        daily.append(AttentionDay(date=_date(item.get("date"), f"{where}.date"), active=active, touched=touched, share=share))
    top_sources = tuple(
        AttentionSource(key=_key(item.get("key"), f"attention.top_sources[{i}]"),
                        label=_text(item.get("label"), f"attention.top_sources[{i}].label", NAME_CHARS),
                        events=_nonneg(item.get("events"), f"attention.top_sources[{i}].events"),
                        topics=_nonneg(item.get("topics"), f"attention.top_sources[{i}].topics"))
        for i, item in enumerate(_records(value, "top_sources", "attention.top_sources", MAX_TOP_SOURCES)))
    members = []
    for i, item in enumerate(_records(value, "members", "attention.members")):
        where = f"attention.members[{i}]"
        active = _nonneg(item.get("active"), f"{where}.active")
        touched = _nonneg(item.get("touched"), f"{where}.touched")
        if touched > active:
            raise Unusable(f"{where}.touched 不能大于 active")
        share = _ratio(item.get("share"), f"{where}.share")
        strict_share = _ratio(item.get("strict_share"), f"{where}.strict_share")
        if active == 0 and (share is not None or strict_share is not None):
            raise Unusable(f"{where} 没有任务时 share 和 strict_share 要为 null")
        y_active = _nonneg(item.get("yesterday_active", 0), f"{where}.yesterday_active")
        y_touched = _nonneg(item.get("yesterday_touched", 0), f"{where}.yesterday_touched")
        if y_touched > y_active:
            raise Unusable(f"{where}.yesterday_touched 不能大于 yesterday_active")
        y_share = _ratio(item.get("yesterday_share"), f"{where}.yesterday_share")
        if y_active == 0 and y_share is not None:
            raise Unusable(f"{where} 昨日没有任务时 yesterday_share 要为 null")
        members.append(AttentionMember(
            name=_text(item.get("name"), f"{where}.name", NAME_CHARS),
            active=active, touched=touched, share=share,
            prev_share=_ratio(item.get("prev_share"), f"{where}.prev_share"),
            strict_share=strict_share,
            yesterday_active=y_active, yesterday_touched=y_touched, yesterday_share=y_share))
    group_raw = value.get("group")
    group = AttentionWindow(0, 0) if group_raw is None else _window(group_raw, "attention.group")
    return Attention(
        scope=scope, yesterday=yesterday, last7=last7, prev7=prev7,
        daily=tuple(daily), top_sources=top_sources, members=tuple(members),
        idle_members=_strings(value, "idle_members", "attention.idle_members", NAME_CHARS),
        group=group,
        missing_machines=_strings(value, "missing_machines", "attention.missing_machines", NAME_CHARS),
        notes=_strings(value, "notes", "attention.notes", NOTE_CHARS))


def _drive_window(value, where) -> DriveWindow:
    if not isinstance(value, dict):
        raise Unusable(f"{where} 要是一个 JSON 对象")
    owner, covey = value.get("owner"), value.get("covey")
    if not isinstance(owner, dict) or not isinstance(covey, dict):
        raise Unusable(f"{where}.owner 和 {where}.covey 要是 JSON 对象")
    window = DriveWindow(
        owner=_nonneg(owner.get("total"), f"{where}.owner.total"), lead=_nonneg(owner.get("lead"), f"{where}.owner.lead"),
        topics=_nonneg(owner.get("topics"), f"{where}.owner.topics"),
        covey=_nonneg(covey.get("total"), f"{where}.covey.total"),
        picked=_nonneg(covey.get("picked"), f"{where}.covey.picked"),
        auto_fix=_nonneg(covey.get("auto_fix"), f"{where}.covey.auto_fix"),
        relayed=_nonneg(covey.get("relayed"), f"{where}.covey.relayed"),
        offered=_nonneg(value.get("offered", 0), f"{where}.offered"), share=_ratio(value.get("share"), f"{where}.share"))
    if window.owner != window.lead + window.topics or window.covey != window.picked + window.auto_fix + window.relayed:
        raise Unusable(f"{where} 的 total 要等于各项之和")
    if (window.share is None) != (window.owner + window.covey == 0):
        raise Unusable(f"{where}.share 只在两边都是 0 时为 null")
    return window


def _self_drive(value) -> SelfDrive | None:
    """Optional ``self_drive`` section of a 日报, checked once at the edge; None when absent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise Unusable("日报的 self_drive 要是一个 JSON 对象")
    return SelfDrive(last7=_drive_window(value.get("last7"), "self_drive.last7"),
                     prev7=_drive_window(value.get("prev7"), "self_drive.prev7"),
                     notes=_strings(value, "notes", "self_drive.notes", NOTE_CHARS))


def _repeats(value) -> Repeats | None:
    """Optional ``repeats`` section of a 日报, checked once at the edge; None when absent."""
    if value is None:
        return None
    work = value.get("rework") if isinstance(value, dict) else None
    if not isinstance(work, dict):
        raise Unusable("日报的 repeats 和它的 rework 要是 JSON 对象")
    top = tuple((_text(item.get("reason"), f"repeats.rework.top[{i}].reason", 20),
                 _nonneg(item.get("times"), f"repeats.rework.top[{i}].times"))
                for i, item in enumerate(_records(work, "top", "repeats.rework.top", MAX_REASONS)))
    if not all(reason in rework.REASONS for reason, _ in top):  # The card goes to a group: no words but the list's.
        raise Unusable("repeats.rework.top 的 reason 只能是返工记录定好的那几类")
    flaky = []
    for i, item in enumerate(_items(value, "flaky", "重跑才过的测试模块 [{module, times, topics}]")):
        topics = _strings(item, "topics", f"repeats.flaky[{i}].topics", 12)
        module = _text(item.get("module"), f"repeats.flaky[{i}].module", TITLE_CHARS)
        if TEST_MODULE.fullmatch(module) is None or not all(TOPIC_NUMBER.fullmatch(topic) for topic in topics):
            raise Unusable(f"repeats.flaky[{i}] 的 module 要是测试模块名，topics 要是话题号")
        flaky.append(FlakyModule(module, _nonneg(item.get("times"), f"repeats.flaky[{i}].times"), topics))
    return Repeats(days=_nonneg(value.get("days"), "repeats.days"),
                   returns=_nonneg(work.get("returns"), "repeats.rework.returns"),
                   missing=_nonneg(work.get("missing"), "repeats.rework.missing"),
                   corrected=_nonneg(work.get("corrected"), "repeats.rework.corrected"),
                   top=top, flaky=tuple(flaky), notes=_strings(value, "notes", "repeats.notes", NOTE_CHARS))


def _dump_repeats(repeats: Repeats) -> dict:
    return {"days": repeats.days,
            "rework": {"returns": repeats.returns, "missing": repeats.missing, "corrected": repeats.corrected,
                       "top": [{"reason": reason, "times": times} for reason, times in repeats.top]},
            "flaky": [{"module": item.module, "times": item.times, "topics": list(item.topics)} for item in repeats.flaky],
            "notes": list(repeats.notes)}


def _ui_patrol(value) -> UiPatrol | None:
    """Optional ``ui_patrol`` section of a 日报, checked once at the edge; None when absent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise Unusable("日报的 ui_patrol 要是一个 JSON 对象")
    sizes = _strings(value, "sizes", "ui_patrol.sizes", 9)
    if len(sizes) > MAX_UI_SIZES or not all(UI_SIZE.fullmatch(size) for size in sizes):
        raise Unusable(f"ui_patrol.sizes 最多 {MAX_UI_SIZES} 项，每项写成 1440x900")
    hard = tuple(UiDefect(key=_key(item.get("key"), f"ui_patrol.hard[{i}]"),
                          title=_text(item.get("title"), f"ui_patrol.hard[{i}].title", TITLE_CHARS))
                 for i, item in enumerate(_records(value, "hard", "ui_patrol.hard", MAX_UI_HARD)))
    total = _nonneg(value.get("hard_total"), "ui_patrol.hard_total")
    if total < len(hard):
        raise Unusable("ui_patrol.hard_total 不能少于 hard 的项数")
    at = _text(value.get("at"), "ui_patrol.at", 5, required=False)
    shots = _text(value.get("shots"), "ui_patrol.shots", 40, required=False)
    if at and UI_AT.fullmatch(at) is None:
        raise Unusable("ui_patrol.at 要写成 HH:MM 或空")
    if shots and UI_SHOTS.fullmatch(shots) is None:
        raise Unusable("ui_patrol.shots 要写成 ui-patrol/YYYY-MM-DD 或空")
    notes = _strings(value, "notes", "ui_patrol.notes", NOTE_CHARS)
    if len(notes) > MAX_UI_NOTES:
        raise Unusable(f"ui_patrol.notes 最多 {MAX_UI_NOTES} 条")
    return UiPatrol(date=_date(value.get("date"), "ui_patrol.date"), checked=_nonneg(value.get("checked"), "ui_patrol.checked"),
                    pages=_nonneg(value.get("pages"), "ui_patrol.pages"), sizes=sizes, hard_total=total, hard=hard,
                    candidates=_nonneg(value.get("candidates", 0), "ui_patrol.candidates"), at=at, shots=shots, notes=notes)


def _dump_drive(drive: SelfDrive) -> dict:
    def one(window):
        return {"owner": {"total": window.owner, "lead": window.lead, "topics": window.topics},
                "covey": {"total": window.covey, "picked": window.picked, "auto_fix": window.auto_fix,
                          "relayed": window.relayed}, "offered": window.offered, "share": window.share}
    return {"last7": one(drive.last7), "prev7": one(drive.prev7), "notes": list(drive.notes)}


def _dump_patrol(patrol: UiPatrol) -> dict:
    return {"date": patrol.date, "at": patrol.at, "checked": patrol.checked, "pages": patrol.pages,
            "sizes": list(patrol.sizes), "hard_total": patrol.hard_total,
            "hard": [{"key": item.key, "title": item.title} for item in patrol.hard], "candidates": patrol.candidates,
            "shots": patrol.shots, "notes": list(patrol.notes)}


def _dump_window(window: AttentionWindow, dated=False) -> dict:
    out = {"date": window.date} if dated else {}
    return {**out, "active": window.active, "touched": window.touched, "share": window.share,
            "strict_touched": window.strict_touched, "strict_share": window.strict_share}


def _dump_attention(attention: Attention) -> dict:
    return {
        "scope": attention.scope,
        "yesterday": _dump_window(attention.yesterday, dated=True),
        "last7": _dump_window(attention.last7),
        "prev7": _dump_window(attention.prev7),
        "daily": [{"date": day.date, "active": day.active, "touched": day.touched, "share": day.share}
                  for day in attention.daily],
        "top_sources": [{"key": item.key, "label": item.label, "events": item.events, "topics": item.topics}
                        for item in attention.top_sources],
        "members": [{"name": member.name, "active": member.active, "touched": member.touched, "share": member.share,
                     "prev_share": member.prev_share, "strict_share": member.strict_share,
                     "yesterday_active": member.yesterday_active, "yesterday_touched": member.yesterday_touched,
                     "yesterday_share": member.yesterday_share} for member in attention.members],
        "idle_members": list(attention.idle_members),
        "group": _dump_window(attention.group),
        "missing_machines": list(attention.missing_machines),
        "notes": list(attention.notes),
    }


def parse(data) -> Briefing:
    """A 日报 as the health scan writes it (the module's docstring), checked once; Unusable when it is not of that shape:
    a key twice among the candidates, too."""
    if not isinstance(data, dict):
        raise Unusable("日报要是一个 JSON 对象")
    if data.get("version", VERSION) != VERSION:
        raise Unusable(f"日报的 version 是 {data.get('version')!r}，这里只认 {VERSION}")
    date = _date(data.get("date"), "日报的 date")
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
    more = _nonneg(data.get("today_bugs_more", 0), "日报的 today_bugs_more")
    features = tuple(Feature(_key(item.get("key"), f"today_features[{i}]"),
                             _text(item.get("title"), f"today_features[{i}] 的 title", TITLE_CHARS),
                             _text(item.get("why"), f"today_features[{i}] 的 why", NOTE_CHARS, required=False),
                             _plan_url(item.get("plan_url"), f"today_features[{i}] 的 plan_url"))
                     for i, item in enumerate(_items(data, "today_features",
                                                     "待选的 feature [{key, title, why, plan_url}]")))
    if len({feature.key for feature in features}) != len(features):
        raise Unusable("today_features 里有重复的 key")
    return Briefing(date=date, paused=paused, reasons=reasons, yesterday=tuple(yesterday), bugs=bugs, features=features,
                    bugs_more=more, fleet_note=_text(data.get("fleet_note"), "fleet_note", NOTE_CHARS, required=False),
                    attention=_attention(data.get("attention")), self_drive=_self_drive(data.get("self_drive")),
                    repeats=_repeats(data.get("repeats")), ui_patrol=_ui_patrol(data.get("ui_patrol")))


def dump(briefing) -> dict:
    """``briefing`` in the shape ``parse`` reads: ``parse(dump(b)) == b``. What a card record keeps of its 日报."""
    return {"version": VERSION, "date": briefing.date,
            "circuit_breaker": {"paused": briefing.paused, "reasons": list(briefing.reasons)},
            "yesterday": [{"kind": item.kind, "title": item.title, "ref": item.ref} for item in briefing.yesterday],
            "today_bugs": [{"key": bug.key, "title": bug.title, "auto_fix": bug.auto_fix, "hard": bug.hard,
                            "why_not": bug.why_not, "status": bug.status} for bug in briefing.bugs],
            "today_bugs_more": briefing.bugs_more,
            # A candidate without a plan is written as before: a card record stays what an older release reads.
            "today_features": [{"key": item.key, "title": item.title, "why": item.why,
                                **({"plan_url": item.plan_url} if item.plan_url else {})}
                               for item in briefing.features],
            "fleet_note": briefing.fleet_note,
            **({"attention": _dump_attention(briefing.attention)} if briefing.attention is not None else {}),
            **({"self_drive": _dump_drive(briefing.self_drive)} if briefing.self_drive is not None else {}),
            **({"repeats": _dump_repeats(briefing.repeats)} if briefing.repeats is not None else {}),
            **({"ui_patrol": _dump_patrol(briefing.ui_patrol)} if briefing.ui_patrol is not None else {})}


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
        if not state_adapter.is_db_mode(state_dir):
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
