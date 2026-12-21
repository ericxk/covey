"""人参与率: of the work topics that moved on a day, how many the owner had to step into after they began, counted read
only from the metadata of the job, question and supplement records and never from what anyone wrote, for 每日健康巡检
(core/health_scan.py ``scan``, its ``attention`` part) and ``scripts/daily_health_scan.py --attention-only``.

What counts, one way on every machine (no setting):

- A task is a work topic (a 64-hex topic id) with a turn created in the window. The butler's and the leads' rooms (any
  other topic id) are where the owner gives orders: their counts stand apart (``rooms``) and are in no share.
- A topic's first turn is how it began (``launches``: the owner's own message, the butler passing his words on, a
  lead's hand-off), not a step in. After it, the owner steps in (SOURCES) by answering a question card (``answer``), by a
  supplement of his delivered into a running turn (``steer``), by stopping a turn himself (``stop``, core/look.py
  OWNER_STOPS) and by his words after a turn ended (``followup``: his own message, or the butler or a lead passing his on;
  its ``gap`` after the turn before, read or in jobs/.index; ``unknown`` when that turn is not known, as an archived
  one, or changed after it).
- ``touched`` and ``share`` count every source; ``strict_touched`` and ``strict_share`` only those that broke into work
  under way (STRICT: no follow-up). The main figures are of the topics in the owner's own chats (``owner_chats``); a
  group's topics stand apart (``group``): a colleague may speak there, and who spoke is not read.
- A Harness is named (``by_harness``) only when it is a known one or has the shape of one (``harness_of``), else ``?``.
- The windows are whole China days before ``now``'s: ``yesterday``, ``last7`` and ``prev7``, the seven days before
  those, to compare; ``daily`` is each day of ``last7``.

What is read: the jobs/ records changed since ``prev7`` began (by jobs/.index and its journal, core/scan_io.py
``job_names``, the index read once with the health scan's; a topic with an older record in the index or in the archive,
core/job_archive.py, began before) and the questions/ and interaction-deliveries/ records written since then. Of each
only what ``turn_of``, ``card_of`` and ``steer_of`` look at; nothing of the bodies health_scan.BODY_FIELDS names, nor
QUESTION_TEXT or STEER_TEXT. Nothing is written. The reads share the health scan's time limit; what it leaves unread is
said in ``notes``, and the counts are low then.
"""
from __future__ import annotations

import bisect
import datetime as dt
import json
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from covey.core import ask_kinds, deliveries, job_archive, owner_identity, roster, state_router, turn_source
from covey.core.channel_ids import CHAT_ID, is_owner_direct_message_id
from covey.core.look import OWNER_STOPS
from covey.core.quiet_hours import ZONE
from covey.core.scan_io import READ_SECONDS, Reads, epoch, job_names, read_json, redact
from covey.core.state import read_object

VERSION = 1
DAYS = 7
SOURCES = ("followup", "answer", "steer", "stop")
STRICT = frozenset({"answer", "steer", "stop"})  # What broke into work under way: not a word after it ended.
LAUNCHES = ("owner", "relay", "lead")
QUESTION_KINDS = (*ask_kinds.QUESTION_KINDS, "unlabeled")  # As the model declared it: the text is not read to tell.
PARTIES = (*sorted(turn_source.PARTIES), "none", "unknown")  # Who answered a card: none, not answered; unknown, unsaid.
GAPS = (("lt2m", 120), ("lt15m", 900), ("lt2h", 7200), ("lt24h", 86400))  # A follow-up after its topic's last turn.
TOP_TOPICS = 10
MANY_FOLLOWUPS = 10
STEER_FORM = "steer-form-"  # app/steer/steer_forms.py: a supplement form's delivery id, the form's message after it.
DAILY_BRIEFING = "daily_briefing"  # app/panels/daily_briefing.py: a feature the owner picked, handed to a lead.
# The fields the scan never reads, as health_scan.BODY_FIELDS of a job record: what the model asked on a question card
# (the card's and each question's) and what the owner answered or wrote; a supplement's words (tests hold card_of and
# steer_of to it).
QUESTION_TEXT = ("supplement", "answers", "feedback", "mirror_output", "mirror_ask")
ITEM_TEXT = ("question", "header", "context", "options")
STEER_TEXT = ("text", "shown")
# A Harness's name in a record is shown only as a known one (core/roster.py) or, for an extension's no longer loaded,
# with a Harness's shape: not a key's or a session's (``NOT_HARNESS``), not an id's or a token's (more digits than
# HARNESS_DIGITS), nothing ``redact`` would hide.
HARNESS = re.compile(r"[a-z][a-z0-9-]{0,23}")
HARNESS_DIGITS = 3
NOT_HARNESS = ("lead-", "answer-", "web-")
OWNER_CHATS = "owner-chats.json"  # app/access.py: the private chat of each of the owner's accounts with the bot.

