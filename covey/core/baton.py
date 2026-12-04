"""接力 (docs/architecture.md 讨论组与认领 · 接力): the members a message went to speak one after another, each on its own,
the next one reading what the one before it just said. One chain a message (``chain_id``), its states and its legs, and
the queue of a scope's chains (a 讨论组's, the web page's 大厅 of a chat: core/discussion_rounds.py scopes): one chain of a
scope runs at a time, in the order they came, so the members of one conversation speak in turn and never over each other.

- A chain is WAITING behind the one that runs, RUNNING, PAUSED (a limit of its round, core/discussion_rounds.py: a reply of
  a person goes on), DONE or STOPPED (the owner stopped it, or a message after its pause went elsewhere). CHAIN_TRANSITIONS
  only; an ended chain never goes back.
- Each member it reaches is a leg: QUEUED (its turn queued), then ENDED (it answered: ``summary`` the start of what it
  said, the next member's context), FAILED (its turn did not end well), EXPIRED (no end within LEG_SECONDS) or SKIPPED
  (its turn could not be queued). A leg past the first is a hop (one member handing on to the next).

Records: <state>/discussions/batons/<scope>.json, {"chains": [...]}, the ended ones beyond KEEP_ENDED dropped, oldest
first. Written in the Bridge's process under the scope's lock. Standard library and core/ only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import time
from pathlib import Path

from covey.core import discussion_rounds as rounds
from covey.core.locks import resource_lock
from covey.core.state import ensure_private_dir, read_for_write, read_object, write_json
from covey.core.text import cut

WAITING, RUNNING, PAUSED, DONE, STOPPED = "waiting", "running", "paused", "done", "stopped"
CHAIN_TRANSITIONS = {WAITING: {RUNNING, DONE, STOPPED}, RUNNING: {PAUSED, DONE, STOPPED}, PAUSED: {RUNNING, DONE, STOPPED},
                     DONE: set(), STOPPED: set()}
CHAIN_ENDED = frozenset(state for state, following in CHAIN_TRANSITIONS.items() if not following)
QUEUED, ENDED, FAILED, EXPIRED, SKIPPED = "queued", "ended", "failed", "expired", "skipped"
LEG_TRANSITIONS = {QUEUED: {ENDED, FAILED, EXPIRED}, ENDED: set(), FAILED: set(), EXPIRED: set(), SKIPPED: set()}
SUMMARY_CHARS = 800  # Of what a member said, handed to the next one.
LEG_SECONDS = 1800  # A member's turn not ended within this is given up (the chain goes on to the next one).
KEEP_ENDED = 20
MESSAGE_PREFIX = "baton-"  # The message ids of 接力's turns: the Bridge's own, no Feishu message has one.
SUPERSEDED = "superseded"  # A paused chain a later message went past.


@dataclasses.dataclass(frozen=True)
class Leg:
    member: str
    message_id: str
    state: str = QUEUED
    hop: bool = False
    queued_at: float = 0.0
    ended_at: float = 0.0
    summary: str = ""
    reason: str = ""


@dataclasses.dataclass(frozen=True)
class Chain:
    id: str
    scope: str
    chat_id: str
    root: str  # The person's message the chain answers.
    sender: str  # Who sent it (the person's id).
    words: str  # What the person said (and said again on a resume).
    order: tuple  # The members, in the order they speak.
    legs: tuple = ()
    state: str = WAITING
    reason: str = ""
    at: float = 0.0
    owner: bool = False  # The person is the owner: each member's turn is on the owner's own words.
    message: str = ""  # The message the words are ('' ``root``; an owner's 改派 answers it again under a root of its own).

    @property
    def ended(self) -> bool:
        return self.state in CHAIN_ENDED

    @property
    def current(self) -> Leg | None:
        """The leg whose turn runs now (QUEUED), None when there is none."""
        return self.legs[-1] if self.legs and self.legs[-1].state == QUEUED else None


def chain_id(scope, root) -> str:
    return hashlib.sha256(f"baton\0{scope}\0{root}".encode("utf-8")).hexdigest()[:24]


def leg_message(chain, number) -> str:
    """The message id of leg ``number`` (0 the first) of ``chain``'s turn."""
    return f"{MESSAGE_PREFIX}{chain.id}-{int(number)}"


def own_message(message_id) -> bool:
    return isinstance(message_id, str) and message_id.startswith(MESSAGE_PREFIX)


def new(scope, *, chat_id, root, sender, words, order, owner=False, message="", now=None) -> Chain:
    if not order:
        raise ValueError("a chain needs a member")
    return Chain(chain_id(scope, root), scope, str(chat_id or ""), str(root), str(sender or ""), str(words or ""),
                 tuple(dict.fromkeys(order)), state=WAITING, at=time.time() if now is None else now, owner=bool(owner),
                 message=str(message or root))


def moved(chain, to, reason="", now=None) -> Chain:
    """``chain`` in state ``to``; ValueError for a move CHAIN_TRANSITIONS has not."""
    if to not in CHAIN_TRANSITIONS.get(chain.state, ()):
        raise ValueError(f"{chain.state!r} → {to!r} is not a transition")
    return dataclasses.replace(chain, state=to, reason=str(reason or ""), at=time.time() if now is None else now)


