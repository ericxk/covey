"""群里点名负责人, when COVEY_LEAD_MENTIONS=1: the owner's message that @s the bot at a group's top level and names the lead
of one live project goes to that lead, past the butler and the group's own topics, as words typed to it on its card do
(app/project/project_talk.py hand_over; docs/projects.md 群里点名负责人). Off by default.

A lead is named by the name its profile gives it (core/projects.py LeadProfile), its project's name, or that name and
负责人 ("发布负责人"), written at the start of the message or right after an @ that is no person's mention, and followed by
punctuation, a space or the end (``named``). What the message quotes is not read for it: fenced code, inline code and
quoted lines (``addressed``). A project is live when it is on or folded away for being idle (the owner's word opens it).

The lead answers where it lives, its project's chat: the owner's private chat, or the personal group it was made in. A
message from another group gets one line there that says whom it went to and where the answer comes. Off, a message that
is not the owner's, not at a group's top level, or names no lead or several, nothing here reads a record and the message
goes on as before."""
from __future__ import annotations

import re

from covey.app.project import project_talk
from covey.core import inbound_ledger, projects, timing, turn_source
from covey.core.process_env import env_flag
from covey.core.text import cut

SWITCH = "COVEY_LEAD_MENTIONS"
MESSAGE_TYPES = frozenset({"", "text", "post"})  # A text or a post: what a group's message to the bot says in words.
FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)  # A fenced code block; one left open runs to the end.
INLINE = re.compile(r"`[^`\n]*`")
QUOTE_MARKS = (">", "＞")
AT_MARKS = "@＠"
LEAD_WORD = "负责人"


def enabled(environ=None) -> bool:
    """Whether COVEY_LEAD_MENTIONS is on (``1``; unset is off), read on every call."""
    return env_flag(SWITCH, False, environ)


def addressed(text, mentions=()) -> str:
    """``text`` as it addresses someone: without fenced code, inline code and quoted lines (> …), the @ of each person
    ``mentions`` names (a real mention, ``{name}``) taken out, its whitespace runs one space."""
    text = INLINE.sub(" ", FENCE.sub("\n", str(text or "")))
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(QUOTE_MARKS))
    for mention in mentions:
        name = str(mention.get("name") or "").lstrip("@") if isinstance(mention, dict) else ""
        if name:
            text = re.sub(f"[{AT_MARKS}]{re.escape(name)}", " ", text)
    return " ".join(text.split())


def names_of(record) -> tuple:
    """What the lead of ``record`` answers to: its own name (its profile's), its project's name, and that name with 负责人."""
    project = " ".join(str(record.get("name") or "").split())
    found = (projects.lead_profile(record).name, project, project + LEAD_WORD if project else "")
    return tuple(dict.fromkeys(name for name in found if name))


def calls(text, name) -> bool:
    """Whether ``text`` (``addressed``) calls ``name``: at its start or right after an @, and not run on into a longer word
    (punctuation, a space or the end after it: "阿哲，看下" and "@阿哲 看下" call 阿哲, "阿哲哥" and "阿哲帮我" do not)."""
    return re.search(rf"(?:\A|[{AT_MARKS}]){re.escape(name)}(?!\w)", text, re.IGNORECASE) is not None


def live(record) -> bool:
    """Whether the lead of ``record`` can be named: its project is on, or folded away for being idle."""
    return projects.state_of(record) == projects.ACTIVE or projects.folded(record)


def named(text, records):
    """The one record of ``records`` whose lead ``text`` (``addressed``) calls (``calls``, ``names_of``), of those ``live``;
    None when it calls none or several."""
    found = [record for record in records if live(record) and any(calls(text, name) for name in names_of(record))]
    return found[0] if len(found) == 1 else None


def lead_words(record) -> str:
    """Who the lead of ``record`` is, as the owner reads it: 专项「发布」的负责人阿哲, 专项「发布」的负责人."""
    return f"专项「{cut(record.get('name'), 30) or '专项'}」的负责人{projects.lead_profile(record).name}"


class LeadMentions:
    """``take`` is called by app/clicks/card_routing.py for each admitted message, before the butler's and the topics' routes."""

    def __init__(self, env) -> None:
        self.env = env
        self.runtime = env.runtime
        self.messenger = env.messenger
        self.voice = env.voice

    def take(self, ctx, event, admitted) -> bool:
        """Whether ``event`` (an admitted message, the bot's @ stripped) named a lead and was handed to it here."""
        if not enabled() or not projects.enabled() or not admitted.owner or not admitted.group:
            return False
        chat, message = str(event.get("chat_id") or ""), str(event.get("message_id") or event.get("id") or "")
        if not chat or not message or any(str(event.get(key) or "") for key in ("thread_id", "root_id", "parent_id")):
            return False  # A thread's message, or one quoting a message: the topic or the quote routes it.
        if str(event.get("message_type") or "") not in MESSAGE_TYPES or self.runtime.access.proxy_chat(chat):
            return False
        text = str(event.get("content") or "").strip()
        mentions = event.get("mentions") if isinstance(event.get("mentions"), list) else []
        record = named(addressed(text, mentions), projects.records(ctx.state_dir))
        if record is None:
            return False
        here = record.get("chat_id") == chat
        where = "这个群里" if here else "私聊里" if record.get("chat_id") == self.runtime.access.owner_chat() else "专项所在的群里"
        who = lead_words(record)
        prompt = (f"[Bridge 说明] 用户在飞书群里 @ 机器人点名交给你（{who}）；这是用户触发的一轮，不是自动唤醒，你的回复由 Bridge "
                  f"发在{where}" + ("" if here else "，群里只回了一句已转给你") + "。\n\n用户原话：\n"
                  + "\n".join("> " + line for line in text.split("\n")))
        origin = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER,
                                  origin={"message_id": message}, via="message")
        handed = project_talk.hand_over(self.env, record, text, "talk-" + self.voice.safe_key(message), origin, prompt)
        if handed.how in (project_talk.MISSING, project_talk.UNCONFIRMED):
            self.runtime.log(f"lead mention not handed project={str(record['id'])[:8]} why={handed.how}: routed as before")
            return False  # Nothing was sent: the message goes on as it would have.
        timing.outcome("lead")
        inbound_ledger.note(ctx.state_dir, message, "lead", topic_id=str(record.get("lead_topic_id") or ""))
        self.runtime.log(f"lead mention project={str(record['id'])[:8]} message={message[-10:]} {handed.how}")
        line = {project_talk.PAUSED: f"{who}在等你回答问题卡，这条没有转：先在{where}回答它。",
                project_talk.REFUSED: f"没有转给{who}：{handed.detail}。等它这一轮结束后再发一次。",
                project_talk.UNCERTAIN: f"可能已转给{who}，送达没有确认，别再发一次。"}.get(handed.how, "")
        if not line and not here:
            line = f"已转给{who}，它在{where}回你。"
        if line:
            self.messenger.send_message(ctx.profile, chat, line, self.voice.key("lead-mention", message),
                                        reply_to_message_id=message, voice=self.voice)
        return True
