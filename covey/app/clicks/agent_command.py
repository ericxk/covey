"""直答话题 at the Bridge (docs/usage.md 直答话题, core/agent_command.py): ``/agent <要做的事>`` at a chat's top level opens a
topic of its own under that message, past the butler, started at once with what a launch card would preselect (no
launch card), and marked so that every turn of it is quiet (core/placement.py ANSWER_ROLE): OnIt, then DONE or CrossMark on
the message, the answer a Markdown message in its thread, no task card.

``AgentCommand.take`` is called by app/clicks/card_routing.py for each admitted message before the butler and the topics
route it. It answers the message it takes (None) or gives back the event to route on:

- ``/agent …`` at the top level (no thread; a quoted message is read for the model but chooses no topic): a new topic,
  marked, its message handed to the topic's app as routed (``open``); ``/agent`` alone gets one line on how to use it.
- In a 直答话题's thread: ``/stop`` (``/停止``, ``/停``), or a stop word while a turn of it is queued or running, stops them as
  a task card's 停止 would (``stop``); a message that starts with ``/agent`` goes on in the topic without the command.
- Anything else, the proxy's group, and every message with COVEY_AGENT_COMMAND off: the event as it came.

Who is served was decided before (app/access.py admit): a group's member may open one where the group is open."""
from __future__ import annotations

import dataclasses
import json

from covey.app.channels.plain_presenter import PlainPresenter, resolve_plain_channel
from covey.core import agent_command, inbound_ledger, timing
from covey.core.topics import message_topic, read_topic, set_answer_only
from covey.core.track_route import STOP_MAX, STOP_WORDS, squash
from covey.feishu.message_parts import collect_message_parts, text_message_texts

USAGE = ("在 /agent 后面写上要做的事，例如：/agent 总结一下这个仓库最近一周的改动。"
         "我会单开一个话题去做，不发过程卡片，做完只在你这条消息下面回复答案。")
STOPPED = "已停下这个话题里的 {n} 个任务（在跑的命令可能要过一会儿才停）。"
NOTHING = "这个话题现在没有在做的事。"
SLASH_STOPS = frozenset({"/stop", "/停止", "/停"})
MESSAGE_TYPES = frozenset({"", "text", "post"})
ROUTING_ONLY = ("root_id", "parent_id", "reply_to")  # What a /agent message's new topic is not chosen by.


def first_text(event) -> str:
    """The first text of ``event``'s message as slash commands read it (app/panels/bot_menu.py slash_key), '' for none or a
    message that is not text or a post."""
    if str(event.get("message_type") or "") not in MESSAGE_TYPES:
        return ""
    raw = str(event.get("content") or "")
    parts, _, _ = collect_message_parts(raw)
    if not parts:
        parts = text_message_texts(raw, plain=True)
    return parts[0] if parts else ""


def is_stop(text) -> bool:
    """``/stop`` and its Chinese forms, or a whole sentence that is a stop word (core/track_route.py STOP_WORDS)."""
    text = str(text or "").strip()
    sentence = squash(text)
    return text.lower() in SLASH_STOPS or (sentence in STOP_WORDS and len(sentence) <= STOP_MAX)


