"""人参与率 in the daily briefing (日报): this machine's counts (core/attention_scan.py ``part``) and those the 多机总览
probe brought back from the other machines, added up into everyone's (``summary``); the proposals they call for
(``proposals``), all of them features the owner picks, none fixed without asking; and how an approved one did since
(``reviewed``). core/health_scan.py ``briefing`` puts them in the day's briefing.

The other machines' counts: ``<data home>/plugins/data/team-fleet/attention/<YYYY-MM-DD>/*.json``, one file a machine
and a day (``read_fleet``): ``version``, ``date``, ``machine_id``, ``name`` (what the owner calls it), ``kind``
(``local``, ``merlin_webshell``, ``ssh``), ``probed_at``, ``ok``, ``error`` and ``attention``, that machine's
``scripts/daily_health_scan.py --attention-only``. Only today's folder is read, and of each file only the counts listed
below, checked one by one (a share is worked out again, never taken): a file that is not of that shape, or whose days
are not this machine's, puts its machine in ``missing_machines`` with the reason in ``notes``, never counted as 0. The
``local`` one is this machine, counted from its own records. No folder for today: this machine alone (``scope``
``local``), as on a machine without the probe.

The proposals, each from the last seven whole days and checked in this order (the first not cooling goes onto the
card, the rest are left to the step that drafts the others):

- ``attn-ask-other``: ASK_OTHER_ITEMS questions or more declared ``other`` (a small thing that should not be asked),
  ASK_OTHER_REC or more of them answered with the recommended option;
- ``attn-ask-wait``: of the cards the owner answered, WAIT_SHARE or more waited over 30 minutes (WAIT_ANSWERED answered
  at least), or a machine with WAIT_ANSWERED answered waited over WAIT_P90 minutes at its 90th percentile;
- ``attn-followup-fast``: FAST_FOLLOWUPS follow-ups or more within 15 minutes of a turn's end;
- ``attn-steer-spike``: yesterday's supplements into running turns STEER_TIMES the daily mean of the seven days or more
  (STEER_LEAST at least);
- ``attn-harness-<name>``: a Harness that ran HARNESS_TURNS turns or more and made HARNESS_OVER times as many question
  cards for a hundred turns as all of them together, or more;
- ``attn-ask-deploy``: ASK_DEPLOY_ITEMS deploy questions or more, ASK_DEPLOY_REC or more answered with the recommended
  option. A setting of the owner's own: this machine's counts alone, whatever the scope (Covey cannot change how a
  colleague grants).

The first five are of everyone's counts (``scope``); their reason says how many of the people over the line each are.
"""
from __future__ import annotations

import datetime as dt
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from covey.core import attention_scan
from covey.core.ask_kinds import QUESTION_KINDS
from covey.core.quiet_hours import ZONE
from covey.core.scan_io import read_json, redact

VERSION = 1  # Of an archived machine's file.
ARCHIVE = ("plugins", "data", "team-fleet", "attention")  # Under the data home, one folder a day.
KINDS = ("local", "merlin_webshell", "ssh")  # 多机总览's ways to reach a machine; ``local`` is this one.
MACHINE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")  # A probe's error code.
NAME_CHARS = 20  # What the owner calls a machine in 多机总览, at most.
MACHINES = 50  # Archived files read a day, at most; the rest are said in the notes.
MOST = 10_000_000  # Of any count: past it, a file is not of this shape.
LOCAL_NAME = "你"  # This machine's member: the owner the briefing is for.
WINDOWS = ("yesterday", "last7", "prev7")
LABELS = {"followup": "做完后追话", "answer": "回答问题卡", "steer": "执行中插话", "stop": "手动停止"}
TOP_SOURCES = 3
TITLE_CHARS = 60  # core/health_scan.py TITLE_CHARS and NOTE_CHARS: what the card takes.
NOTE_CHARS = 160
PREFIX = "attn-"
REVIEW_DAYS = 14  # An approved proposal is looked back on this long; its first whole seven days after it, on the 8th.

ASK_OTHER_ITEMS, ASK_OTHER_REC = 20, 0.8
ASK_DEPLOY_ITEMS, ASK_DEPLOY_REC = 20, 0.9
WAIT_SHARE, WAIT_ANSWERED, WAIT_P90 = 0.1, 10, 30.0
FAST_FOLLOWUPS = 30
STEER_TIMES, STEER_LEAST = 2.0, 5
HARNESS_OVER, HARNESS_TURNS = 1.3, 200

