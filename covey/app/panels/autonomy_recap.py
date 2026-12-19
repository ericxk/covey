"""托管小结 at the Bridge (docs/usage.md 托管小结, core/autonomy_recap.py): one thread that every TICK seconds moves the ledger on
(a stretch of 托管 begun or over, a topic stopped in it) and sends the recap held, once the quiet hours are over, as one compact
card in the owner's private chat (cards/autonomy_recap.py): what went on by itself in its span, as the 早晚汇总 lists it, how
many cards asked meanwhile did not and wait for him, the topics stopped, and 看托管记录.

- Nothing went on and no topic stopped: nothing is sent (0 笔静默).
- A recap due in the quiet hours goes when they are over (one due as they end, a night's 托管时段 ending with them, as well:
  its stretch ends at the window's end, however late the look that finds it over, unless a card went on or a topic was
  stopped after that end, the window made longer unseen: then at that look, core/autonomy_recap.py ``step``);
  when the 早晚汇总 comes within DIGEST_WAIT of then it waits for it,
  and the cards the digests sent listed (by token, app/panels/digest.py ``auto_listed``) are left out of it: none left, the
  recap is told as said by the digest, not sent (合入早报); some left (confirmed after the digest went, or answered in a span
  made longer past it), it lists those, and says how many the digest listed. One that did not come by DIGEST_GRACE after its
  time (off, failed) leaves the recap to go. A recap that names a topic stopped goes itself: the digest lists the cards that
  went on, not which topic stopped and why.
- An answer of its span still on its way (submitting) holds the recap until it is confirmed, SETTLE_WAIT at most: settled
  without it, the recap would say nothing went on, or leave it out. Each look first has the questions' index catch up with
  the disk (it follows it a second late), so one written as it went out just before is seen; until SETTLE_WAIT after the
  span's end, a card of the chat the catch-up could not read, or a card stamped to go on in the span the disk has as no
  longer pending (its write's note not in the journal yet) holds it as well (``unsettled``).
- A card that surely did not go (Feishu or another channel said so) goes again at the next look: its notice's dedup key
  (app/channels/registry.py claim_push, three minutes) is the try's, so the try after a failure is not taken for one already
  pushed; Feishu's idempotency key stays the span's. One that may have gone (no answer, an ambiguous failure) stays told,
  never sent twice, as the 超时提醒 (app/panels/wait_remind.py, the same ``feishu_outcome``). With no channel to send it by
  (a page-only Bridge, Feishu off and no other channel ready; no chat to send to) it is told all the same, unsent
  (NOWHERE): given back, it would be claimed and given back again at every look, never to go.
- A look reads the pending records of the owner's space from the questions' index in memory (core/store.py), caught up
  once, never the disk file by file; the ledger is written under its lock before the card goes, outside it (AGENTS.md rule 1).
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.app.channels.plain_presenter import feishu_outcome, route_system_notice
from covey.app.panels import digest, pins
from covey.cards import web_links
from covey.cards.autonomy_recap import recap_card, recap_text
from covey.core import autonomy_recap, board_read, butler_settings, night_auto_advance, quiet_hours, wait_remind
from covey.core.channels import SEND_NOT_SENT, SEND_UNCERTAIN
from covey.core.jobs import records_dir
from covey.core.loops import every
from covey.core.state import Unreadable, read_for_write, read_object
from covey.core.store import directory_store

TICK = 30  # Seconds between looks: a recap goes at most this late after its stretch ends.
START_WAIT = 50  # Seconds after the Bridge starts before the first.
DIGEST_WAIT = 30 * 60  # A recap held over the quiet hours waits for the 早晚汇总 that comes within this ...
DIGEST_GRACE = 10 * 60  # ... and goes this long after that time when no digest went.
WAIT = "wait"  # ``digest_says``: not yet.
SETTLE_WAIT = 5 * 60  # A recap waits at most this long after an answer of its span went out for it to be confirmed.
NOWHERE = "nowhere"  # ``deliver``: no channel to send it by, told all the same.


class AutonomyRecap:
    """The feature object (app/unified.py): its thread."""
    name = "autonomy-recap"

    def __init__(self, runtime, messenger, voice) -> None:
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.failing = False  # The last card failed: the next one that goes says so in the log once.

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> str:
        """One look at ``now``: what became of the recap held ('' none, or not yet; else autonomy_recap.SENT, EMPTY, DIGEST,
        or "failed" given back, "uncertain" kept as told, NOWHERE told with no channel to send it by)."""
        state = Path(ctx.state_dir)
        now = time.time() if now is None else now
        chat = self.runtime.access.owner_space()
        if not chat:
            return ""
        settings = butler_settings.load(state)
        quiet = quiet_hours.quiet(now, settings=settings)
        questions = directory_store(state / "questions")
        # The index as the disk has it now, one catch-up: it follows the disk a second late (core/store.py follow), and an
        # answer written as it went out just before this look would be missed. What this look says is read from it.
        questions.catch_up()
        asked = questions.query(chat_id=chat, status="pending", readonly=True)
        pending = [row for _, row in asked]
        ends = night_auto_advance.timed_end(night_auto_advance.autonomy_of(settings, now), now)
        stopped = fuses(pending)
        planned = autonomy_recap.planned_end(state) if ends is None else None
        late = planned is not None and planned < now and (
            any(at > planned for at, _ in stopped.values()) or bool(digest.auto_answered_in(state, chat, planned, now))
            or bool(on_the_way(state, chat, planned, now)))
        held = autonomy_recap.advance(state, ends is not None, stopped, now, quiet, ends, late)
        if held is None or quiet:
            return ""
        if any(now - at < SETTLE_WAIT for at in on_the_way(state, chat, held.since, held.until)):
            return ""  # An answer of its span not confirmed yet: listed or not, it is the next look's to say.
        if now - held.until < SETTLE_WAIT and unsettled(questions, chat, held, asked):
            return ""  # A card of its span may have gone on unseen by the index: the next look reads it again.
        view = self.view(state, chat, held, pending)
        if not view["rows"] and not view["fuses"]:  # 0 笔静默: nothing went on, nothing stopped.
            if autonomy_recap.claim(state, held, now, autonomy_recap.EMPTY):
                self.runtime.log("autonomy recap not sent: nothing went on")
            return autonomy_recap.EMPTY
        # Due in the quiet hours, or at their end (a night's 托管时段 ends as they do): the morning digest may say what went on;
        # it is waited for unless the recap names a topic stopped (the digest does not say which, nor why). The cards the
        # digests listed (by token: one confirmed after a digest went, or a span made longer past it, is not taken for said)
        # are left out; none left and none stopped, the recap is told as said by the digest (合入早报).
        night = held.quiet or quiet_hours.quiet(held.until - TICK, settings=settings)
        if night:
            if not held.fuses and digest_says(state, held, now, self.runtime.log) == WAIT:
                return ""
            listed = digest.auto_listed(state)
            left = [row for row in view["rows"] if row["token"] not in listed]
            if not left and not held.fuses:
                if autonomy_recap.claim(state, held, now, autonomy_recap.DIGEST):
                    self.runtime.log(f"autonomy recap said by the digest n={len(view['rows'])}")
                return autonomy_recap.DIGEST
            view = {**view, "rows": left, "said": len(view["rows"]) - len(left)}
        return self.deliver(ctx, state, held, view, now)

    def deliver(self, ctx, state, held, view, now) -> str:
        """``held`` claimed and its card sent: given back when it surely did not go, kept as told when it may have gone or had
        no channel to go by."""
        if not autonomy_recap.claim(state, held, now):
            return ""
        try:
            how = self.send(ctx, held, view, now)
        except Exception as exc:  # noqa: BLE001 - it may have gone out: kept as told (AGENTS.md rule 1), never sent twice
            self.runtime.log(f"autonomy recap uncertain n={len(view['rows'])}: {type(exc).__name__}")
            return "uncertain"
        if how == SEND_UNCERTAIN:
            self.runtime.log(f"autonomy recap uncertain n={len(view['rows'])}: kept as told, never sent again")
            return "uncertain"
        if not how:
            if not self.failing:
                self.runtime.log(f"autonomy recap not sent n={len(view['rows'])}: no channel, kept as told")
            self.failing = True
            return NOWHERE
        if how == SEND_NOT_SENT:
            autonomy_recap.release(state, held, now)
            if not self.failing:
                self.runtime.log(f"autonomy recap not sent n={len(view['rows'])}: failed")
            self.failing = True
            return "failed"
        self.failing = False
        self.runtime.log(f"autonomy recap sent n={len(view['rows'])} fused={len(view['fuses'])} waiting={view['waiting']}")
        return autonomy_recap.SENT

    @staticmethod
    def view(state, chat, held, pending) -> dict:
        """What the card of ``held`` says (cards/autonomy_recap.py): the 早晚汇总's 自动推进 rows of its span, with the turns they
        started; how many of ``pending`` (the owner's space's pending cards) were asked in it, did not go on and wait for him;
        the topics stopped; the page's 托管 settings."""
        found = digest.auto_answered_in(state, chat, held.since, held.until)
        ids = set()
        for _, record in found:
            raw = str(record.get("continuation_job_id") or "")
            if raw.isdigit():
                ids.update((int(raw), raw))
        jobs = [job for _, job in directory_store(records_dir(state)).query(job_id=frozenset(ids), readonly=True)] if ids else []
        rows = [{**row, "url": web_links.conversation_url(row["topic"])} for row in digest.auto_rows(state, found, jobs)]
        from covey.core.topics import is_branch_quiet

        waiting = sum(1 for row in pending
                      if held.since < wait_remind.shown_at(row) <= held.until and night_auto_advance.plan(row) is None
                      and board_read.listed(row.get("topic_id"), chat)
                      and not is_branch_quiet(state, row.get("topic_id"))
                      and board_read.question_state(state, row).asks_owner)
        stopped = []
        for topic, why in held.fuses:
            if is_branch_quiet(state, topic):
                continue
            label, title = digest.topic_label(state, topic)
            stopped.append({"label": label, "title": title, "why": why, "url": web_links.conversation_url(topic)})
        return {"since": held.since, "until": held.until, "rows": rows, "waiting": waiting, "fuses": stopped,
                "web": web_links.settings_url("autonomy")}

    def send(self, ctx, held, view, tried) -> str:
        """The card to the owner's private chat (another channel: its Markdown, with that channel's 3-minute dedup): SEND_SENT
        when sent or deduplicated, SEND_NOT_SENT when it surely did not go, SEND_UNCERTAIN when it may have, '' with no
        channel or chat to send it to. Its key is the span's, so a card sent again after a failure is the same one to
        Feishu's idempotency; the dedup's is the try's (``tried``: when it was claimed), so the try after a failure is not
        taken for this one, already pushed."""
        key = self.voice.safe_key(self.voice.key("autonomy-recap", f"{int(held.since)}-{int(held.until)}"))
        text = recap_text(view)
        channel_used, how = route_system_notice(self.runtime, f"autonomy-recap:{key}:{int(tried)}", text, key,
                                                preferred=("feishu",))
        if channel_used != "feishu":
            return how
        chat = self.runtime.access.owner_chat()
        if not chat:
            return ""
        return feishu_outcome(self.messenger, self.messenger.send_message(
            ctx.profile, chat, text, key, voice=self.voice, card=recap_card(view),
            on_sent=lambda message: pins.remember_notice(ctx.state_dir, chat, message)))


