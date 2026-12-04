"""Direct conversation entry for a project's lead (docs/cards.md): 1-click 「找负责人」/「发消息」 from any
Feishu panel (看板, 手上的事, 专项卡, 恢复卡, 汇报卡, 整理结果卡).

Clicking opens a top-level input card (never replying inside a card's thread) pre-routed to the project's lead topic.
Submitting delivers straight to the lead without going through the butler (``hand_over``, which a group message naming the
lead takes too, app/project/lead_mentions.py): it supplements a running lead turn (with a requeue fallback if that turn
finishes before reading it) or starts a direct owner turn when the lead sits idle, paused, folded or done (reopening it
through ``owner_turn``)."""
from __future__ import annotations

from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from covey.app.card_actions import form_fields
from covey.app.card_lanes import after_ack
from covey.app.topic_links import link_for
from covey.cards.steer_form import TALK_KIND, TALK_SEND_KIND, project_talk_form, project_talk_sent
from covey.core import projects, turn_source
from covey.core.deliveries import delivery_path, read_delivery
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record
from covey.core.state import read_json, write_json
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.text import cut
from covey.core.topics import remember_topic_message, route_message

KINDS = frozenset({TALK_KIND, TALK_SEND_KIND})

# What became of words ``hand_over`` took (``Handed.how``).
STEERED, QUEUED, PAUSED, MISSING, REFUSED, UNCERTAIN, UNCONFIRMED = (
    "steered", "queued", "paused", "missing", "refused", "uncertain", "unconfirmed")
Handed = namedtuple("Handed", "how detail")  # detail: why a supplement was refused, '' otherwise.


def hand_over(env, record, text, mid, origin, prompt="") -> Handed:
    """``text``, the owner's words, handed to the lead of ``record`` as message ``mid`` past the butler (``prompt``: what its
    model reads of them, ``text`` itself by default): a supplement to the turn it is in (a project folded or done opens
    again, ``owner_spoke``), else its next turn under ``origin`` (core/turn_source.py). Once a ``mid``: words handed on
    already go no further and say how they went. ``how``: STEERED, QUEUED, PAUSED (the turn waits for the owner's answer:
    nothing sent), MISSING (the lead's topic cannot be read here), REFUSED (``detail`` why: nothing sent) or UNCERTAIN (it
    may have arrived) for a supplement, UNCONFIRMED (no next turn: its model's configuration cannot be told). ``env``:
    the state directory and the topics."""
    from covey.app.butler import butler_projects, butler_topics
    from covey.app.project import project_loop

    state = Path(env.state_dir)
    chat, pid, lead = str(record.get("chat_id") or ""), str(record["id"]), str(record.get("lead_topic_id") or "")
    name = cut(record.get("name"), 30) or "专项"
    found = butler_projects.lead_target(SimpleNamespace(state_dir=state, topics=env.topics), record)
    if found is None:
        return Handed(MISSING, "")
    app, lead_ctx = found
    saved = read_delivery(delivery_path(state, lead, mid))
    if saved is not None and saved.get("status") != "refused":
        return Handed(STEERED, "")
    if find_job_record(state, mid) or app.runtime.jobs.settling(mid):
        return Handed(QUEUED, "")
    job = butler_topics.live_turn(app, lead_ctx, chat)
    if job is not None and app.steering.steer_stage(job) == "paused":
        return Handed(PAUSED, "")
    said = prompt or text
    if job is not None:
        again = butler_topics.next_turn(text=text, prompt=said, title=name, source=origin,
                                        address=projects.LEAD_ALIAS_PREFIX + pid)
        try:
            app.steering.deliver_steer(lead_ctx, job, said, mid, shown=text, requeue=again)
        except SteerRefused as exc:  # Nothing was sent (rule 6).
            return Handed(REFUSED, str(exc))
        except SteerUncertain:
            return Handed(UNCERTAIN, "")
        try:
            projects.update(state, pid, project_loop.owner_spoke)
        except (KeyError, ValueError, OSError):
            pass
        return Handed(STEERED, "")
    append_history(lead_ctx.history_path, "user", text, {"message_id": mid})
    if app.submission.enqueue_chat_job(lead_ctx, text, chat, mid, title=name, source=origin,
                                       **({"prompt_content": prompt} if prompt else {})) is None:
        return Handed(UNCONFIRMED, "")
    return Handed(QUEUED, "")


def card_url_of(state_dir, record, profile=None) -> str:
    """Applink to ``record``'s 专项卡, or '' when the project has no card yet or the link cannot be read."""
    lead, card_mid = str(record.get("lead_topic_id") or ""), projects.card_message(record)
    if not (lead and card_mid):
        return ""
    try:
        return link_for(state_dir, lead, card=card_mid, profile=profile)
    except (OSError, ValueError, RuntimeError):
        return ""