# How a turn came about, by its 轮次来源 (core/turn_source.py) and its key; which of them the owner stepped in by is
# told by ``Tally.source``, once it knows the topic's first turn.
OWNER, ANSWER, RELAYED, LEAD, LEAD_OWNER, MACHINE = "owner", "answer", "relayed", "lead", "lead_owner", "machine"
LAUNCH = {OWNER: "owner", RELAYED: "relay", LEAD: "lead", LEAD_OWNER: "lead"}
LATER = {OWNER: "followup", RELAYED: "followup", LEAD_OWNER: "followup"}  # The owner's words after the first turn.


@dataclass(frozen=True)
class Turn:
    """The metadata of one job record the scan keeps; its topic only to group turns by, never shown."""
    job_id: int
    topic: str
    created: float
    ended: float  # updated_at: when it last changed, for the gap before a follow-up
    how: str  # OWNER, ANSWER, RELAYED, LEAD, LEAD_OWNER or MACHINE
    private: bool  # in one of the owner's own chats
    stopped: bool  # the owner stopped it himself
    harness: str


@dataclass(frozen=True)
class Card:
    """The metadata of one question card: who answered, how long the owner took, each question's declared kind and
    whether the recommended option was picked (None: not said)."""
    topic: str
    created: float
    party: str
    waited: float | None
    harness: str
    items: tuple  # (kind, chose the recommended: True, False or None)


@dataclass(frozen=True)
class Steer:
    """One supplement of the owner's that reached a running turn."""
    topic: str
    at: float


def is_work(topic: str) -> bool:
    """Whether ``topic`` is a work topic's id (64 hex), not a room's."""
    return len(topic) == 64 and all(ch in "0123456789abcdef" for ch in topic)


def harness_of(value) -> str:
    """``value`` as a Harness's name to show: a known Harness, or one with ``HARNESS``'s shape that is no key, session, id
    or secret; ``?`` for anything else (none, not text, a path, a credential)."""
    if not isinstance(value, str):
        return "?"
    if value in roster.HARNESSES or value in roster.RETIRED:
        return value
    if (HARNESS.fullmatch(value) and not value.startswith(NOT_HARNESS)
            and sum(ch.isdigit() for ch in value) <= HARNESS_DIGITS and redact(value) == value):
        return value
    return "?"


