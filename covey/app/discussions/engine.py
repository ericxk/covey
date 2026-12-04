"""讨论组 at the Bridge (docs/architecture.md 讨论组与认领, COVEY_DISCUSSIONS=1; 接力 in the 大厅 with COVEY_BATON=1): the one
object the web page's operations and Feishu's messages reach (the Bridge's ``discussions``, the butler's env too).

- The owner's operations on a discussion: ``create``, ``set_members``, ``set_host``, ``rename``, ``stop`` (it and its
  接力), ``resume``, ``remove`` (its folder moved aside); ``view`` is what the page shows of one: its members with their
  profiles, the latest decisions (who took a message, how, why, how sure), its 接力 and round now.
- ``hear``: a message said in a discussion. Kept (once a message id), then: a plain reply to a paused 接力 goes on with it;
  the rules decide at once (core/discussion_claim.py by_rule); else the message goes to its discussion's lane for the
  认领路由 (app/discussions/claims.py). A decision's members speak through 接力 (app/collab/baton.py, their seats
  app/discussions/seats.py); a silent one says nothing at all.
- ``reassign`` (一键改派): the message is the member the owner chose, which speaks on it. ``stop_chain`` (一键停止): the
  conversation's 接力 and its round stop. ``hand_on``: a member hands on to another, a hop.
- ``room_baton``: the 大厅's @ of several leads (core/collab.py route's BATON), each in its own topic.
- One thread while either switch is on (``threads``): each TICK it moves every scope's 接力 one step.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from covey.app.collab import baton
from covey.app.discussions import claims
from covey.app.discussions.lanes import Lanes
from covey.app.discussions.seats import SeatSpeaker, waiting_for
from covey.core import baton as chains
from covey.core import discussion_claim as claim
from covey.core import discussion_rounds as rounds
from covey.core import discussions
from covey.core.loops import every
from covey.core.text import cut

TICK = 5.0
START_WAIT = 10.0
DECISIONS_SHOWN = 20
# What ``hear`` did with a message.
OFF, MISSING, NOT_A_PERSON, RESUMED, RULED, ROUTING = "off", "missing", "not_a_person", "resumed", "ruled", "routing"


def enabled() -> bool:
    return discussions.enabled() or baton.enabled()


class Discussions:
    name = "discussions"

    def __init__(self, runtime, topics, messenger, voice) -> None:
        self.runtime, self.topics, self.messenger, self.voice = runtime, topics, messenger, voice
        self.lanes = Lanes(runtime.log, runtime.shutdown)

    # -- the thread ----------------------------------------------------------------------------------------------------

    def threads(self):
        return ((self.name, self.run),) if enabled() else ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> None:
        """Every scope's 接力 one step on (a member's turn ended: the next one speaks)."""
        if not enabled():
            return
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        for scope in chains.scopes(state):
            head = chains.head(chains.read(state, scope))
            if head is None or head.state not in (chains.WAITING, chains.RUNNING):
                continue
            speaker = self.speaker_for(ctx, scope, head.chat_id)
            if speaker is None:
                continue
            try:
                self.baton(ctx).step(scope, speaker, now)
            except Exception as exc:  # noqa: BLE001 - the other scopes are moved all the same
                self.runtime.log(f"discussion step failed scope={scope[:12]}: {type(exc).__name__}: {cut(str(exc), 160)}")

    def baton(self, ctx) -> baton.Baton:
        return baton.Baton(ctx.state_dir, self.runtime.log)

    def speaker_for(self, ctx, scope, chat) -> baton.Speaker | None:
        """The Speaker of ``scope``: a discussion's seats, or the 大厅 of ``chat``; None for a discussion gone or off."""
        if discussions.valid_id(scope):
            found = discussions.read(ctx.state_dir, scope)
            if found is None or not discussions.enabled():
                return None
            return SeatSpeaker(ctx, self.topics, self.messenger, self.voice, found, self.runtime.log)
        if not baton.enabled() or scope != rounds.room_scope(chat):
            return None
        return baton.RoomSpeaker(ctx, self.topics, self.messenger, self.voice, chat, self.runtime.log)

    # -- the owner's operations ----------------------------------------------------------------------------------------

    def create(self, ctx, *, title, chat, members, host="") -> discussions.Discussion:
        """A new discussion of ``members`` (project ids of leads, and ``butler``) in ``chat``. ValueError when a member is
        not a project of this chat that is on, or when discussions are off."""
        self._check(ctx, chat, members)
        made = discussions.create(ctx.state_dir, title=title, chat_id=chat, members=members, host=host)
        self.runtime.log(f"discussion created id={made.id[:8]} members={len(made.members)}")
        return made

    def set_members(self, ctx, discussion_id, members) -> discussions.Discussion:
        current = self._read(ctx, discussion_id)
        self._check(ctx, current.chat_id, members)
        return discussions.set_members(ctx.state_dir, discussion_id, members)

    def set_host(self, ctx, discussion_id, member) -> discussions.Discussion:
        self._read(ctx, discussion_id)
        return discussions.set_host(ctx.state_dir, discussion_id, member)

    def rename(self, ctx, discussion_id, title) -> discussions.Discussion:
        self._read(ctx, discussion_id)
        return discussions.rename(ctx.state_dir, discussion_id, title)

    def stop(self, ctx, discussion_id, by="owner") -> discussions.Discussion:
        """The discussion STOPPED, and its 接力 with it."""
        current = self._read(ctx, discussion_id)
        self.stop_chain(ctx, current.id, by=by)
        return discussions.set_state(ctx.state_dir, discussion_id, discussions.STOPPED)

    def resume(self, ctx, discussion_id) -> discussions.Discussion:
        self._read(ctx, discussion_id)
        return discussions.set_state(ctx.state_dir, discussion_id, discussions.ACTIVE)

    def remove(self, ctx, discussion_id, by="owner") -> Path:
        current = self._read(ctx, discussion_id)
        self.stop_chain(ctx, current.id, by=by)
        return discussions.remove(ctx.state_dir, discussion_id)

    def _read(self, ctx, discussion_id) -> discussions.Discussion:
        if not discussions.enabled():
            raise ValueError("讨论组没有打开")
        found = discussions.read(ctx.state_dir, discussion_id)
        if found is None:
            raise KeyError(discussion_id)
        return found

    def _check(self, ctx, chat, members) -> None:
        """Each member a lead of a project that is on, or the butler (core/projects.py read only)."""
        from covey.core import projects
        if not discussions.enabled():
            raise ValueError("讨论组没有打开")
        for key in members:
            if key == discussions.BUTLER_KEY:
                continue
            record = projects.read_record(ctx.state_dir, key) if projects.valid_id(key) else {}
            if not record or record.get("state") == projects.CANCELLED:
                raise ValueError(f"找不到这个专项或它已结束：{key}")

    def view(self, ctx, discussion_id) -> dict:
        """What the page shows of a discussion (module docstring)."""
        state = Path(ctx.state_dir)
        current = self._read(ctx, discussion_id)
        head = chains.head(chains.read(state, current.id))
        now_round = rounds.read(state, current.id)
        return {"discussion": discussions.to_dict(current),
                "members": [dataclasses.asdict(discussions.profile_of(state, key)) for key in current.keys],
                "decisions": claim.log_rows(state, current.id, DECISIONS_SHOWN),
                "baton": dataclasses.asdict(head) if head is not None else None,
                "round": dataclasses.asdict(now_round)}

    # -- messages ------------------------------------------------------------------------------------------------------

    def hear(self, ctx, discussion_id, message, now=None) -> str:
        """A message said in a discussion (module docstring); what was done with it."""
        if not discussions.enabled():
            return OFF
        state = Path(ctx.state_dir)
        current = discussions.read(state, discussion_id)
        if current is None:
            return MISSING
        discussions.note(state, current.id, message_id=message.message_id, speaker=message.speaker, who=message.sender,
                         name=self._said_by(message), text=message.text, now=now)
        if message.speaker not in (discussions.OWNER, discussions.PERSON):
            return NOT_A_PERSON
        kept = claim.read(state, current.id, message.message_id)
        if kept is not None:  # A replay: what was decided stands, and its 接力 is found, not queued again.
            self.act(ctx, current, message, kept, now)
            return RULED if kept.layer == claim.RULE else ROUTING
        speaker = SeatSpeaker(ctx, self.topics, self.messenger, self.voice, current, self.runtime.log)
        plain = not (message.mentions or message.quote_of or message.private_to)
        if plain and current.state == discussions.ACTIVE:
            resumed = self.baton(ctx).resume(current.id, speaker, root=message.message_id, words=message.text, now=now)
            if resumed is not None:
                claim.keep(state, current.id, claim.Decision(message.message_id, (), claim.RULE, claim.RESUMED,
                                                             "接着暂停的那一轮", at=time.time() if now is None else now))
                return RESUMED
        if not plain:
            self.baton(ctx).supersede(current.id, now)  # It goes elsewhere: a paused round is not taken up again.
        ruled = claim.by_rule(current, message, waiting=waiting_for(state, current), now=now)
        if ruled is not None:
            self.act(ctx, current, message, claim.keep(state, current.id, ruled), now)
            return RULED
        if self.lanes.submit(current.id, lambda: self._route(ctx, current.id, message)):
            return ROUTING
        fallback = claim.routed(current, message, code="lane_full", now=now)  # Never dropped without a word.
        self.act(ctx, current, message, claim.keep(state, current.id, fallback), now)
        return RULED

    def _route(self, ctx, discussion_id, message) -> None:
        current = discussions.read(ctx.state_dir, discussion_id)
        if current is None:
            return
        decision = claims.route(self.topics, Path(ctx.state_dir), current, message, self.runtime.log)
        self.act(ctx, current, message, decision)

    @staticmethod
    def _said_by(message) -> str:
        if message.name:
            return message.name
        return {discussions.OWNER: "用户", discussions.PERSON: "群成员"}.get(message.speaker, "")

    def act(self, ctx, current, message, decision, now=None) -> chains.Chain | None:
        """``decision``'s members speak on ``message`` through 接力; nothing at all for a silent one."""
        if decision.silent or current.state != discussions.ACTIVE:
            return None
        speaker = SeatSpeaker(ctx, self.topics, self.messenger, self.voice, current, self.runtime.log)
        root = message.message_id if decision.layer != claim.REASSIGNED else \
            f"{message.message_id}-to-{decision.members[0]}-{len(decision.previous)}"
        chain = chains.new(current.id, chat_id=current.chat_id, root=root, sender=message.sender, words=message.text,
                           order=decision.members, owner=message.speaker == discussions.OWNER, message=message.message_id,
                           now=now)
        return self.baton(ctx).add(speaker, chain, now)

    def reassign(self, ctx, discussion_id, message_id, member, by="owner", now=None) -> claim.Decision:
        """一键改派: ``message_id`` is ``member``'s now, and it speaks on it. KeyError for a message with no decision."""
        state = Path(ctx.state_dir)
        current = self._read(ctx, discussion_id)
        said = next((row for row in discussions.messages(state, current.id) if row.message_id == message_id), None)
        if said is None:
            raise KeyError(message_id)
        changed = claim.reassign(state, current.id, message_id, member, by=by, now=now)
        message = claim.Message(message_id, said.speaker, said.who, said.text, at=said.at, name=said.name)
        self.act(ctx, current, message, changed, now)
        return changed

    def stop_chain(self, ctx, scope, by="owner", chat="") -> int:
        """一键停止: the scope's 接力 (a discussion's id, or the 大厅's of ``chat``) and its round stop; how many chains."""
        if discussions.valid_id(scope):
            found = discussions.read(ctx.state_dir, scope)
            if found is None:
                return 0
            speaker = SeatSpeaker(ctx, self.topics, self.messenger, self.voice, found, self.runtime.log)
        else:
            speaker = baton.RoomSpeaker(ctx, self.topics, self.messenger, self.voice, chat, self.runtime.log)
        return self.baton(ctx).stop(scope, speaker, by=by)

    def hand_on(self, ctx, discussion_id, member, chain_id="") -> chains.Chain | None:
        """A member of a running 接力 (``chain_id``, '' the one that runs) hands on to ``member``: one more leg, a hop held
        to the round's limits."""
        current = self._read(ctx, discussion_id)
        if current.member(member) is None:
            raise ValueError(f"not a member: {member!r}")
        speaker = SeatSpeaker(ctx, self.topics, self.messenger, self.voice, current, self.runtime.log)
        return self.baton(ctx).hand_on(current.id, speaker, member, chain_id=chain_id)

    # -- the 大厅 --------------------------------------------------------------------------------------------------------

    def room_baton(self, ctx, chat, *, root, words, leads, sender="", owner=True, now=None) -> chains.Chain | None:
        """The 大厅's @ of several leads (core/collab.py route's BATON; ``leads`` their project ids, in the order picked):
        each in its own topic, one after another. None with COVEY_BATON off."""
        if not baton.enabled() or not leads:
            return None
        scope = rounds.room_scope(chat)
        speaker = baton.RoomSpeaker(ctx, self.topics, self.messenger, self.voice, chat, self.runtime.log)
        chain = chains.new(scope, chat_id=chat, root=root, sender=sender, words=words, order=leads, owner=owner, now=now)
        return self.baton(ctx).add(speaker, chain, now)