def open_form(ctx, messenger, voice, chat, record, event_id, *, running=False, log=None) -> str:
    """Send a top-level direct-talk form card for ``record``'s lead, route replies on it to the lead, and record its
    ownership in ``browse-cards/`` so ``ProjectTalk.submit`` can validate later submits. Returns the sent message id."""
    state = Path(ctx.state_dir)
    pid, lead = str(record.get("id") or ""), str(record.get("lead_topic_id") or "")
    name = cut(record.get("name"), 30) or "专项"
    url = card_url_of(state, record, getattr(ctx, "profile", None))
    built = project_talk_form(name, {"kind": TALK_SEND_KIND, "project_id": pid}, running=running, card_url=url)
    _, mid = messenger.create_and_send_card(ctx.profile, chat, built, voice.key("project-talk", event_id), voice=voice)
    if not mid:
        if log is not None:
            log(f"project talk form not sent project={pid[:8]}")
        return ""
    if lead:
        remember_topic_message(state, lead, chat, mid)
        route_message(state, chat, mid, lead, holder=lead)
    write_json(state / "browse-cards" / (voice.safe_key(mid) + ".json"),
               {"topic_id": lead, "chat_id": chat, "project_id": pid})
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
        event_id = str(event.get("event_id") or "")
        if not event_id:
            event_id = str(event.get("message_id") or "")
        record = projects.read_record(ctx.state_dir, pid) if pid else None
        if not record or not chat or record.get("chat_id") != chat:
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
        mapping = state / "browse-cards" / (self.voice.safe_key(source) + ".json")
        saved_card = read_json(mapping) if source and mapping.exists() else {}
        if saved_card.get("chat_id") != chat or saved_card.get("project_id") != pid:
            self.messenger.send_message(ctx.profile, chat, "这张对话卡已失效，请重新点「找负责人」。",
                                        self.voice.key("project-talk-stale", source or pid), voice=self.voice)
            return
        fields = form_fields(event) or {}
        text = str(fields.get("message") or "").strip()
        url = card_url_of(state, record, getattr(ctx, "profile", None))
        submit_raw = {"kind": TALK_SEND_KIND, "project_id": pid}
        if not text:
            self._repaint(ctx, chat, source, project_talk_form(name, submit_raw, card_url=url, notice="⚠️ 还没写要说的话。"))
            return
        if record.get("state") == projects.CANCELLED:
            self._repaint(ctx, chat, source, project_talk_sent(
                name, text, card_url=url, note_text=f"专项「{name}」已结束，这条消息没有发出。"))
            return
        mid = "talk-" + self.voice.safe_key(source)
        origin = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER,
                                  origin={"message_id": source}, via="card")
        # Idempotency (``hand_over``): a double-click on a slow client repaints the receipt without sending a second message.
        handed = hand_over(SimpleNamespace(state_dir=ctx.state_dir, topics=self.env.topics), record, text, mid, origin)
        if handed.how == MISSING:
            built = project_talk_form(name, submit_raw, card_url=url, text=text,
                                      notice="⚠️ 负责人话题读不到，这次没有发出。内容已保留，可稍后再试。")
        elif handed.how == PAUSED:
            built = project_talk_form(name, submit_raw, running=True, card_url=url, text=text,
                                      notice="⚠️ 负责人正在等你回答问题，先回答问题卡，或直接引用专项卡回复。")
        elif handed.how == REFUSED:
            built = project_talk_form(name, submit_raw, running=True, card_url=url, text=text,
                                      notice=f"⚠️ 没有发出：{handed.detail}。内容已保留，可直接再次提交。")
        elif handed.how == UNCERTAIN:
            built = project_talk_sent(name, text, card_url=url, note_text=f"可能已补充给「{name}」负责人，送达未确认，请勿重复提交。")
        elif handed.how == UNCONFIRMED:
            built = project_talk_form(name, submit_raw, card_url=url, text=text,
                                      notice="⚠️ 没有发出：模型配置无法确认。内容已保留，可稍后再试。")
        else:
            built = project_talk_sent(name, text, steered=handed.how == STEERED, card_url=url)
        self._repaint(ctx, chat, source, built)

    def _repaint(self, ctx, chat, source, built) -> None:
        if not (source and self.messenger.patch_card(ctx.profile, source, built)):
            summary = built.get("config", {}).get("summary", {}).get("content") or "消息已处理"
            self.messenger.send_message(ctx.profile, chat, summary, self.voice.key("project-talk-note", source or chat),
                                        voice=self.voice)
