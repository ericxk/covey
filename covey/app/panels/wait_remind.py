"""超时提醒 at the Bridge (docs/usage.md 超时提醒, core/wait_remind.py): one thread that, every TICK seconds while the owner turned
it on, finds the question cards waiting for him that will not go on by themselves and that he has not answered for his minutes,
and tells him of them once, in one short message in the notify chat (the way 账号与额度's notices go, app/panels/quota_watch.py).

A look reads the pending records of the owner's space from the questions' index in memory (core/store.py), never the disk
file by file. Nothing is sent in the quiet hours (core/quiet_hours.py) and nothing recorded: the first look after them tells of
what still waits. The ledger (core/wait_remind.py ``claim``) is written under its lock before the message goes, outside it.
A message that surely did not go gives its cards back for the next look, which sends it again: its dedup key
(app/channels/registry.py claim_push, three minutes) is the try's, as the 托管小结's is, so that try is not taken for this one
already pushed, while Feishu's idempotency key stays the text's. One that may have gone (no answer, an ambiguous failure)
keeps its cards told of: never sent twice. With no channel to tell him by (a page-only Bridge, Feishu off and no other
channel ready; no chat to send to) its cards are told of all the same, unsent: given back, they would be claimed and given
back again at every look, the ledger written twice each time, and never go.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from covey.app.channels.plain_presenter import route_system_notice
from covey.app.panels import pins
from covey.cards import web_links
from covey.core import board_read, butler_settings, quiet_hours, wait_remind, web_sync
from covey.core.channels import SEND_NOT_SENT, SEND_SENT, SEND_UNCERTAIN
from covey.core.loops import every
from covey.core.store import directory_store
from covey.feishu.messenger import unsent_outcome
from covey.feishu.transport import NOT_SENT

TICK = 30  # Seconds between looks.
START_WAIT = 45  # Seconds after the Bridge starts before the first.


class WaitRemind:
    """The feature object (app/unified.py): its thread."""
    name = "wait-remind"

    def __init__(self, runtime, messenger, voice) -> None:
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.failing = False  # The last message failed: the next one that goes says so in the log once.

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> list:
        """One look at ``now``: the tokens of the cards told of (claimed: the message went, or may have, or had no channel to go
        by)."""
        if self.messenger is None or self.voice is None:
            return []
        state = Path(ctx.state_dir)
        now = time.time() if now is None else now
        settings = butler_settings.load(state)
        if not settings.wait_remind_minutes:
            return []
        if not settings.wait_remind_since:
            # On in a file that does not say since when (a hand edit, a release before it): from now, as if just turned on.
            butler_settings.revise(state, lambda current: {"wait_remind_since": now}
                                   if current.wait_remind_minutes and not current.wait_remind_since else {})
            return []
        if quiet_hours.quiet(now, settings=settings):
            return []
        chat = self.runtime.access.owner_space()
        if not chat:
            return []
        rows = [row for _, row in directory_store(state / "questions").query(chat_id=chat, status="pending", readonly=True)]
        found = [row for row in rows if wait_remind.due(row, settings, now) and board_read.listed(row.get("topic_id"), chat)
                 and board_read.question_state(state, row).asks_owner]
        if not found:
            return []
        claimed = set(wait_remind.claim(state, [str(row["token"]) for row in found], now,
                                        [str(row.get("token") or "") for row in rows]))
        cards = sorted((self.card(state, row, now) for row in found if row["token"] in claimed),
                       key=lambda card: card.waited, reverse=True)
        if not cards:
            return []
        text = wait_remind.words(cards, settings.wait_remind_minutes, web_sync.page_url())
        try:
            how = self.send(ctx, text, now)
        except Exception as exc:  # noqa: BLE001 - it may have gone out: kept as told of (AGENTS.md rule 1), never sent again
            self.runtime.log(f"wait remind uncertain n={len(cards)}: {type(exc).__name__}")
            return [card.token for card in cards]
        if how == SEND_UNCERTAIN:
            self.runtime.log(f"wait remind uncertain n={len(cards)}: kept as told of, never sent again")
            return [card.token for card in cards]
        if how == SEND_NOT_SENT:
            wait_remind.release(state, [card.token for card in cards], now)
            if not self.failing:
                self.runtime.log(f"wait remind not sent n={len(cards)}: failed")
            self.failing = True
            return []
        if how != SEND_SENT:
            if not self.failing:
                self.runtime.log(f"wait remind not sent n={len(cards)}: no channel, kept as told of")
            self.failing = True
            return [card.token for card in cards]
        self.failing = False
        self.runtime.log(f"wait remind sent n={len(cards)} tokens={','.join(card.token[:10] for card in cards)}")
        return [card.token for card in cards]

    @staticmethod
    def card(state, row, now) -> wait_remind.Card:
        topic = str(row.get("topic_id") or "")
        label, title = board_read.topic_label(state, topic)
        return wait_remind.Card(str(row["token"]), topic, label, title, now - wait_remind.shown_at(row),
                                web_links.conversation_url(topic))

    def send(self, ctx, text, tried) -> str:
        """``text`` to the notify channel (Feishu, or another channel's plain text with its 3-minute dedup): SEND_SENT when
        sent or deduplicated, SEND_NOT_SENT when it surely did not go, SEND_UNCERTAIN when it may have, '' with no channel to
        send it to. Its idempotency key is the text's, so a message sent again after a failure is the same one to Feishu;
        the dedup's is the try's (``tried``: when its cards were claimed), so the try after a failure is not taken for this
        one, already pushed."""
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        key = self.voice.safe_key(f"wait-remind-{digest}")
        channel_used, how = route_system_notice(self.runtime, f"wait-remind:{digest}:{int(tried)}", text, key)
        if channel_used != "feishu":
            return how
        chat = self.runtime.access.notify_chat()
        if not chat:
            return ""
        if self.messenger.send_message(ctx.profile, chat, text, key, voice=self.voice,
                                       on_sent=lambda message: pins.remember_notice(ctx.state_dir, chat, message)):
            return SEND_SENT
        return SEND_NOT_SENT if unsent_outcome(self.messenger) == NOT_SENT else SEND_UNCERTAIN
