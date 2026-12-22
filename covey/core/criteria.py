"""A topic's completion criteria (完成标准): 1 to MAX_ITEMS short lines saying when its work is done, kept in its
topic.json (KEY). The butler gives them when it opens the topic (topic_start ``criteria``) and changes them when the
owner says so (topic_send ``criteria``, app/butler/butler_topics.py); a Q&A topic carries none. Each turn of a topic that has
them is told them (``note``, after its checkpoint file, app/turns/runs.py) and marks each in its checkpoint (``marks``:
满足 / 没满足 / 没查); its answer card shows only the ones not met (``unmet``, cards/answer_card.py criteria_element).
A topic without criteria, and every turn of it, is as before. The Bridge adds one line of its own past MAX_ITEMS when a
problem has come back often enough (core/rework.py GUARD_LINE, ``ask_guard``): 满足 only with evidence that names a test, a
check or why there is none; without it the lead's receipt says so, and once a turn met it it is taken away
(``end_guard``)."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from covey.core import limits, rework
from covey.core.locks import LOCK
from covey.core.state import epoch_seconds, read_for_write, read_object, write_json
from covey.core.topics import topic_file

KEY = "criteria"
GUARD_AT = "guard_at"  # Beside it in topic.json: when the GUARD_LINE was asked for, [first, last] (``guard_asked``).
MAX_ITEMS = limits.CRITERIA_MAX
ITEM_CHARS = 80
MET, UNMET, UNCHECKED = "满足", "没满足", "没查"
STATES = (MET, UNMET, UNCHECKED)
EVIDENCE_CHARS = 120
PROOF_CHARS = 2000  # Of an evidence looked through for what the GUARD_LINE asks: the name may come late in it.
MARKER = re.compile(r"^(?:[-•·*]|\d{1,2}[.、)）])\s*")  # A list's own marker before a line ("1. ", "- ").

RULE = ("完成标准（这件事做到这些才算完，这一轮结束前逐条核对）：\n{items}\n"
        '在检查点写 criteria：[{{"item":"标准原文","state":"满足|没满足|没查","evidence":"一句依据：跑了什么、看到什么"}}]，'
        "每条一项；没实际查过的写“没查”，别把推断写成满足。")


def _line(value, limit) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def clean(raw, most=MAX_ITEMS) -> list | None:
    """A call's ``criteria`` as at most ``most`` lines of at most ITEM_CHARS each, empty and repeated ones left out:
    a list of texts, or one text a line each. None when it is neither (the call gave none)."""
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        return None
    items = []
    for value in raw:
        line = MARKER.sub("", _line(value, ITEM_CHARS)).strip()
        if line and line not in items:
            items.append(line)
    return items[:most]


def of_topic(topic) -> list:
    """The criteria of a topic.json's data ``topic``; [] for none."""
    found = clean((topic or {}).get(KEY), MAX_ITEMS + 1) if isinstance(topic, dict) else None  # The GUARD_LINE past them.
    return found or []


def _asked(topic) -> tuple | None:
    """When a topic.json's data ``topic`` had its GUARD_LINE asked for: (first, last), None without the line."""
    if not any(map(rework.is_guard, of_topic(topic))):
        return None
    at = topic.get(GUARD_AT)
    return tuple(at) if isinstance(at, list) and len(at) == 2 and all(isinstance(each, int) for each in at) else (0, 0)


def of_turn(topic, queued_at) -> list:
    """The criteria a turn of ``topic`` (a topic.json's data) queued at ``queued_at`` (its record's created_at) is held to:
    all but a GUARD_LINE first asked for since, which it was not told. A turn that names no time is held to all."""
    asked, queued = _asked(topic), epoch_seconds(queued_at)
    late = asked is not None and queued is not None and asked[0] > queued
    return [item for item in of_topic(topic) if not (late and rework.is_guard(item))]


def _topic(state_dir, topic_id) -> dict:
    """The topic's topic.json; {} for none or one that cannot be read."""
    if not topic_id or "/" in str(topic_id) or str(topic_id).startswith("."):
        return {}
    try:
        return read_object(Path(state_dir) / "topics" / str(topic_id) / "topic.json")
    except (OSError, ValueError, TypeError):
        return {}


def read(state_dir, topic_id, queued_at=None) -> list:
    """The criteria of the topic ``topic_id``, with ``queued_at`` those its turn of that time is held to (``of_turn``); []
    for none or a topic.json that cannot be read."""
    return of_turn(_topic(state_dir, topic_id), queued_at)


def guard_asked(state_dir, topic_id) -> tuple | None:
    """When the topic's GUARD_LINE was asked for, the first time and the last since it was met; None without the line."""
    return _asked(_topic(state_dir, topic_id))


def _edit(state_dir, topic_id, change) -> bool:
    """``change(data)`` made to the topic's topic.json under LOCK, and whether it was: its answer, False with no such
    topic. An unreadable topic.json raises core/state.py Unreadable (an OSError)."""
    path = topic_file(Path(state_dir), topic_id)
    with LOCK:
        data = read_for_write(path)
        if not data or not change(data):
            return False
        write_json(path, data, ensure_ascii=False, indent=2)
    return True


def set_guard(state_dir, topic_id, asked) -> bool:
    """The topic's GUARD_LINE as of ``asked`` (``guard_asked``), last among its criteria; None takes it away."""
    def change(data) -> bool:
        items = [item for item in of_topic(data) if not rework.is_guard(item)]
        data.pop(GUARD_AT, None)
        if asked is not None:
            items.append(rework.GUARD_LINE)
            data[GUARD_AT] = list(asked)
        data[KEY] = items
        if not items:
            del data[KEY]
        return True
    return _edit(state_dir, topic_id, change)