def turn_of(raw: dict, chats: frozenset) -> Turn | None:
    """The ``Turn`` of a parsed job record; None for one that never started (taken out of the queue or merged as a
    supplement) or without a topic or a creation time. ``chats``: the owner's own chats."""
    created = epoch(raw.get("created_at"))
    topic, job_id = raw.get("topic_id"), raw.get("job_id")
    if created is None or not isinstance(topic, str) or not topic or raw.get("never_started"):
        return None
    if not isinstance(job_id, int) or isinstance(job_id, bool):
        return None
    kind = turn_source.kind(raw)
    key = raw.get("key") if isinstance(raw.get("key"), str) else ""
    if kind == turn_source.LEGACY:  # No 轮次来源: the owner's message by its id, or the continuation of his answer.
        how = OWNER if is_owner_direct_message_id(key) else ANSWER if key.startswith("answer-") else MACHINE
    elif kind == turn_source.ANSWER:
        how = ANSWER
    elif kind in (turn_source.RELAY, turn_source.HANDOVER):
        how = RELAYED if turn_source.level(raw) == turn_source.LEVEL_OWNER else MACHINE
    elif kind == turn_source.LEAD:
        how = LEAD_OWNER if is_owner_direct_message_id(turn_source.origin(raw).get("message_id")) else LEAD
    elif kind == turn_source.OWNER:  # Stamped: his message, or a feature he picked on the daily briefing.
        handoff = raw.get("handoff")
        how = MACHINE if isinstance(handoff, dict) and handoff.get("kind") == DAILY_BRIEFING else OWNER
    else:
        how = MACHINE
    chat, stop = raw.get("chat_id"), raw.get("cancel_requested_by")
    return Turn(job_id=job_id, topic=topic, created=created,
                ended=epoch(raw.get("updated_at")) or created, how=how,
                private=isinstance(chat, str) and chat in chats, stopped=isinstance(stop, str) and stop in OWNER_STOPS,
                harness=harness_of(raw.get("harness_id")))


def card_of(raw: dict) -> Card | None:
    """The ``Card`` of a parsed question record; None without a topic or a creation time. Of each question only its
    ``id`` and declared ``kind`` (core/ask_kinds.py ``declared``); the owner's wait only when he answered after it was
    made (a clock off between machines makes no wait)."""
    created = epoch(raw.get("created_at"))
    topic = raw.get("topic_id")
    if created is None or not isinstance(topic, str) or not topic:
        return None
    by = raw.get("answer_by")
    party = by.get("party") if isinstance(by, dict) else None
    if not isinstance(party, str) or party not in turn_source.PARTIES:
        party = "none" if raw.get("status") != "answered" else "unknown"
    answered = epoch(raw.get("answered_at"))
    chose = raw.get("chose_recommended") if isinstance(raw.get("chose_recommended"), dict) else {}
    items = []
    for question in raw.get("questions") if isinstance(raw.get("questions"), list) else ():
        if not isinstance(question, dict):
            continue
        picked = chose.get(question.get("id")) if isinstance(question.get("id"), str) else None
        items.append((ask_kinds.declared(question) or "unlabeled", picked if isinstance(picked, bool) else None))
    waited = (answered - created if party == turn_source.PARTY_OWNER and answered is not None and answered >= created
              else None)
    return Card(topic=topic, created=created, party=party, waited=waited, harness=harness_of(raw.get("harness_id")),
                items=tuple(items))


def steer_of(raw: dict) -> Steer | None:
    """The ``Steer`` of a parsed supplement record that reached its turn (sent or read) and is the owner's own: by its
    message id (a queued message's and a supplement form's too, an edit of his), not one the Bridge sent itself."""
    at = epoch(raw.get("saved_at"))
    topic = raw.get("topic_id")
    if at is None or not isinstance(topic, str) or not topic or raw.get("status") not in ("sent", "read"):
        return None
    if deliveries.internal(raw):
        return None
    mid = raw.get("mid") if isinstance(raw.get("mid"), str) else ""
    for prefix in (deliveries.QUEUED_STEER, STEER_FORM):
        mid = mid.removeprefix(prefix)
    return Steer(topic=topic, at=at) if is_owner_direct_message_id(mid) else None


def owner_chats(state_dir: Path) -> frozenset:
    """The owner's own chats, as app/access.py ``top_level_allowed`` knows them: his primary space and his chat on each
    channel (core/owner_identity.py; owner-chat.json's chat when they name none, as an old bot-identity.json without the
    chat's owner leaves them) and his other accounts' (``OWNER_CHATS``); empty when the state directory names none."""
    identity = owner_identity.read_identity(state_dir)
    chats = {identity.primary_space, *(chat for _, chat in identity.channel_chats)} if identity else set()
    chats = {chat for chat in chats if chat} or {owner_identity.owner_space_of(state_dir)}
    accounts = read_object(Path(state_dir) / OWNER_CHATS).get("chats")
    chats |= set(accounts.values()) if isinstance(accounts, dict) else set()
    return frozenset(chat for chat in chats if isinstance(chat, str) and CHAT_ID.fullmatch(chat))


