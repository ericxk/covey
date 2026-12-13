"""托管小结 (docs/usage.md 托管小结): once a stretch of 托管 is over, or a topic's cards stopped going on in it, the owner is told
in one compact card what went on by itself meanwhile; this module keeps its ledger and says when a recap is due, the Bridge's
thread (app/panels/autonomy_recap.py) looks every half minute, builds the card and sends it.

- A stretch: from the first look that finds a window open for some topic (core/night_auto_advance.py ``timed``: the temporary
  window, a 托管时段) to the first that finds none (it ended, was ended, or 全部暂停). Its recap covers (since, until]: from its
  start, or the last recap of it. A Bridge down meanwhile answers nothing, so nothing is missed by starting at its first look.
  It ends at the end it was to have (``ends``, as the last look that found it open read it: a temporary window made longer
  meanwhile included) when that came before the look that finds it over, a few seconds late or after a restart: nothing
  goes on after a window's end, and the 早晚汇总 at that very time lists the same cards. Ended early (全部暂停, the temporary
  window closed), it ends at that look; so it does when a card went on or a topic was stopped after that end (``late``: the
  window was made longer between two looks, or after the last one, and closed again before the next), so the recap lists
  what went on then and no 早晚汇总 of that end is taken to have said it.
- A fuse: a pending card of a topic its cap or 信任's hours stopped (night_auto_advance.py FUSED) since the stretch began
  (``began``, kept apart from ``since``: the watcher writes a card's FUSED with the time its look began, seconds before the
  card is written, so one a recap of the stretch came between is still this stretch's) makes a recap due at once, with
  what went on so far, the topic named; the next covers from then. A topic is named once a stretch: its next cards are
  stopped too, and say so on themselves.
- Due in the quiet hours (core/quiet_hours.py), a recap is held, the ones due meanwhile merged into it (``Held.quiet``), and
  goes once they are over; the 早晚汇总 that comes then lists the same cards, so the thread does not send one it covers
  (合入早报: app/panels/autonomy_recap.py ``digest_says``).
- Nothing went on and no topic stopped: nothing is sent; a recap is told (``claim``) all the same.
- AGENTS.md rule 1: ``claim`` takes the held recap under the ledger's lock and notes it told before the card goes, outside it;
  a send that failed outright gives it back (``release``), one that may have gone out stays told: never sent twice, a restart
  of the Bridge included.

Standard library and core modules only."""
from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path

from covey.core.locks import resource_lock
from covey.core.state import read_for_write, read_object, write_json

# <state>/: {since, began, open, ends, fused: {topic: at}, held: Held, told: [{since, until, at, how}]}.
FILE = "autonomy-recap.json"
TOLD_KEPT = 20  # Recaps the ledger remembers (for a look at what went out).
SENT, EMPTY, DIGEST = "sent", "empty", "digest"  # How a recap was told: its card went, nothing to say, the 早晚汇总 said it.


@dataclasses.dataclass(frozen=True)
class Held:
    """A recap due and not told yet: the span it covers (epoch seconds), the topics a fuse stopped in it and why ((topic,
    why) pairs, in order) and whether it was due in the quiet hours (then the 早晚汇总 may say it instead)."""
    since: float
    until: float
    fuses: tuple = ()
    quiet: bool = False


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def number(raw) -> float | None:
    return float(raw) if type(raw) in (int, float) else None


def held_of(raw) -> Held | None:
    """The ledger's ``held`` as Held; None for none or one that does not read (a hand edit)."""
    if not isinstance(raw, Mapping) or number(raw.get("since")) is None or number(raw.get("until")) is None:
        return None
    fuses = tuple((str(pair[0]), str(pair[1])) for pair in raw.get("fuses") or ()
                  if isinstance(pair, (list, tuple)) and len(pair) == 2)
    return Held(number(raw["since"]), number(raw["until"]), fuses, raw.get("quiet") is True)


def held_json(held: Held | None):
    return None if held is None else {**dataclasses.asdict(held), "fuses": [list(pair) for pair in held.fuses]}


def merged(first: Held | None, second: Held) -> Held:
    """``second`` with ``first`` (held before it) taken in: the span of both, their fuses (a topic once), quiet when either
    was."""
    if first is None:
        return second
    fuses = dict(first.fuses)
    fuses.update((topic, why) for topic, why in second.fuses if topic not in fuses)
    return Held(min(first.since, second.since), max(first.until, second.until), tuple(fuses.items()),
                first.quiet or second.quiet)