def fuses(pending) -> dict:
    """{topic: (at, why)} of the pending cards ``pending`` a fuse stopped (core/night_auto_advance.py FUSED), the latest of
    each topic."""
    found = {}
    for row in pending:
        stopped, topic = night_auto_advance.fuse_of(row), str(row.get("topic_id") or "")
        if stopped and topic and (topic not in found or stopped["at"] > found[topic][0]):
            found[topic] = (stopped["at"], stopped["why"])
    return found


def digest_says(state, held, now, log) -> str:
    """Whether to wait for the 早晚汇总 before ``held`` (a recap due in the quiet hours) goes: WAIT while one at or after its
    end comes within DIGEST_WAIT of ``now`` and was not sent for that time yet (``last_slot`` there and ``sent_at`` since: a
    time with nothing to list, or given up after its tries, moves ``last_slot`` only), until DIGEST_GRACE after its time; ''
    when it went (what it listed is then known: app/panels/digest.py ``auto_listed``) or none comes (off, far off, failed)."""
    times = digest.configured(log, state_dir=state)
    coming = [at for at in digest.slots(times, now + DIGEST_WAIT) if at >= held.until] if times else []
    if not coming:
        return ""
    record = read_object(pins.record_path(state, "", digest.RECORD))
    last, sent_at = record.get("last_slot"), record.get("sent_at")
    if type(last) in (int, float) and type(sent_at) in (int, float) and held.until <= last <= sent_at:
        return ""
    return WAIT if now < coming[0] + DIGEST_GRACE else ""