ASK_OTHER, ASK_WAIT, FOLLOWUP_FAST, STEER_SPIKE, HARNESS, ASK_DEPLOY = (
    "attn-ask-other", "attn-ask-wait", "attn-followup-fast", "attn-steer-spike", "attn-harness-", "attn-ask-deploy")
TITLES = {ASK_OTHER: "小事不再发问题卡：按推荐直接做，结论里写一句怎么改回",
          ASK_WAIT: "问题卡等人久的，先交负责人分流或托管推进",
          FOLLOWUP_FAST: "交付前加一轮自查，少些做完后马上追话纠正",
          STEER_SPIKE: "插话突然变多：看集中在哪些话题，查进度说明够不够",
          ASK_DEPLOY: "部署类问题卡改成按专项一次性授权"}
METRICS = {ASK_OTHER: "标成其他的问题（道）", ASK_WAIT: "等了 30 分钟以上的问题卡（张）",
           FOLLOWUP_FAST: "做完后 15 分钟内追话（次）", STEER_SPIKE: "执行中插话（次）",
           HARNESS: "每 100 轮发的问题卡（张）", ASK_DEPLOY: "部署题（道）"}


class Bad(ValueError):
    """What is wrong with a machine's counts, in words."""


# -- one machine's counts ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Window:
    """The counts of one window that the briefing and the proposals use; all of them added up machine by machine.
    ``p90_min``: the 90th percentile of the owner's wait for a card, of one machine (None for several: it does not
    add up)."""
    first: str
    last: str
    active: int
    touched: int
    strict: int
    sources: Mapping  # source -> (events, topics)
    group: tuple  # (active, touched, strict)
    kinds: Mapping  # question kind -> (items, chose the recommended, did not)
    answered: int
    over_30min: int
    p90_min: float | None
    within_2min: int
    within_15min: int  # 2 minutes or more: attention_scan GAPS' ``lt15m``
    harness: Mapping  # name -> (turns, cards)


@dataclass(frozen=True)
class Day:
    date: str
    active: int
    touched: int
    strict: int


@dataclass(frozen=True)
class Machine:
    name: str
    local: bool
    windows: Mapping  # WINDOWS -> Window
    daily: tuple  # Day of each of the last seven days
    unread: int  # Records its scan left unread or failed on: its counts are low.
    owner_chat_known: bool


def _object(raw, key: str) -> dict:
    value = raw.get(key) if isinstance(raw, dict) else None
    if not isinstance(value, dict):
        raise Bad(f"{key} 不对")
    return value


def _count(raw: dict, key: str, required: bool = True) -> int:
    if not required and key not in raw:
        return 0
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MOST:
        raise Bad(f"{key} 不对")
    return value