def ask_guard(state_dir, topic_id, at=None) -> bool:
    """The GUARD_LINE asked of the topic ``at`` (now): before the turn that is to meet it is queued. ``at`` 0: of the turn
    that is there already too, as the words that ask went into it. False with no such topic."""
    now = int(time.time() if at is None else at)  # Whole seconds, as a job's created_at.
    first, _ = guard_asked(state_dir, topic_id) or (now, now)
    return set_guard(state_dir, topic_id, (min(first, now), now))


def note(items) -> str:
    """The lines each turn of a topic with ``items`` is told, '' without."""
    if not items:
        return ""
    return RULE.format(items="\n".join(f"{index}. {item}" for index, item in enumerate(items, 1)))


def marks(cp, chars=EVIDENCE_CHARS) -> list:
    """The checkpoint's ``criteria`` as [(item, state, evidence)], an unknown state read as 没查, the evidence cut to
    ``chars``; [] without."""
    raw = cp.get(KEY) if isinstance(cp, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    found = []
    for entry in raw if isinstance(raw, list) else ():
        if not isinstance(entry, dict):
            continue
        state = _line(entry.get("state"), 8)
        found.append((_line(entry.get("item"), ITEM_CHARS), state if state in STATES else UNCHECKED,
                      _line(entry.get("evidence"), chars)))
    return found


PREFIX_CHARS = 8  # The fewest characters one item's words must share as the other's beginning to be taken for it.


def _words(text) -> str:
    """An item as marks are matched to it: spaces folded, a list marker and the "…" (or "...") of a clipped one left
    out."""
    text = MARKER.sub("", " ".join(str(text or "").split()))
    while text.endswith(("…", "...")):
        text = text[:-1] if text.endswith("…") else text[:-3]
    return text.strip()


def _begins(one, other) -> bool:
    """Whether the shorter of two items' words is the other's beginning: an item clipped to ITEM_CHARS when kept (``…``)
    and its mark written out whole, or clipped at another place."""
    short, long = sorted((one, other), key=len)
    return len(short) >= PREFIX_CHARS and long.startswith(short)


def unmet(items, cp) -> list:
    """[(state, item)] of each of the topic's ``items`` its turn's checkpoint ``cp`` does not mark 满足: 没满足, or 没查
    for one it marks so or not at all. A mark names its item by its words (``_words``: the same, else one the other's
    beginning, as a clipped item and its mark written whole); with as many marks as items, one no mark names takes the
    mark in its place when that mark names no item (a second mark of another item is not taken for it). The GUARD_LINE
    marked 满足 with evidence that names nothing (core/rework.py guarded_by) is 没满足."""
    found = marks(cp, PROOF_CHARS)
    words = [_words(item) for item, _, _ in found]
    free = list(range(len(found)))  # The marks not yet taken for an item.
    states = {}

    def take(index, mark):
        _, state, evidence = found[mark]
        empty = state == MET and rework.is_guard(items[index]) and not rework.guarded_by(evidence)
        states[index] = UNMET if empty else state
    mine = [_words(item) for item in items]
    for index in range(len(items)):
        # The last mark of an item counts, as a turn that marks one twice means its later word.
        taken = next((mark for mark in reversed(free) if mine[index] and words[mark] == mine[index]), None)
        if taken is not None:
            take(index, taken)
            free.remove(taken)
    # Then by beginnings, the pair sharing the most first: a short item that begins a longer one's words does not take
    # the longer one's mark.
    pairs = sorted(((min(len(mine[index]), len(words[mark])), mark, -index, index) for index in range(len(items))
                    for mark in free if index not in states and mine[index] and words[mark]
                    and _begins(mine[index], words[mark])), reverse=True)
    for _, mark, _, index in pairs:  # Of two marks of one item, the later; of two items, the first.
        if index not in states and mark in free:
            take(index, mark)
            free.remove(mark)
    if len(found) == len(items):
        # Only a mark that names no item at all: one of another item's (written twice) is not this one's.
        named = {mark for mark in free if words[mark] and any(
            one and (one == words[mark] or _begins(one, words[mark])) for one in mine)}
        for index in range(len(items)):
            if index not in states and index in free and index not in named:
                take(index, index)
    rows = []
    for index, item in enumerate(items):
        state = states.get(index, UNCHECKED)
        if state != MET:
            rows.append((state, item))
    return rows


def guard_unproved(cp) -> bool:
    """Whether the checkpoint ``cp`` marks the GUARD_LINE 满足 with evidence that names nothing (core/rework.py guarded_by)."""
    return any(rework.is_guard(item) and state == MET and not rework.guarded_by(evidence)
               for item, state, evidence in marks(cp, PROOF_CHARS))


GUARD_LATE = "late"


def end_guard(state_dir, topic_id, queued_at, cp) -> str:
    """What the turn queued at ``queued_at`` that ended with the checkpoint ``cp`` leaves of the topic's GUARD_LINE: '' (none,
    or met: then it is taken away, so the turns after it, which only land or sync the work, are not asked again; one
    asked for again since the turn was queued stays, it is the next one's), UNMET, or GUARD_LATE when it was first asked
    for since then and the turn does not meet it."""
    asked, queued = guard_asked(state_dir, topic_id), epoch_seconds(queued_at)
    if asked is None:
        return ""
    if not any(rework.is_guard(item) for _, item in unmet(read(state_dir, topic_id), cp)):
        if queued is None or asked[1] <= queued:
            set_guard(state_dir, topic_id, None)
        return ""
    return UNMET if queued is None or asked[0] <= queued else GUARD_LATE