def planned_end(state_dir) -> float | None:
    """The end the last look read for the stretch open (the ledger's ``ends``, read without its lock: only the recap's
    thread writes it), None for none: where ``step`` ends it unless something went on after it (``late``)."""
    return number(read_object(path(state_dir)).get("ends"))


def step(data, opened, fuses, now, quiet, ends=None, late=False) -> dict:
    """The ledger ``data`` moved on to a look at ``now``: ``opened`` whether a window is open, ``fuses`` {topic: (at, why)} of
    the pending cards a fuse stopped (FUSED), ``quiet`` whether ``now`` is in the quiet hours, ``ends`` when the windows open
    are to end (core/night_auto_advance.py ``timed_end``; None when not known), ``late`` whether a card went on or a topic
    was stopped after the end the last look read (``planned_end``). A stretch begins (``began``, and ``since``: where the
    next recap starts), goes on, or ends with a recap due: at the end the last look read for it when that is past and
    nothing went on after it, else now (ended early, or made longer unseen); a fuse since it began of a topic not named yet
    in it makes one due at once. A recap due is merged into ``held``."""
    since, began, was_open = number(data.get("since")), number(data.get("began")), data.get("open") is True
    planned = number(data.get("ends"))
    named = dict(data["fused"]) if isinstance(data.get("fused"), Mapping) else {}
    held = held_of(data.get("held"))
    if opened and since is None:
        since = now
    if began is None:
        began = since
    fresh = {topic: why for topic, (at, why) in sorted(fuses.items(), key=lambda item: item[1][0])
             if topic not in named and began is not None and at >= began}
    due = None
    if opened and fresh:
        due, since = Held(since, now, tuple(fresh.items()), quiet), now
        named.update(dict.fromkeys(fresh, now))
    elif not opened and (was_open or since is not None):
        until = planned if planned is not None and since is not None and since <= planned < now and not late else now
        due, since, began, named = Held(since if since is not None else until, until, tuple(fresh.items()), quiet), None, None, {}
    if due is not None:
        held = merged(held, due)
    return {**data, "since": since, "began": began, "open": opened, "ends": ends if opened else None, "fused": named,
            "held": held_json(held)}


def advance(state_dir, opened, fuses, now, quiet, ends=None, late=False) -> Held | None:
    """``step`` written under the ledger's lock: the recap held now (None for none). core/state.py Unreadable (nothing
    written) when the ledger is there and cannot be read now."""
    with resource_lock("autonomy-recap", str(path(state_dir))):
        data = read_for_write(path(state_dir))
        after = step(data, opened, fuses, now, quiet, ends, late)
        if after != data:
            write_json(path(state_dir), after, ensure_ascii=False, indent=1)
    return held_of(after.get("held"))


def claim(state_dir, held: Held, now, how=SENT) -> bool:
    """``held`` taken out of the ledger and noted told at ``now`` (``how``: SENT, the card goes next, outside the lock; EMPTY;
    DIGEST), under its lock, only while the ledger still holds it as read (another recap merged in meanwhile is the next
    look's); whether it was."""
    with resource_lock("autonomy-recap", str(path(state_dir))):
        data = read_for_write(path(state_dir))
        if held_of(data.get("held")) != held:
            return False
        told = [row for row in data.get("told") or () if isinstance(row, Mapping)]
        told.append({"since": held.since, "until": held.until, "at": now, "how": how})
        write_json(path(state_dir), {**data, "held": None, "told": told[-TOLD_KEPT:]}, ensure_ascii=False, indent=1)
    return True


def release(state_dir, held: Held, at) -> None:
    """``held``, claimed at ``at``, given back (its card failed outright): merged into what is held since, its note of told
    taken out, so the next look sends it."""
    with resource_lock("autonomy-recap", str(path(state_dir))):
        data = read_for_write(path(state_dir))
        told = [row for row in data.get("told") or () if isinstance(row, Mapping)
                and not (row.get("at") == at and row.get("since") == held.since and row.get("until") == held.until)]
        write_json(path(state_dir), {**data, "held": held_json(merged(held_of(data.get("held")), held)), "told": told},
                   ensure_ascii=False, indent=1)