def next_member(chain) -> tuple | None:
    """(member, hop) of the leg to start now, None when one runs or every member had its leg."""
    if chain.current is not None or len(chain.legs) >= len(chain.order):
        return None
    return chain.order[len(chain.legs)], bool(chain.legs)


def with_leg(chain, member, *, hop, now=None) -> Chain:
    """``chain`` with ``member``'s leg QUEUED (its turn's message id ``leg_message``)."""
    now = time.time() if now is None else now
    leg = Leg(member, leg_message(chain, len(chain.legs)), QUEUED, bool(hop), now)
    return dataclasses.replace(chain, legs=(*chain.legs, leg), at=now)


def skipped(chain, member, reason, *, hop, now=None) -> Chain:
    now = time.time() if now is None else now
    leg = Leg(member, leg_message(chain, len(chain.legs)), SKIPPED, bool(hop), now, now, reason=cut(reason, 120))
    return dataclasses.replace(chain, legs=(*chain.legs, leg), at=now)


def leg_moved(chain, to, *, summary="", reason="", now=None) -> Chain:
    """``chain`` with its current leg moved to ``to`` (ENDED with ``summary`` cut to SUMMARY_CHARS, FAILED or EXPIRED with
    ``reason``); ValueError when there is none or LEG_TRANSITIONS has not the move."""
    current = chain.current
    if current is None or to not in LEG_TRANSITIONS[current.state]:
        raise ValueError(f"no leg may go to {to!r}")
    now = time.time() if now is None else now
    leg = dataclasses.replace(current, state=to, ended_at=now, summary=cut(summary, SUMMARY_CHARS) if summary else "",
                              reason=cut(reason, 120))
    return dataclasses.replace(chain, legs=(*chain.legs[:-1], leg), at=now)


def resumed(chain, words, now=None) -> Chain:
    """A PAUSED ``chain`` going on after a person's reply ``words``: RUNNING, his words added to what it answers."""
    more = f"{chain.words}\n（用户接着说）{words}" if words else chain.words
    return dataclasses.replace(moved(chain, RUNNING, now=now), words=more)


def extended(chain, member, now=None) -> Chain:
    """``chain`` with ``member`` handed on to (a member's hand-on): one more in its order, a hop once it is reached."""
    return dataclasses.replace(chain, order=(*chain.order, member), at=time.time() if now is None else now)


def previous(chain) -> tuple:
    """((member, summary), ...) of the legs that ended with words, in order: what the next member reads."""
    return tuple((leg.member, leg.summary) for leg in chain.legs if leg.state == ENDED and leg.summary)


# The records -----------------------------------------------------------------------------------------------------------

def folder(state) -> Path:
    return Path(state) / "discussions" / "batons"


def _path(state, scope) -> Path:
    if not isinstance(scope, str) or not rounds.SCOPE_RE.fullmatch(scope):
        raise ValueError(f"not a scope: {scope!r}")
    return folder(state) / f"{scope}.json"


def _chain(row) -> Chain | None:
    if not isinstance(row, dict) or row.get("state") not in CHAIN_TRANSITIONS:
        return None
    try:
        legs = tuple(Leg(str(leg["member"]), str(leg["message_id"]), leg["state"], bool(leg.get("hop")),
                         float(leg.get("queued_at") or 0), float(leg.get("ended_at") or 0), str(leg.get("summary") or ""),
                         str(leg.get("reason") or ""))
                     for leg in row.get("legs") or () if isinstance(leg, dict) and leg.get("state") in LEG_TRANSITIONS)
        return Chain(str(row["id"]), str(row["scope"]), str(row.get("chat_id") or ""), str(row["root"]),
                     str(row.get("sender") or ""), str(row.get("words") or ""), tuple(str(m) for m in row["order"]),
                     legs, row["state"], str(row.get("reason") or ""), float(row.get("at") or 0), bool(row.get("owner")),
                     str(row.get("message") or row["root"]))
    except (KeyError, TypeError, ValueError):
        return None


def read(state, scope) -> list:
    """The scope's chains, oldest first."""
    rows = read_object(_path(state, scope)).get("chains") or ()
    return [chain for chain in (_chain(row) for row in rows) if chain is not None]


def scopes(state) -> list:
    """The scopes that have a chain record."""
    try:
        return sorted(name[:-5] for name in os.listdir(folder(state)) if name.endswith(".json"))
    except OSError:
        return []


def change(state, scope, edit) -> list:
    """``edit(chains)`` (the new list) written under the scope's lock, the ended ones beyond KEEP_ENDED dropped; the list
    after."""
    path = _path(state, scope)
    with resource_lock("discussion-baton", scope):
        rows = read_for_write(path).get("chains") or ()
        current = [chain for chain in (_chain(row) for row in rows) if chain is not None]
        changed = list(edit(list(current)))
        ended = [chain for chain in changed if chain.ended]
        drop = {chain.id for chain in ended[:max(0, len(ended) - KEEP_ENDED)]}
        changed = [chain for chain in changed if chain.id not in drop]
        if changed != current:
            ensure_private_dir(path.parent)
            write_json(path, {"chains": [dataclasses.asdict(chain) for chain in changed]}, ensure_ascii=False, indent=1)
    return changed


def head(chains) -> Chain | None:
    """The chain of a scope to run or look at now: the first not ended (oldest first)."""
    return next((chain for chain in chains if not chain.ended), None)