def _date(raw: dict, key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise Bad(f"{key} 不对")
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        raise Bad(f"{key} 不对") from None
    return value


def _three(raw: dict) -> tuple:
    """(active, touched, strict_touched) of ``raw``, each within the one before."""
    active, touched, strict = _count(raw, "active"), _count(raw, "touched"), _count(raw, "strict_touched")
    if not strict <= touched <= active:
        raise Bad("touched 超过了 active")
    return active, touched, strict


def window_of(raw) -> Window:
    """The ``Window`` of one of attention_scan ``part``'s windows; Bad when it is not of that shape. A question kind or
    a Harness it does not name counts 0 (a machine on another release may know other ones); a Harness's name that is
    not one is counted as ``?``."""
    if not isinstance(raw, dict):
        raise Bad("窗口不对")
    active, touched, strict = _three(raw)
    by_source = _object(raw, "by_source")
    sources = {}
    for source in attention_scan.SOURCES:
        row = _object(by_source, source)
        sources[source] = (_count(row, "events"), _count(row, "topics"))
    questions = _object(raw, "questions")
    by_kind, kinds = _object(questions, "by_kind"), {}
    for kind in QUESTION_KINDS:
        row = by_kind.get(kind, {})
        if not isinstance(row, dict):
            raise Bad(f"{kind} 不对")
        items, chose, not_rec = (_count(row, key, required=False) for key in ("items", "chose_rec", "not_rec"))
        if chose + not_rec > items:
            raise Bad(f"{kind} 的选推荐超过了题数")
        kinds[kind] = (items, chose, not_rec)
    wait = _object(questions, "wait")
    answered, over = _count(wait, "answered"), _count(wait, "over_30min")
    p90 = wait.get("p90_min")
    if over > answered or not (p90 is None or (isinstance(p90, (int, float)) and not isinstance(p90, bool)
                                               and 0 <= p90 <= MOST)):
        raise Bad("wait 不对")
    gap = _object(_object(raw, "followup"), "gap")
    harness = {}
    for name, row in _object(raw, "by_harness").items():
        if not isinstance(row, dict):
            raise Bad("by_harness 不对")
        name = name if attention_scan.harness_of(name) == name else "?"
        turns, cards = harness.get(name, (0, 0))
        harness[name] = (turns + _count(row, "turns"), cards + _count(row, "cards"))
    return Window(first=_date(raw, "from"), last=_date(raw, "to"), active=active, touched=touched, strict=strict,
                  sources=MappingProxyType(sources), group=_three(_object(raw, "group")), kinds=MappingProxyType(kinds),
                  answered=answered, over_30min=over, p90_min=None if p90 is None else float(p90),
                  within_2min=_count(gap, "lt2m"), within_15min=_count(gap, "lt15m"), harness=MappingProxyType(harness))


def machine_of(part, name: str, local: bool) -> Machine:
    """The ``Machine`` of an attention_scan ``part``; Bad when it is not of that shape."""
    if not isinstance(part, dict) or part.get("version") != attention_scan.VERSION:
        raise Bad("人参与率的版本不对")
    windows = _object(part, "windows")
    days = part.get("daily")
    if not isinstance(days, list) or len(days) != attention_scan.DAYS or not all(isinstance(d, dict) for d in days):
        raise Bad("daily 不对")
    read = part.get("read") if isinstance(part.get("read"), dict) else {}
    known = part.get("owner_chat_known")
    if not isinstance(known, bool):
        raise Bad("owner_chat_known 不对")
    return Machine(name=name, local=local,
                   windows=MappingProxyType({key: window_of(windows.get(key)) for key in WINDOWS}),
                   daily=tuple(Day(_date(day, "date"), *_three(day)) for day in days),
                   unread=_count(read, "unread", required=False) + _count(read, "failed", required=False),
                   owner_chat_known=known)


# -- the other machines ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Fleet:
    """What today's archive holds of the other machines: those whose counts can be used (``machines``); (name, why) of
    those whose cannot (``missing``); what else to say (``notes``)."""
    machines: tuple = ()
    missing: tuple = ()
    notes: tuple = ()


def _name(raw: dict, machine_id: str) -> str:
    """What the owner calls the machine, as it may be shown; the machine's id when the name is no such thing."""
    name = raw.get("name").strip() if isinstance(raw.get("name"), str) else ""
    if 0 < len(name) <= NAME_CHARS and name.isprintable() and redact(name) == name:
        return name
    return f"机器 {machine_id}"


def read_fleet(home: Path | None, date: str) -> Fleet:
    """The other machines' counts of ``date`` in the 多机总览 archive under ``home``, each file checked
    (``machine_of``); an empty Fleet without a data home or an archive."""
    if home is None:
        return Fleet()
    root = Path(home).joinpath(*ARCHIVE)
    try:
        names = sorted(name for name in os.listdir(root / date) if name.endswith(".json") and not name.startswith("."))
    except FileNotFoundError:
        there = os.path.isdir(root)
        return Fleet(notes=("今天的多机计数还没带回来，只算了本机",) if there else ())
    except OSError as exc:
        return Fleet(notes=(f"多机计数的目录列不出（{type(exc).__name__}），只算了本机",))
    notes = [f"多机计数有 {len(names)} 份，只读了前 {MACHINES} 份"] if len(names) > MACHINES else []
    machines, missing, seen = [], [], set()
    for file in names[:MACHINES]:
        raw = read_json(root / date / file)
        stem = file.removesuffix(".json")
        machine_id = raw.get("machine_id") if isinstance(raw, dict) else None
        if not isinstance(machine_id, str) or not MACHINE_ID.fullmatch(machine_id):
            missing.append((f"机器 {stem}" if MACHINE_ID.fullmatch(stem) else "某台机器", "存档读不出或没写机器"))
            continue
        name = _name(raw, machine_id)
        if machine_id in seen:
            notes.append(f"{name}的计数存了不止一份，只算了第一份")
            continue
        seen.add(machine_id)
        if raw.get("kind") == "local":  # This machine: counted from its own records.
            continue
        if raw.get("version") != VERSION or raw.get("kind") not in KINDS or raw.get("date") != date:
            missing.append((name, "存档的格式或日期不对"))
            continue
        if raw.get("ok") is not True:
            error = raw.get("error")
            code = error.get("code") if isinstance(error, dict) else error
            missing.append((name, f"探测没成功（{code}）" if isinstance(code, str) and WORD.fullmatch(code)
                            else "探测没成功"))
            continue
        try:
            part = _object(raw, "attention")
            if part.get("date") != date:
                raise Bad("人参与率的日期不对")
            machines.append(machine_of(part, name, local=False))
        except Bad as exc:
            missing.append((name, f"计数格式不对（{exc}）"))
    return Fleet(machines=tuple(machines), missing=tuple(missing), notes=tuple(notes))


# -- everyone's --------------------------------------------------------------------------------------------------------

def share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _pairs(rows) -> tuple:
    return tuple(sum(row[at] for row in rows) for at in range(len(rows[0])))


def merge(windows: list) -> Window:
    """``windows`` of one span added up; a percentile does not add up and is None for more than one."""
    first = windows[0]
    if len(windows) == 1:
        return first
    names = sorted({name for window in windows for name in window.harness})
    return Window(first=first.first, last=first.last, active=sum(w.active for w in windows),
                  touched=sum(w.touched for w in windows), strict=sum(w.strict for w in windows),
                  sources=MappingProxyType({source: _pairs([w.sources[source] for w in windows])
                                            for source in first.sources}),
                  group=_pairs([w.group for w in windows]),
                  kinds=MappingProxyType({kind: _pairs([w.kinds[kind] for w in windows]) for kind in first.kinds}),
                  answered=sum(w.answered for w in windows), over_30min=sum(w.over_30min for w in windows),
                  p90_min=None, within_2min=sum(w.within_2min for w in windows),
                  within_15min=sum(w.within_15min for w in windows),
                  harness=MappingProxyType({name: _pairs([w.harness.get(name, (0, 0)) for w in windows])
                                            for name in names}))


@dataclass(frozen=True)
class Summary:
    """This machine's and the other machines' counts: ``scope`` ``all`` when one other machine's at least are in the
    totals, ``local`` else; ``missing``, (name, why) of those left out."""
    scope: str
    local: Machine
    others: tuple
    missing: tuple
    notes: tuple

    @property
    def machines(self) -> tuple:
        return (self.local, *self.others)

    def total(self, window: str) -> Window:
        return merge([machine.windows[window] for machine in self.machines])


def summary(part: dict, fleet: Fleet) -> Summary:
    """The ``Summary`` of this machine's attention_scan ``part`` and the other machines of ``fleet``; an other machine
    whose days are not this machine's is left out with its reason. Bad when ``part`` itself is not of its shape."""
    local = machine_of(part, LOCAL_NAME, local=True)
    days = ({key: (w.first, w.last) for key, w in local.windows.items()}, [day.date for day in local.daily])
    others, missing = [], list(fleet.missing)
    for machine in fleet.machines:
        if ({key: (w.first, w.last) for key, w in machine.windows.items()}, [d.date for d in machine.daily]) != days:
            missing.append((machine.name, "统计的日子和本机对不上"))
        else:
            others.append(machine)
    notes = [note for note in part.get("notes", ()) if isinstance(note, str)] + list(fleet.notes)
    notes += [f"{name}的计数没算进来：{why}" for name, why in missing]
    for machine in (local, *others):
        if machine.unread:
            notes.append(f"{machine.name}的计数偏少：{machine.unread} 份记录没读完或读错")
        if not machine.owner_chat_known:
            notes.append(f"{machine.name}没登记私聊会话，话题都算进了群聊")
    return Summary(scope="all" if others else "local", local=local, others=tuple(others), missing=tuple(missing),
                   notes=tuple(notes))


def _shares(active: int, touched: int, strict: int) -> dict:
    return {"active": active, "touched": touched, "share": share(touched, active), "strict_touched": strict,
            "strict_share": share(strict, active)}


def as_json(found: Summary) -> dict:
    """The briefing's ``attention``: everyone's shares (``yesterday``, ``last7``, ``prev7``, ``daily``), the sources the
    owner stepped in by most (``top_sources``), each machine with tasks (``members``, the most changed since the seven
    days before first) or without (``idle_members``), group chats (``group``) and the machines left out
    (``missing_machines``), all from counts."""
    totals = {key: found.total(key) for key in WINDOWS}
    last7 = totals["last7"]
    ranked = sorted((source for source in attention_scan.SOURCES if last7.sources[source][0]),
                    key=lambda source: -last7.sources[source][0])
    members, idle = [], []
    for machine in found.machines:
        own = machine.windows
        if not own["last7"].active:
            idle.append(machine.name)
            continue
        last, prev, yesterday = own["last7"], own["prev7"], own["yesterday"]
        members.append({"name": machine.name, "active": last.active, "touched": last.touched,
                        "share": share(last.touched, last.active), "prev_share": share(prev.touched, prev.active),
                        "strict_share": share(last.strict, last.active), "yesterday_active": yesterday.active,
                        "yesterday_touched": yesterday.touched,
                        "yesterday_share": share(yesterday.touched, yesterday.active)})
    members.sort(key=lambda row: -abs(row["share"] - row["prev_share"]) if row["prev_share"] is not None else 1)
    daily = []
    for at, day in enumerate(found.local.daily):
        daily.append({"date": day.date, **_shares(*_pairs([(m.daily[at].active, m.daily[at].touched,
                                                              m.daily[at].strict) for m in found.machines]))})
    return {"scope": found.scope,
            "yesterday": {"date": totals["yesterday"].first, **_shares(
                totals["yesterday"].active, totals["yesterday"].touched, totals["yesterday"].strict)},
            "last7": _shares(last7.active, last7.touched, last7.strict),
            "prev7": _shares(totals["prev7"].active, totals["prev7"].touched, totals["prev7"].strict),
            "daily": daily,
            "top_sources": [{"key": source, "label": LABELS[source], "events": last7.sources[source][0],
                             "topics": last7.sources[source][1]} for source in ranked[:TOP_SOURCES]],
            "members": members, "idle_members": idle, "group": _shares(*last7.group),
            "missing_machines": [name for name, _ in found.missing], "notes": list(found.notes)}


# -- proposals ---------------------------------------------------------------------------------------------------------

def _rec(row: tuple) -> float | None:
    """Of a question kind's (items, chose, not): the share answered with the recommended option, of those that say."""
    return share(row[1], row[1] + row[2])


def _rate(row: tuple) -> float | None:
    """Of a Harness's (turns, cards): cards for a hundred turns."""
    return round(row[1] * 100 / row[0], 1) if row[0] else None


def ask_other(window: Window) -> bool:
    items = window.kinds["other"]
    return items[0] >= ASK_OTHER_ITEMS and (_rec(items) or 0) >= ASK_OTHER_REC


def ask_deploy(window: Window) -> bool:
    items = window.kinds["deploy"]
    return items[0] >= ASK_DEPLOY_ITEMS and (_rec(items) or 0) >= ASK_DEPLOY_REC


def slow(window: Window) -> bool:
    """One machine's 90th percentile wait over WAIT_P90 minutes, of WAIT_ANSWERED answered cards at least."""
    return window.answered >= WAIT_ANSWERED and window.p90_min is not None and window.p90_min > WAIT_P90


def ask_wait(window: Window) -> bool:
    return (window.answered >= WAIT_ANSWERED and window.over_30min / window.answered >= WAIT_SHARE) or slow(window)


def followup_fast(window: Window) -> bool:
    return window.within_2min + window.within_15min >= FAST_FOLLOWUPS


def steer_spike(yesterday: Window, last7: Window) -> bool:
    steers = yesterday.sources["steer"][0]
    return steers >= STEER_LEAST and steers >= STEER_TIMES * last7.sources["steer"][0] / attention_scan.DAYS


def harness_over(window: Window) -> list:
    """The Harnesses of ``window`` (``?`` not one) with HARNESS_TURNS turns or more whose cards for a hundred turns are
    HARNESS_OVER times all of theirs or more, the most first: (name, its rate, all of theirs)."""
    overall = _rate(_pairs(list(window.harness.values()))) if window.harness else None
    over = [(name, _rate(row), overall) for name, row in window.harness.items()
            if name != "?" and row[0] >= HARNESS_TURNS and overall and _rate(row) >= HARNESS_OVER * overall]
    return sorted(over, key=lambda row: (-row[1], row[0]))


def _spread(found: Summary, over) -> str:
    """How many of the people with tasks are over the line each, when there are more than one: ``over`` tells of one
    machine's ``(yesterday, last7)``."""
    people = [m for m in found.machines if m.windows["last7"].active]
    if found.scope != "all" or len(people) < 2:
        return ""
    over_too = sum(bool(over(m.windows["yesterday"], m.windows["last7"])) for m in people)
    return f"；{len(people)} 人里 {over_too} 人各自也过线"


def measure(key: str, found: Summary):
    """The value of ``key``'s proposal over the last seven days (its ``metric``): everyone's but ASK_DEPLOY, this
    machine's; None for a Harness that ran no turn."""
    window = found.local.windows["last7"] if key == ASK_DEPLOY else found.total("last7")
    if key in (ASK_OTHER, ASK_DEPLOY):
        return window.kinds["other" if key == ASK_OTHER else "deploy"][0]
    if key == ASK_WAIT:
        return window.over_30min
    if key == FOLLOWUP_FAST:
        return window.within_2min + window.within_15min
    if key == STEER_SPIKE:
        return window.sources["steer"][0]
    name = key.removeprefix(HARNESS)
    return _rate(window.harness[name]) if name in window.harness else None


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def proposals(found: Summary) -> list:
    """The proposals ``found`` calls for, in their order: each ``{key, title, why, scope, metric, value, window}``,
    ``value`` the ``metric`` over ``window``, the last seven days (``measure``), for the look back once approved."""
    yesterday, last7 = found.total("yesterday"), found.total("last7")
    who = "全员" if found.scope == "all" else "你"
    rows = []

    def add(key, title, why, scope=found.scope):
        metric = METRICS[HARNESS if key.startswith(HARNESS) else key]
        rows.append({"key": key, "title": _clip(title, TITLE_CHARS), "why": _clip(why, NOTE_CHARS), "scope": scope,
                     "metric": metric, "value": measure(key, found), "window": {"from": last7.first, "to": last7.last}})

    if ask_other(last7):
        items = last7.kinds["other"]
        add(ASK_OTHER, TITLES[ASK_OTHER], f"近 7 天{who}标成“其他”的问题 {items[0]} 道，{_rec(items):.0%} 选了推荐项"
            + _spread(found, lambda _, w: ask_other(w)))
    slowest = max((m for m in found.machines if slow(m.windows["last7"])), key=lambda m: m.windows["last7"].p90_min,
                  default=None)  # Everyone's percentile cannot be told from each machine's: the slowest machine's.
    if ask_wait(last7) or slowest is not None:
        add(ASK_WAIT, TITLES[ASK_WAIT],
            f"近 7 天{who}答了 {last7.answered} 张问题卡，{last7.over_30min} 张等了 30 分钟以上"
            + (f"（{last7.over_30min / last7.answered:.0%}）" if last7.answered else "")
            + (f"；{slowest.name + '那边' if found.scope == 'all' else ''}等待 P90 "
               f"{slowest.windows['last7'].p90_min:g} 分钟" if slowest else "")
            + _spread(found, lambda _, w: ask_wait(w)))
    if followup_fast(last7):
        add(FOLLOWUP_FAST, TITLES[FOLLOWUP_FAST],
            f"近 7 天{who}做完后 15 分钟内追话 {last7.within_2min + last7.within_15min} 次，其中 2 分钟内 "
            f"{last7.within_2min} 次" + _spread(found, lambda _, w: followup_fast(w)))
    if steer_spike(yesterday, last7):
        add(STEER_SPIKE, TITLES[STEER_SPIKE],
            f"昨天{who}执行中插话 {yesterday.sources['steer'][0]} 次，近 7 天日均 "
            f"{last7.sources['steer'][0] / attention_scan.DAYS:.1f} 次" + _spread(found, steer_spike))
    for name, rate, overall in harness_over(last7):
        add(f"{HARNESS}{name}", f"收紧 {name} 的提问规矩：它发问题卡明显比别家多",
            f"近 7 天 {name} 每 100 轮发 {rate:g} 张问题卡（{last7.harness[name][0]} 轮），全部合起来 {overall:g} 张"
            + _spread(found, lambda _, w, name=name: any(row[0] == name for row in harness_over(w))))
    mine = found.local.windows["last7"]
    if ask_deploy(mine):
        items = mine.kinds["deploy"]
        add(ASK_DEPLOY, TITLES[ASK_DEPLOY], f"近 7 天你的问题卡里有 {items[0]} 道部署题，{_rec(items):.0%} 选了推荐项；"
            "只看你自己的，同事怎么授权 Covey 改不了", scope="local")
    return rows


# -- looking back ------------------------------------------------------------------------------------------------------

def _day_of(seconds: float) -> dt.date:
    return dt.datetime.fromtimestamp(seconds, ZONE).date()


def under_review(items, now: float) -> list:
    """(item, the day it was approved) of the cooldown ledger's ``items`` (core/health_scan.py ``Cooled``) that are
    approved 人参与率 proposals, approved before today and REVIEW_DAYS ago at most; the day is its briefing's
    (``briefing_id``, the card's date) or, without one, the day it was approved on."""
    today, out = _day_of(now), []
    for item in items:
        if item.status != "approved" or not item.key.startswith(PREFIX):
            continue
        try:
            day = dt.date.fromisoformat(item.briefing_id) if DATE.fullmatch(item.briefing_id) else None
        except ValueError:  # A date of that shape that is none (2026-13-40).
            day = None
        day = day or _day_of(item.updated_at)
        if 1 <= (today - day).days <= REVIEW_DAYS:
            out.append((item, day))
    return out


def _proposed(briefing, key: str):
    """The row of ``key`` in a briefing's ``today_features`` or ``attention_candidates`` with its value, None else."""
    for part in ("today_features", "attention_candidates"):
        rows = briefing.get(part) if isinstance(briefing, dict) else None
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict) and row.get("key") == key and row.get("scope") in ("all", "local"):
                value = row.get("value")
                if value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)):
                    return row
    return None