# -- reading -----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Found:
    """What was read: the turns (by job id), the topics that began before the turns read, (topic, job id, when it last
    changed) of the turns jobs/.index knows and were not read (``earlier``: the turn before a follow-up), the cards and
    supplements, how the job records were found and how many chats the owner has on record (0: none, every topic is a
    group's)."""
    turns: tuple
    before: frozenset
    earlier: tuple
    cards: tuple
    steers: tuple
    found_by: str
    owner_chats: int


def _parse(folder: Path, names, parse, reads: Reads) -> tuple:
    """(``parse`` of each named JSON record of ``folder`` that is not None, how many were not JSON objects)."""
    bad = []

    def one(name):
        try:
            raw = json.loads(state_router.read_text(folder / name))
        except FileNotFoundError:  # Archived or replaced since it was listed.
            return None
        except (OSError, ValueError):
            bad.append(name)
            return None
        if not isinstance(raw, dict):
            bad.append(name)
            return None
        return parse(raw)
    return reads.run(names, one), len(bad)


def _written(folder: Path, since: float, reads: Reads) -> tuple:
    """(the names of ``folder``'s records whose mtime is ``since`` or later, less deliveries.CLOCK_SLACK: a network
    disk keeps its own clock; what kept the folder from being listed, in words). In DB mode the folder is the 状态服务's
    rows, each one's last write standing for its mtime."""
    routed = state_router.list_routed_directory(folder, columns="summary")
    if routed is not None:
        return reads.run([path.name for path, _row in routed], lambda name: name if state_router.mtime(
            folder / name) >= since - deliveries.CLOCK_SLACK else None), []
    try:
        listed = [name for name in os.listdir(folder) if name.endswith(".json") and not name.startswith(".")]
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        return [], [f"{folder.name} 目录列不出（{type(exc).__name__}）"]

    def fresh(name):
        try:
            return name if os.stat(folder / name).st_mtime >= since - deliveries.CLOCK_SLACK else None
        except FileNotFoundError:
            return None
    return reads.run(listed, fresh), []


def _unread(index: dict | None, read: set) -> tuple:
    """(the topics of jobs/.index's entries not read: changed before the window, so made before it too; (topic, job id,
    when it last changed) of those that say both)."""
    entries = index.get("entries") if index else None
    topics, ends = set(), []
    for name, row in entries.items() if isinstance(entries, dict) else ():
        fields = row[1] if isinstance(row, list) and len(row) == 2 and isinstance(row[1], dict) else {}
        topic, job_id, ended = fields.get("topic_id"), fields.get("job_id"), epoch(fields.get("updated_at"))
        if name in read or not isinstance(topic, str):
            continue
        topics.add(topic)
        if isinstance(job_id, int) and not isinstance(job_id, bool) and ended is not None:
            ends.append((topic, job_id, ended))
    return topics, tuple(ends)


