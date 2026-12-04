"""The hard limits that keep members from talking among themselves without end (docs/architecture.md 讨论组与认领 · 防循环),
counted by machine, never left to a prompt. A round begins with each message a person sends (``begin``: the counts start
over) and holds in one scope: a 讨论组 (its id) or the room of a chat (``room_scope``, 接力 in the web page's 大厅).

- MAX_HOPS: members handing on to each other (a member's reply that @s another, 接力's next speaker) in one round.
- PER_MEMBER: what one member says in one round; PER_ROUND: what all of them say.
- A round that reaches a limit is PAUSED with its reason (``check`` says which before the speech, ``pause_words`` says it in
  the conversation: paused, a reply goes on); one the owner stops is STOPPED, the chain under it with it (``stop``).
  Nothing is dropped without a word.

The record, <state>/discussions/rounds/<scope>.json, is written in the Bridge's process under the scope's lock.
Standard library and core/ only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import time
from pathlib import Path

from covey.core.locks import resource_lock
from covey.core.state import ensure_private_dir, read_for_write, read_object, write_json

MAX_HOPS = 3
PER_MEMBER = 2
PER_ROUND = 6

OPEN, PAUSED, STOPPED = "open", "paused", "stopped"
ROUND_TRANSITIONS = {OPEN: {PAUSED, STOPPED}, PAUSED: {STOPPED}, STOPPED: set()}
# Why a speech may not go on (``check``).
HOPS, MEMBER_LIMIT, ROUND_LIMIT = "hops", "member_limit", "round_limit"
PAUSE_WORDS = {
    HOPS: "负责人之间这一轮已经接了 {hops} 次，先暂停在这里；你回复一句就接着来。",
    MEMBER_LIMIT: "{name} 这一轮已经说了 {n} 次，先暂停在这里；你回复一句就接着来。",
    ROUND_LIMIT: "这一轮负责人们已经说了 {total} 次，先暂停在这里；你回复一句就接着来。",
}
STOP_WORDS = "已停止这一轮：后面排着的负责人不再接手。要接着聊就再发一条消息。"
SCOPE_RE = re.compile(r"[0-9a-z][0-9a-z-]{0,63}")


@dataclasses.dataclass(frozen=True)
class Round:
    number: int = 0
    root: str = ""  # The message id of the person's message that began it.
    state: str = OPEN
    hops: int = 0
    speaks: tuple = ()  # ((member, times), ...) in the order they first spoke.
    total: int = 0
    reason: str = ""  # PAUSED: HOPS, MEMBER_LIMIT or ROUND_LIMIT; STOPPED: who stopped it.
    at: float = 0.0

    def times(self, member) -> int:
        return dict(self.speaks).get(member, 0)


@dataclasses.dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str = ""  # '' ok; HOPS, MEMBER_LIMIT, ROUND_LIMIT, PAUSED or STOPPED.
    last: bool = False  # This is the member's last speech of the round: it should wrap up.


def room_scope(chat_id) -> str:
    """The scope of the web page's 大厅 of ``chat_id`` (its 接力)."""
    return "room-" + hashlib.sha256(f"room\0{chat_id}".encode("utf-8")).hexdigest()[:16]


def begin(current, root, now=None) -> Round:
    """The round a person's message ``root`` begins (every count at 0); the same one again for the same message (a
    replay)."""
    now = time.time() if now is None else now
    if current.root == root and root:
        return current
    return Round(current.number + 1, str(root or ""), OPEN, at=now)


def check(current, member, hop=False) -> Verdict:
    """Whether ``member`` may speak once more in ``current`` (``hop``: handed on by another member)."""
    if current.state != OPEN:
        return Verdict(False, current.state)
    if hop and current.hops >= MAX_HOPS:
        return Verdict(False, HOPS)
    if current.times(member) >= PER_MEMBER:
        return Verdict(False, MEMBER_LIMIT)
    if current.total >= PER_ROUND:
        return Verdict(False, ROUND_LIMIT)
    return Verdict(True, last=current.times(member) + 1 >= PER_MEMBER or current.total + 1 >= PER_ROUND)


def spoke(current, member, *, hop=False, now=None) -> Round:
    """``current`` once ``member`` was asked to speak (counted before the turn runs: a turn that fails still counted)."""
    now = time.time() if now is None else now
    counts = dict(current.speaks)
    counts[member] = counts.get(member, 0) + 1
    return dataclasses.replace(current, hops=current.hops + (1 if hop else 0), speaks=tuple(counts.items()),
                               total=current.total + 1, at=now)


def moved(current, to, reason, now=None) -> Round:
    """``current`` PAUSED or STOPPED with ``reason``; ValueError for a move ROUND_TRANSITIONS has not."""
    if to not in ROUND_TRANSITIONS.get(current.state, ()):
        raise ValueError(f"{current.state!r} → {to!r} is not a transition")
    return dataclasses.replace(current, state=to, reason=str(reason or ""), at=time.time() if now is None else now)


def pause_words(current, reason, name="") -> str:
    return PAUSE_WORDS[reason].format(hops=current.hops, name=name or "这位负责人", n=PER_MEMBER, total=current.total)


# The record ------------------------------------------------------------------------------------------------------------

def _path(state, scope) -> Path:
    if not isinstance(scope, str) or not SCOPE_RE.fullmatch(scope):
        raise ValueError(f"not a scope: {scope!r}")
    return Path(state) / "discussions" / "rounds" / f"{scope}.json"


def _round(data) -> Round:
    if not isinstance(data, dict) or data.get("state") not in ROUND_TRANSITIONS:
        return Round()
    try:
        speaks = tuple((str(key), int(value)) for key, value in data.get("speaks") or ())
        return Round(int(data.get("number") or 0), str(data.get("root") or ""), data["state"], int(data.get("hops") or 0),
                     speaks, int(data.get("total") or 0), str(data.get("reason") or ""), float(data.get("at") or 0))
    except (TypeError, ValueError):
        return Round()


def read(state, scope) -> Round:
    """The scope's round now (an empty OPEN one when there was none)."""
    return _round(read_object(_path(state, scope)))


def change(state, scope, edit) -> Round:
    """``edit(round)`` (a Round) written under the scope's lock; the round after."""
    path = _path(state, scope)
    with resource_lock("discussion-round", scope):
        current = _round(read_for_write(path))
        changed = edit(current)
        if changed != current:
            ensure_private_dir(path.parent)
            write_json(path, {**dataclasses.asdict(changed), "speaks": [list(pair) for pair in changed.speaks]},
                       ensure_ascii=False, indent=1)
    return changed