def unsettled(questions, chat, held, asked) -> bool:
    """Whether a card of ``chat`` may have gone on in ``held``'s span unseen by the questions' index (``questions``, caught up):
    one its catch-up could not read (core/store.py ``unreadable``); or one of ``asked`` (its pending cards, (path, record))
    stamped to go on in the span that the disk, read by name, has as no longer pending, or cannot read. A catch-up finds
    another process's write by the note it appends to the directory's journal after it (core/store.py _Notes): one written
    as it went out just before the look may not have its note there yet."""
    if questions.unreadable(chat_id=chat, status=night_auto_advance.COUNTED | {"pending"}):
        return True
    for path, row in asked:
        planned = night_auto_advance.plan(row)
        if planned is None or night_auto_advance.fuse_of(row) or not held.since < planned["at"] <= held.until:
            continue
        try:
            if read_for_write(path).get("status", "pending") != "pending":  # {} for one gone meanwhile.
                return True
        except Unreadable:
            return True
    return False


def on_the_way(state, chat, since, until) -> list:
    """When each answer of ``chat`` that went on by itself in (since, until] is still on its way (submitting: its
    ``answered_at`` written as it went out, core/night_auto_advance.py KIND), from the questions' index in memory."""
    found = []
    for _, record in directory_store(state / "questions").query(chat_id=chat, status="submitting", readonly=True):
        at = record.get("answered_at")
        if night_auto_advance.auto_answered(record) and type(at) in (int, float) and since < at <= until:
            found.append(float(at))
    return found