def read(state_dir: Path, since: float, reads: Reads, index: dict | None) -> tuple:
    """(the ``Found`` of ``state_dir`` since ``since``, what kept some from being read, in words). ``index``: jobs/.index
    as read (None: not there or not JSON). The turns are all those read, made before ``since`` too: with the index's
    other entries, the turn before a follow-up early in the window."""
    state_dir = Path(state_dir)
    chats = owner_chats(state_dir)
    folder = state_dir / "jobs"
    names, how, notes = job_names(folder, since, reads, index)
    turns, bad = _parse(folder, names, lambda raw: turn_of(raw, chats), reads)
    notes += [f"{bad} 份任务记录读不出"] if bad else []
    # A topic began before the window when it has a record made before it: one the index says changed before it (so
    # not read), one archived, or one read that was made before it and changed since.
    older, earlier = _unread(index, set(names)) if how == "index" else (set(), ())
    before = job_archive.archived_topic_ids(state_dir) | {turn.topic for turn in turns if turn.created < since} | older
    if how == "mtime":
        notes.append("jobs/.index 用不了，按修改时间找的记录：近两周又动过的老话题可能被算成新开")
    if not chats:
        notes.append("没登记你的私聊会话（owner-identity.json、owner-chat.json），话题都算进了群聊")
    found = {}
    for part, parse, what in (("questions", card_of, "问题卡"), ("interaction-deliveries", steer_of, "补充")):
        written, problems = _written(state_dir / part, since, reads)
        found[part], bad = _parse(state_dir / part, written, parse, reads)
        notes += problems + ([f"{bad} 份{what}记录读不出"] if bad else [])
    return Found(turns=tuple(sorted(turns, key=lambda turn: turn.job_id)), before=frozenset(before), earlier=earlier,
                 cards=tuple(card for card in found["questions"] if card.created >= since),
                 steers=tuple(steer for steer in found["interaction-deliveries"] if steer.at >= since),
                 found_by=how, owner_chats=len(chats)), notes


# -- counting ----------------------------------------------------------------------------------------------------------

def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _minutes(waits: list, at: float) -> float | None:
    """The ``at`` quantile of ``waits`` (seconds, sorted), in minutes; None for none."""
    return round(waits[min(len(waits) - 1, int(len(waits) * at))] / 60, 1) if waits else None