def review(item, day: dt.date, briefing, found: Summary, now: float) -> dict:
    """How the proposal of ``item``, approved on ``day``, did: its ``metric`` over the seven days before (as the
    briefing of ``day`` proposed it) and over the last seven, once they all come after ``day``, of the same scope."""
    last7 = found.total("last7")
    row, days = _proposed(briefing, item.key), (_day_of(now) - day).days
    out = {"metric": METRICS[HARNESS if item.key.startswith(HARNESS) else item.key], "approved_on": day.isoformat(),
           "days": days, "before": None, "before_window": None, "after": None, "after_window": None, "note": ""}
    scope = "local" if item.key == ASK_DEPLOY else found.scope
    if row is None:
        out["note"] = "开工那天的日报里没找到当时的数"
        return out
    window = row.get("window") if isinstance(row.get("window"), dict) else {}
    out["before"] = row["value"]
    out["before_window"] = ({"from": window["from"], "to": window["to"]}
                            if all(isinstance(window.get(k), str) and DATE.fullmatch(window[k]) for k in ("from", "to"))
                            else None)
    if dt.date.fromisoformat(last7.first) <= day:
        out["note"] = f"开工第 {days} 天，满 7 个整天后再比"
    elif row["scope"] != scope:
        out["note"] = "当时按全员算、今天只有本机" if row["scope"] == "all" else "当时只有本机、今天按全员算"
    else:
        out["after"] = measure(item.key, found)
        out["after_window"] = {"from": last7.first, "to": last7.last}
    return out


def reviewed(outcomes: list, items, past: dict, found: Summary, now: float) -> list:
    """``outcomes`` (core/health_scan.py ``previous_outcomes``), each approved 人参与率 proposal under review
    (``under_review``) with its ``review``: that of the previous briefing's row, or a row of its own after them.
    ``past``: the briefings by date (``YYYY-MM-DD``) of the days they were approved on."""
    out = [dict(row) for row in outcomes]
    for item, day in under_review(items, now):
        looked = review(item, day, past.get(day.isoformat()), found, now)
        row = next((row for row in out if row["key"] == item.key), None)
        if row is None:
            out.append({"kind": "feature", "key": item.key, "title": _clip(item.title, TITLE_CHARS),
                        "status": item.status, "review": looked})
        else:
            row["review"] = looked
    return out