class AgentCommand:
    """``/agent`` and the messages in a 直答话题's thread, before the butler and the topics route them."""

    def __init__(self, runtime, topics, messenger, voice):
        self.runtime, self.topics, self.messenger, self.voice = runtime, topics, messenger, voice

    def take(self, ctx, event):
        """None when ``event`` (an admitted message, its bot @ stripped) was answered here, else the event to route on."""
        chat = str(event.get("chat_id") or "")
        if not chat or self.runtime.access.proxy_chat(chat):
            return event
        if str(event.get("thread_id") or ""):
            return self.in_thread(ctx, event, chat)
        if not agent_command.enabled():
            return event
        text = first_text(event)
        request = agent_command.request_of(text)
        if request is None:
            return event
        message = str(event.get("message_id") or event.get("id") or "")
        stripped = {**event, "content": agent_command.without_command(str(event.get("content") or ""))}
        _, images, files = collect_message_parts(str(stripped.get("content") or ""))
        if not request and not images and not files:
            inbound_ledger.note(ctx.state_dir, message, "command")
            timing.outcome("agent:usage")
            self.messenger.reply(dataclasses.replace(ctx, reply_to_message_id=message), chat, USAGE,
                                 self.voice.key("agent-usage", message), voice=self.voice)
            return None
        self.open(ctx, stripped, chat, message)
        return None

    def open(self, ctx, event, chat, message) -> None:
        """A new topic under ``message`` (its quoted message, if any, is read for the model as ever but does not choose the
        topic), marked a 直答话题 before its job is submitted, the message handed to its app as routed: the submission starts
        it at once (app/submission.py) and every turn of it is quiet (core/placement.py)."""
        routing = {name: value for name, value in event.items() if name not in ROUTING_ONLY}
        routed = self.topics.route_or_refuse(ctx, routing)
        if routed is None:
            return  # Its notice was sent; the ledger says refused.
        app, target = routed
        try:
            fresh = str(read_topic(target).get("root_id") or "") == message
        except (OSError, ValueError):
            fresh = False
        if fresh:
            set_answer_only(target.state_dir, target.topic_id)
        timing.outcome("agent")
        self.runtime.log(f"agent topic={target.topic_id[-8:]} message={message[-10:]} marked={fresh}")
        app.handle_event(event, target, routed=True)

    def open_channel(self, ctx, event, request_text: str) -> None:
        """Open a direct-answer topic for ``/agent <request>`` arriving from an external plain-text channel."""
        synthetic = {
            "chat_id": event.chat_id,
            "sender_id": event.actor_id,
            "message_id": event.message_id,
            "event_id": event.event_id,
            "chat_type": event.chat_type,
            "message_type": "text",
            "content": json.dumps({"text": request_text}, ensure_ascii=False),
        }
        ch_ctx = dataclasses.replace(
            ctx,
            channel=event.channel,
            account_id=event.account_id,
            options={**ctx.options, "reply_chat_id": event.chat_id, "reply_peer_id": event.raw_peer_id},
        )
        routed = self.topics.route_or_refuse(ch_ctx, synthetic)
        if routed is None:
            return
        app, target = routed
        target = dataclasses.replace(
            target,
            channel=event.channel,
            account_id=event.account_id,
            options={**target.options, "reply_chat_id": event.chat_id, "reply_peer_id": event.raw_peer_id},
        )
        try:
            fresh = str(read_topic(target).get("root_id") or "") == event.message_id
        except (OSError, ValueError):
            fresh = False
        if fresh:
            set_answer_only(target.state_dir, target.topic_id)
        timing.outcome("agent")
        self.runtime.log(f"agent channel={event.channel} topic={target.topic_id[-8:]} message={event.message_id[-10:]} marked={fresh}")
        app.handle_event(synthetic, target, fetch_message_details=False, routed=True)

    def in_thread(self, ctx, event, chat):
        """A message in a thread: in a 直答话题's, a stop stops its tasks (None), and a leading ``/agent`` is taken off; any
        other thread's message as it came."""
        root = str(event.get("root_id") or event.get("thread_id") or "")
        topic = message_topic(ctx.state_dir, chat, root) if root else ""
        if not topic or not agent_command.answer_only(ctx.state_dir, topic):
            return event
        text = first_text(event)
        if is_stop(text):
            return self.stop(ctx, event, chat, topic, text)
        if agent_command.request_of(text):
            return {**event, "content": agent_command.without_command(str(event.get("content") or ""))}
        return event

    def stop(self, ctx, event, chat, topic, text):
        """Stop the queued and running tasks of the 直答话题 ``topic`` as their card's 停止 would (by the owner's word), and
        say so in its thread; a bare stop word with nothing to stop is an ordinary message (the event back)."""
        from covey.app.project.project_clicks import stop_tasks

        message = str(event.get("message_id") or event.get("id") or "")
        jobs = self.runtime.jobs.open_in_topic(topic, chat)
        if not jobs and str(text or "").strip().lower() not in SLASH_STOPS:
            return event
        found = self.topics.target(ctx.state_dir, topic, chat) if jobs else None
        where = found[1] if found else ctx
        stopped = stop_tasks(found[0].controls, where, [topic], chat, f"agent-stop-{message}", by="word") if found else 0
        inbound_ledger.note(ctx.state_dir, message, "stop_word", topic_id=topic)
        timing.outcome("agent:stop")
        self.runtime.log(f"agent topic={topic[-8:]} stop message={message[-10:]} stopped={stopped}")
        reply_text = STOPPED.format(n=stopped) if stopped else NOTHING
        plain_route = resolve_plain_channel(self.runtime, {"chat_id": chat}, where)
        if plain_route is not None:
            presenter = getattr(self.runtime, "plain_presenter", None) or PlainPresenter()
            presenter.deliver_text(
                plain_route[0], plain_route[1],
                delivery_key=f"agent-stop:{message}", text=reply_text, kind="note",
            )
            return None
        self.messenger.reply(dataclasses.replace(where, reply_to_message_id=message), chat,
                             reply_text, self.voice.key("agent-stop", message), voice=self.voice)
        return None