class Tally:
    """The counts of a ``Found`` over any window: each topic's first turn, chat and turns are worked out once."""

    def __init__(self, found: Found) -> None:
        self.found = found
        self.by_topic = defaultdict(list)
        for turn in found.turns:
            self.by_topic[turn.topic].append(turn)
        self.first = {topic: turns[0].job_id for topic, turns in self.by_topic.items() if topic not in found.before}
        self.private = {topic: turns[0].private for topic, turns in self.by_topic.items()}
        self.ends = defaultdict(list)  # Topic -> (job id, when it last changed) of each turn known, read or not, sorted.
        for turn in found.turns:
            self.ends[turn.topic].append((turn.job_id, turn.ended))
        for topic, job_id, ended in found.earlier:
            self.ends[topic].append((job_id, ended))
        for ends in self.ends.values():
            ends.sort()

    def source(self, turn: Turn) -> str:
        """What ``turn`` was: a source of SOURCES (the owner stepped in), a launch of LAUNCHES (``launch-`` and its
        kind: the topic's first turn), or '' (the machine's own: a lead's next step, a wake, a schedule)."""
        if turn.how == ANSWER:
            return "answer"
        if self.first.get(turn.topic) == turn.job_id:
            return f"launch-{LAUNCH[turn.how]}" if turn.how in LAUNCH else ""
        return LATER.get(turn.how, "")

    def topics(self, lo: float, hi: float, private: bool) -> dict:
        """Topic -> Counter of its sources (and ``turns``) in [lo, hi), of the owner's chats or of groups."""
        per = defaultdict(Counter)
        for turn in self.found.turns:
            if not (lo <= turn.created < hi and is_work(turn.topic) and self.private[turn.topic] == private):
                continue
            what = self.source(turn)
            counts = per[turn.topic]
            counts["turns"] += 1
            if what:
                counts[what] += 1
            if turn.stopped:
                counts["stop"] += 1
        for steer in self.found.steers:
            if lo <= steer.at < hi and steer.topic in per:
                per[steer.topic]["steer"] += 1
        return per

    @staticmethod
    def shares(per: dict) -> dict:
        touched = sum(any(counts[source] for source in SOURCES) for counts in per.values())
        strict = sum(any(counts[source] for source in STRICT) for counts in per.values())
        return {"active": len(per), "touched": touched, "share": _share(touched, len(per)), "strict_touched": strict,
                "strict_share": _share(strict, len(per))}

    def window(self, lo: float, hi: float) -> dict:
        per = self.topics(lo, hi, True)
        turns = sum(counts["turns"] for counts in per.values())
        human = sum(counts["followup"] + counts["answer"] for counts in per.values())
        return {**self.shares(per),
                "by_source": {source: {"events": sum(counts[source] for counts in per.values()),
                                       "topics": sum(1 for counts in per.values() if counts[source])}
                              for source in SOURCES},
                "launches": {kind: sum(counts[f"launch-{kind}"] for counts in per.values()) for kind in LAUNCHES},
                "turns": turns, "human_turns": human, "human_turn_share": _share(human, turns),
                "group": self.shares(self.topics(lo, hi, False)), "rooms": self.rooms(lo, hi),
                "questions": self.questions(lo, hi), "followup": self.followup(lo, hi, per),
                "by_harness": self.by_harness(lo, hi, per)}

    def rooms(self, lo: float, hi: float) -> dict:
        turns = [turn for turn in self.found.turns if lo <= turn.created < hi and not is_work(turn.topic)]
        return {"owner_messages": sum(turn.how == OWNER for turn in turns),
                "answers": sum(turn.how == ANSWER for turn in turns),
                "steers": sum(lo <= steer.at < hi and not is_work(steer.topic) for steer in self.found.steers)}

    def questions(self, lo: float, hi: float) -> dict:
        cards = [card for card in self.found.cards if lo <= card.created < hi]
        kinds = {kind: Counter() for kind in QUESTION_KINDS}
        for card in cards:
            for kind, chose in card.items:
                kinds[kind]["items"] += 1
                kinds[kind]["chose_rec" if chose else "not_rec"] += chose is not None
        chose = sum(row["chose_rec"] for row in kinds.values())
        said = chose + sum(row["not_rec"] for row in kinds.values())
        waits = sorted(card.waited for card in cards if card.waited is not None)
        return {"cards": len(cards), "items": sum(row["items"] for row in kinds.values()),
                "work_cards": sum(is_work(card.topic) for card in cards),
                "room_cards": sum(not is_work(card.topic) for card in cards),
                "chose_rec_share": _share(chose, said),
                "by_kind": {kind: {"items": row["items"], "chose_rec": row["chose_rec"], "not_rec": row["not_rec"]}
                            for kind, row in kinds.items()},
                "answered_by": {party: sum(card.party == party for card in cards) for party in PARTIES},
                "wait": {"answered": len(waits), "p50_min": _minutes(waits, 0.5), "p90_min": _minutes(waits, 0.9),
                         "hours": round(sum(waits) / 3600, 1), "over_30min": sum(wait > 1800 for wait in waits),
                         "over_2h": sum(wait > 7200 for wait in waits)}}

    def followup(self, lo: float, hi: float, per: dict) -> dict:
        """The follow-ups of the owner's chats in [lo, hi): how long after the topic's turn before, how many topics."""
        gaps, counts = Counter(), Counter()
        for topic in per:
            ends = self.ends[topic]
            for turn in self.by_topic[topic]:
                if not lo <= turn.created < hi or self.source(turn) != "followup":
                    continue
                counts[topic] += 1
                at = bisect.bisect_left(ends, (turn.job_id,))
                gap = turn.created - ends[at - 1][1] if at else None
                if gap is None or gap < 0:  # The turn before not known, or changed after he wrote.
                    gaps["unknown"] += 1
                else:
                    gaps[next((name for name, limit in GAPS if gap < limit), "ge1d")] += 1
        ranked = sorted(counts.values(), reverse=True)
        return {"total": sum(ranked), "topics": len(ranked),
                "top10_share": _share(sum(ranked[:TOP_TOPICS]), sum(ranked)),
                "topics_10plus": sum(count >= MANY_FOLLOWUPS for count in ranked),
                "gap": {name: gaps[name] for name in (*(name for name, _ in GAPS), "ge1d", "unknown")}}

    def by_harness(self, lo: float, hi: float, per: dict) -> dict:
        """Of the owner's chats' work topics in [lo, hi), per Harness: its turns and question cards, and the topics
        it ran most turns of (``topics``) with those the owner stepped into (``touched``)."""
        turns, cards, topics, touched = Counter(), Counter(), Counter(), Counter()
        for topic, counts in per.items():
            ran = Counter(turn.harness for turn in self.by_topic[topic] if lo <= turn.created < hi)
            turns.update(ran)
            most = ran.most_common(1)[0][0]
            topics[most] += 1
            touched[most] += any(counts[source] for source in SOURCES)
        for card in self.found.cards:
            if lo <= card.created < hi and card.topic in per:
                cards[card.harness] += 1
        return {name: {"turns": turns[name], "cards": cards[name], "topics": topics[name], "touched": touched[name]}
                for name in sorted(turns | cards)}


