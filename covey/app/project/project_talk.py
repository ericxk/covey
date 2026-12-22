"""Direct conversation entry for a project's lead (docs/cards.md): 1-click 「找负责人」/「发消息」 from any
Feishu panel (看板, 手上的事, 专项卡, 恢复卡, 汇报卡, 整理结果卡).

Clicking opens a top-level input card (never replying inside a card's thread) pre-routed to the project's lead topic.
Submitting delivers straight to the lead without going through the butler: it supplements a running lead turn (with a
requeue fallback if that turn finishes before reading it) or starts a direct owner turn when the lead sits idle, paused,
folded or done (reopening it through ``owner_turn``). ``hand_to_lead`` is that delivery alone, card-free: the 群日报's
确认开工 (app/panels/daily_briefing.py) hands the owner's picks to a lead through it too."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from covey.app.card_actions import form_fields
from covey.app.card_lanes import after_ack
from covey.app.topic_links import link_for
from covey.cards.steer_form import TALK_KIND, TALK_SEND_KIND, project_talk_form, project_talk_sent
from covey.core import avatars, projects, state_router, turn_source
from covey.core.card_sequence import file_card, reserve
from covey.core.deliveries import delivery_path, read_delivery
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record
from covey.core.locks import resource_lock
from covey.core.spoken import said
from covey.core.state import read_for_write, read_json, write_json
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.text import cut
from covey.core.topics import remember_topic_message, route_message
from covey.feishu.messenger import CardWriteOp, deliver_card

KINDS = frozenset({TALK_KIND, TALK_SEND_KIND})

# What ``hand_to_lead`` did. Delivered: STEERED (into the lead's running turn), QUEUED (its next turn), each ``again`` when an
# earlier call with the same message id already did it. Not delivered: CLOSED (the project ended), UNCERTAIN (a supplement
# may have arrived; never sent again), and the ones a later try may get through: MISSING (the lead's topic cannot be read),
# PAUSED (its turn waits for the owner's answer), REFUSED (the running turn would not take it), PRECHECK (its next turn
# would be refused: ``why``), NO_CONFIG (the model settings cannot be confirmed).
STEERED, QUEUED, CLOSED, UNCERTAIN = "steered", "queued", "closed", "uncertain"
MISSING, PAUSED, REFUSED, PRECHECK, NO_CONFIG = "missing", "paused", "refused", "precheck", "no_config"
DELIVERED = frozenset({STEERED, QUEUED})
# The talk form's notice for each that a later try may get through (``deliver_text``): its words stay in the form.
RETRY_WORDS = {
    MISSING: "负责人话题读不到，这次没有发出。内容已保留，可稍后再试。",
    PAUSED: "负责人正在等你回答问题，先回答问题卡，或直接引用专项卡回复。",
    REFUSED: "没有发出：{why}。内容已保留，可直接再次提交。",
    PRECHECK: "没有发出：{why}。内容已保留，改好后可再提交。",
    NO_CONFIG: "没有发出：模型配置无法确认。内容已保留，可稍后再试。",
}


@dataclass(frozen=True)
class Handed:
    how: str
    why: str = ""  # REFUSED's and PRECHECK's reason, as the steer or the precheck said it.
    again: bool = False


def hand_to_lead(topics, state_dir, record, text, mid, *, source_message, kind="talk", prompt=None, spoken=None) -> Handed:
    """Deliver ``text`` to ``record``'s lead as the owner's words (turn source OWNER via a card, ``source_message`` the
    card's message): a supplement to its running turn (requeued as its next turn should that turn end unread), else its
    next turn. Idempotent by ``mid``: a second call finds the first one's supplement or job and does nothing more.
    ``prompt``: what the model reads when it differs from ``text``, which the history and the cards show. ``spoken``: what he
    wrote himself (core/spoken.py), none for a text the Bridge worded for his click."""
    from covey.app.butler import butler_handoff, butler_projects, butler_topics
    from covey.app.project import project_loop

    state = Path(state_dir)
    pid, chat = str(record["id"]), str(record.get("chat_id") or "")
    name = cut(record.get("name"), 30) or "专项"
    if record.get("state") == projects.CANCELLED:
        return Handed(CLOSED)
    found = butler_projects.lead_target(SimpleNamespace(state_dir=state, topics=topics), record)
    if found is None:
        return Handed(MISSING)
    app, lead_ctx = found
    saved = read_delivery(delivery_path(state, str(record.get("lead_topic_id") or ""), mid))
    if saved is not None and saved.get("status") != "refused":
        return Handed(STEERED, again=True)
    if find_job_record(state, mid) or app.runtime.jobs.settling(mid):
        return Handed(QUEUED, again=True)
    origin = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER,
                              origin={"message_id": source_message}, via="card")
    handoff = butler_handoff.build_handoff(kind, by="owner", task_text=text, origin_text=text,
                                           meta={"project_id": pid, "source_message_id": source_message})
    job = butler_topics.live_turn(app, lead_ctx, chat)
    if job is not None and app.steering.steer_stage(job) == "paused":
        return Handed(PAUSED)
    if job is not None:
        again = butler_topics.next_turn(text=text, prompt=prompt or text, title=name, source=origin,
                                        address=projects.LEAD_ALIAS_PREFIX + pid, handoff=handoff)
        try:
            app.steering.deliver_steer(lead_ctx, job, prompt or text, mid, shown=text, requeue=again, spoken=spoken)
        except SteerRefused as exc:
            return Handed(REFUSED, str(exc))
        except SteerUncertain:
            return Handed(UNCERTAIN)
        try:
            projects.update(state, pid, project_loop.owner_spoke)
        except (KeyError, ValueError, OSError):
            pass
        if record.get("state") == projects.DONE:
            avatars.reopen_lead(state, chat, pid)
        return Handed(STEERED)
    refused = app.submission.precheck(lead_ctx, chat, mid)
    if refused:
        return Handed(PRECHECK, refused)
    append_history(lead_ctx.history_path, "user", text, {"message_id": mid})
    if app.submission.enqueue_chat_job(lead_ctx, text, chat, mid, title=name, source=origin, handoff=handoff, spoken=spoken,
                                       **({"prompt_content": prompt} if prompt else {})) is None:
        return Handed(NO_CONFIG)
    return Handed(QUEUED)


def card_url_of(state_dir, record, profile=None) -> str:
    """Applink to ``record``'s 专项卡, or '' when the project has no card yet or the link cannot be read."""
    lead, card_mid = str(record.get("lead_topic_id") or ""), projects.card_message(record)
    if not (lead and card_mid):
        return ""
    try:
        return link_for(state_dir, lead, card=card_mid, profile=profile)
    except (OSError, ValueError, RuntimeError):
        return ""


def browse_card_lock(state_dir, voice, message_id: str):
    """Single shared lock for ``browse-cards/<mid>.json`` across state updates, folds, and CardKit writes."""
    return resource_lock("browse-card", str(Path(state_dir) / "browse-cards" / (voice.safe_key(message_id) + ".json")))


def write_card_locked(ctx, messenger, voice, source: str, current: dict, built: dict, *,
                      tag: str = "project-talk", updates: dict | None = None) -> bool:
    """Write ``built`` to card ``source`` while the caller holds ``browse_card_lock``."""
    path = Path(ctx.state_dir) / "browse-cards" / (voice.safe_key(source) + ".json")
    card_id = str(current.get("card_id") or "")
    if card_id:
        seq = reserve(file_card(path, current, shared=False))
        ok = deliver_card(
            messenger, CardWriteOp.PUT, ctx.profile, card_id=card_id, card=built, sequence=seq,
            key=voice.safe_key(voice.key(f"{tag}-put", f"{source}-{seq}")),
        ).ok
        if ok and updates:
            write_json(path, {**read_for_write(path), **updates})
        return ok
    ok = deliver_card(messenger, CardWriteOp.PATCH, ctx.profile, message_id=source, card=built).ok
    if ok and updates and current:
        write_json(path, {**current, **updates})
    return ok


def update_card(ctx, messenger, voice, source: str, built: dict, *, tag: str = "project-talk",
                updates: dict | None = None, require_unsent: bool = False) -> bool:
    """Replace card ``source`` in place via CardKit when ``browse-cards/`` holds its ``card_id``, or via
    IM ``patch_card`` for legacy cards sent before ``card_id`` was persisted. Optionally merges ``updates``
    into ``browse-cards/<mid>.json`` under the same lock once the write succeeds."""
    if not source:
        return False
    path = Path(ctx.state_dir) / "browse-cards" / (voice.safe_key(source) + ".json")
    with browse_card_lock(ctx.state_dir, voice, source):
        current = read_for_write(path) if state_router.exists(path) else {}
        if require_unsent and current.get("sent"):
            return False
        return write_card_locked(ctx, messenger, voice, source, current, built, tag=tag, updates=updates)


def repaint_card(ctx, messenger, voice, chat: str, source: str, built: dict, *,
                 fallback_text: str = "", tag: str = "project-talk", event_id: str = "") -> bool:
    """Update card ``source`` in place, falling back to a plain message carrying ``fallback_text`` (never
    discarding an error/retry notice) under a per-attempt idempotency key."""
    if update_card(ctx, messenger, voice, source, built, tag=tag):
        return True
    summary = built.get("config", {}).get("summary", {}).get("content") or "消息已处理"
    text = str(fallback_text or "").strip() or summary
    attempt = str(event_id or "").strip() or uuid.uuid4().hex[:12]
    messenger.send_message(
        ctx.profile, chat, text, voice.key(f"{tag}-note", f"{source or chat}-{attempt}"), voice=voice,
    )
    return False


def open_form(ctx, messenger, voice, chat, record, event_id, *, running=False, log=None) -> str:
    """Send a top-level direct-talk form card for ``record``'s lead, route replies on it to the lead, and record its
    ownership in ``browse-cards/`` so ``ProjectTalk.submit`` can validate later submits. Returns the sent message id."""
    state = Path(ctx.state_dir)
    pid, lead = str(record.get("id") or ""), str(record.get("lead_topic_id") or "")
    name = cut(record.get("name"), 30) or "专项"
    url = card_url_of(state, record, getattr(ctx, "profile", None))
    built = project_talk_form(name, {"kind": TALK_SEND_KIND, "project_id": pid}, running=running, card_url=url)
    sent = deliver_card(messenger, CardWriteOp.CREATE_AND_SEND, ctx.profile,
                        chat_id=chat, card=built, key=voice.key("project-talk", event_id), voice=voice)
    cid, mid = sent.card_id, sent.message_id
    if not mid:
        if log is not None:
            log(f"project talk form not sent project={pid[:8]}")
        return ""
    if lead:
        remember_topic_message(state, lead, chat, mid)
        route_message(state, chat, mid, lead, holder=lead)
    with browse_card_lock(state, voice, mid):
        write_json(state / "browse-cards" / (voice.safe_key(mid) + ".json"),
                   {"topic_id": lead, "chat_id": chat, "project_id": pid, "card_id": cid, "sequence": 0})
    return mid


class ProjectTalk:
    """Panel controller (app/unified.py PANELS) for ``TALK_KIND`` and ``TALK_SEND_KIND`` clicks from any card."""

    def __init__(self, env) -> None:
        self.env = env
        self.runtime = env.runtime
        self.messenger = env.messenger
        self.voice = env.voice

    @staticmethod
    def matches(raw) -> bool:
        return isinstance(raw, dict) and raw.get("kind") in KINDS

    def claim(self, ctx, event, raw, owner):
        """Claim ``TALK_KIND`` (open top-level talk form) and ``TALK_SEND_KIND`` (deliver to lead); owner-only."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        chat = str(event.get("chat_id") or "")
        pid = str(raw.get("project_id") or "")
        event_id = str(event.get("event_id") or "").strip()
        if not event_id:
            event_id = f"{event.get('message_id') or 'click'}-{uuid.uuid4().hex[:12]}"
        record = projects.read_record(ctx.state_dir, pid) if pid else None
        if not projects.is_managed(record) or not chat or record.get("chat_id") != chat:  # A group has no lead to talk to.
            if chat and event_id:
                after_ack(lambda: self.messenger.send_message(
                    ctx.profile, chat, "这个专项已经不在了。", self.voice.key("project-talk-missing", event_id),
                    voice=self.voice))
            return "project_talk_missing"
        if raw["kind"] == TALK_KIND:
            if record.get("state") == projects.CANCELLED:
                name = cut(record.get("name"), 30) or "专项"
                after_ack(lambda: self.messenger.send_message(
                    ctx.profile, chat, f"专项「{name}」已结束，不能再发消息。",
                    self.voice.key("project-talk-closed", event_id), voice=self.voice))
                return "project_talk_closed"
            after_ack(lambda: self.open_for(ctx, chat, record, event_id))
            return "project_talk_open"
        after_ack(lambda: self.submit(ctx, chat, record, event))
        return "project_talk_send"

    def open_for(self, ctx, chat, record, event_id) -> str:
        from covey.app.butler import butler_projects, butler_topics

        running = False
        found = butler_projects.lead_target(SimpleNamespace(state_dir=ctx.state_dir, topics=self.env.topics), record)
        if found is not None:
            app, lead_ctx = found
            running = butler_topics.live_turn(app, lead_ctx, chat) is not None
        return open_form(ctx, self.messenger, self.voice, chat, record, event_id, running=running, log=self.runtime.log)

    def submit(self, ctx, chat, record, event) -> None:
        state = Path(ctx.state_dir)
        pid = str(record["id"])
        name = cut(record.get("name"), 30) or "专项"
        source = str(event.get("message_id") or "")
        event_id = str(event.get("event_id") or "")
        mapping = state / "browse-cards" / (self.voice.safe_key(source) + ".json")
        saved_card = read_json(mapping) if source and state_router.exists(mapping) else {}
        if saved_card.get("chat_id") != chat or saved_card.get("project_id") != pid:
            self.messenger.send_message(ctx.profile, chat, "这张对话卡已失效，请重新点「找负责人」。",
                                        self.voice.key("project-talk-stale", source or pid), voice=self.voice)
            return
        fields = form_fields(event) or {}
        text = str(fields.get("message") or "").strip()
        url = card_url_of(state, record, getattr(ctx, "profile", None))
        submit_raw = {"kind": TALK_SEND_KIND, "project_id": pid}
        if not text:
            notice = "还没写要说的话。"
            self._repaint(ctx, chat, source, project_talk_form(name, submit_raw, card_url=url, notice=notice),
                          fallback_text=notice, event_id=event_id)
            return
        self.deliver_text(ctx, chat, record, source, text,
                          on_retry=lambda notice, running: self._repaint(
                              ctx, chat, source,
                              project_talk_form(name, submit_raw, running=running, card_url=url, text=text, notice=notice),
                              fallback_text=notice, event_id=event_id),
                          event_id=event_id, by=str(event.get("operator_id") or ""))

    def deliver_text(self, ctx, chat, record, source, text, *, on_retry, event_id="", by="") -> None:
        """Deliver ``text`` from card ``source`` directly to ``record``'s lead (``hand_to_lead``: steers running, starts new
        turn, idempotent by ``source``) as the words of ``by`` (who wrote them, an open_id; '' when
        the card does not say, so nobody's), calling ``on_retry(notice, running)`` on recoverable refusal or repainting to
        ``project_talk_sent`` on success/terminal state."""
        state = Path(ctx.state_dir)
        name = cut(record.get("name"), 30) or "专项"
        url = card_url_of(state, record, getattr(ctx, "profile", None))
        handed = hand_to_lead(self.env.topics, state, record, text, "talk-" + self.voice.safe_key(source),
                              source_message=source, spoken=said(text, by, source) if by else None)
        if handed.how in RETRY_WORDS:
            on_retry(RETRY_WORDS[handed.how].format(why=handed.why), handed.how in (PAUSED, REFUSED))
            return
        note_text = {CLOSED: f"专项「{name}」已结束，这条消息没有发出。",
                     UNCERTAIN: f"可能已补充给「{name}」负责人，送达未确认，请勿重复提交。"}.get(handed.how, "")
        steered = handed.how == STEERED
        fallback = note_text or (f"已补充给「{name}」负责人。" if steered else f"已发给「{name}」负责人。")
        self._repaint(ctx, chat, source, project_talk_sent(name, text, steered=steered, card_url=url, note_text=note_text),
                      fallback_text=fallback, event_id=event_id)

    def _repaint(self, ctx, chat, source, built, *, fallback_text="", event_id="") -> None:
        repaint_card(ctx, self.messenger, self.voice, chat, source, built,
                     fallback_text=fallback_text, tag="project-talk", event_id=event_id)