# -- the part ----------------------------------------------------------------------------------------------------------

def midnight(day: dt.date) -> float:
    return dt.datetime(day.year, day.month, day.day, tzinfo=ZONE).timestamp()


def windows(now: float) -> dict:
    """name -> (first day, last day) of ``yesterday``, ``last7`` and ``prev7``: whole China days before ``now``'s."""
    today = dt.datetime.fromtimestamp(now, ZONE).date()
    day = dt.timedelta(days=1)
    return {"yesterday": (today - day, today - day), "last7": (today - DAYS * day, today - day),
            "prev7": (today - 2 * DAYS * day, today - (DAYS + 1) * day)}


def part(state_dir: Path, now: float, reads: Reads, index: dict | None) -> dict:
    """The 人参与率 part of ``state_dir``'s health report for the whole days before ``now``: counts, shares and names of
    a known set only, JSON-ready. ``reads``: the scan's, its time limit shared; ``index``: jobs/.index as the scan read
    it."""
    spans = windows(now)
    started, unread, failed = time.monotonic(), reads.unread, reads.failed
    found, notes = read(Path(state_dir), midnight(spans["prev7"][0]), reads, index)
    unread, failed = reads.unread - unread, reads.failed - failed
    if unread:
        notes.append(f"{unread} 份记录到读取时限还没读完，计数偏少")
    if failed:
        notes.append(f"{failed} 份记录读的时候出错（{reads.error}），没算进来")
    tally = Tally(found)
    out = {name: {"from": first.isoformat(), "to": last.isoformat(), "days": (last - first).days + 1,
                  **tally.window(midnight(first), midnight(last + dt.timedelta(days=1)))}
           for name, (first, last) in spans.items()}
    first = spans["last7"][0]
    daily = []
    for offset in range(DAYS):
        day = first + dt.timedelta(days=offset)
        lo = midnight(day)
        daily.append({"date": day.isoformat(), **tally.shares(tally.topics(lo, midnight(day + dt.timedelta(days=1)),
                                                                           True))})
    change = {key: (round(out["last7"][key] - out["prev7"][key], 4)
                    if out["last7"][key] is not None and out["prev7"][key] is not None else None)
              for key in ("share", "strict_share")}
    return {"version": VERSION, "date": dt.datetime.fromtimestamp(now, ZONE).date().isoformat(),
            "owner_chat_known": found.owner_chats > 0,
            "windows": out, "daily": daily, "change": change,
            "read": {"found_by": found.found_by, "turns": len(found.turns), "cards": len(found.cards),
                     "steers": len(found.steers), "unread": unread, "failed": failed,
                     "seconds": round(time.monotonic() - started, 1)},
            "notes": notes}


def scan(state_dir: Path, now: float | None = None, read_seconds: float = READ_SECONDS) -> dict:
    """``part`` alone (``scripts/daily_health_scan.py --attention-only``): its reads under a time limit of their own."""
    return part(state_dir, time.time() if now is None else now, Reads(read_seconds),
                read_json(Path(state_dir) / "jobs" / ".index"))
