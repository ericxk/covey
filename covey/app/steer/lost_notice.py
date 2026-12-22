"""The line that says a supplement (补充) was lost: whether it is said, where, and in what words. Every way one is lost ends
here (app/steer/steering.py ``tell_lost``): its turn ended before reading it, it may or may not have arrived, it could not be
queued as a turn of its own, or queuing it raised.

Its words are the owner's, and a chat's top level may have others in it, so ``place`` gives none rather than guess:

- a topic's: in its thread, only while the thread has a real Feishu message to say it under;
- the butler's and a project's lead's, which have no thread: under the owner's own message, else at the top level of a chat
  that is his alone (app/access.py top_level_allowed), by name;
- nowhere: a chat or topic Feishu shows nothing of (the web page's alone, a quiet branch, a 直答话题 answered on the page),
  a 代答 topic (its reader is the contact), a 协作 channel, a lead whose project is over or gone, and the butler or a lead with
  the butler off. The delivery record says it on the page all the same."""
from __future__ import annotations

from dataclasses import dataclass

from covey.app.access import top_level_allowed, topic_feishu_deliverable
from covey.app.project import project_end
from covey.core import agent_command, projects
from covey.core.attachments import message_words
from covey.core.butler import ROLE_LEAD, traits_at
from covey.core.deliveries import shown_preview
from covey.core.jobs import find_job_record
from covey.core.message_ref import feishu_reply_id
from covey.core.text import literal
from covey.core.topics import load_topic

# How it was lost, when its delivery record's status does not say: "" its turn did not take it (status "uncertain": it may
# have), else what became of queuing it as a turn of its own.
NOT_QUEUED, MAYBE_QUEUED = "not-queued", "maybe-queued"
PREVIEW_CHARS = 40
# Under the message itself, which says whose and which.
SUPPLEMENT_UNCERTAIN = "这条补充不确定送到了没有，没有重发。没看到回应的话再发一次。"
SUPPLEMENT_LOST = "这条补充这一轮没有读到，也没有重发。还需要的话再发一次。"


@dataclass(frozen=True)
class Place:
    """Where the line goes: a reply to the message ``reply_to`` ('' the chat's top level). ``who`` took the supplement, for a
    line at the top level ('' in a topic's own thread); ``quoted``: ``reply_to`` is the lost message itself."""

    reply_to: str
    who: str = ""
    quoted: bool = False


def place(access, ctx, record, chat, topic_id) -> tuple[Place | None, str]:
    """(where the line about ``record``, lost on its way to ``topic_id`` of ``chat``, is said, ""), or (None, why it is said
    nowhere). ``ctx``: a context of the topic, or of what lost it."""
    if not chat or not topic_feishu_deliverable(access, ctx.state_dir, chat, topic_id):
        return None, "not shown in Feishu"
    if agent_command.web_reply(find_job_record(ctx.state_dir, str(record.get("job_key") or "")) or {}) == agent_command.PAGE:
        return None, "answered on the page"
    try:
        topic = load_topic(ctx.state_dir, topic_id)
    except (OSError, ValueError):
        topic = {}  # The butler's may not be written yet; a topic without one has its thread from ``ctx`` alone.
    if topic.get("proxy"):
        return None, "a contact's topic"
    row = traits_at(ctx.state_dir, topic_id, chat)
    if row.has_thread:
        own = ctx.reply_to_message_id if getattr(ctx, "topic_id", "") == topic_id else ""
        root = feishu_reply_id(own) or feishu_reply_id(topic.get("root_id"))
        return (Place(root), "") if root else (None, "no Feishu message of its thread")
    if not (row.coordinator and row.own_turn):
        return None, "nothing runs there"
    who = "管家"
    if row.role == ROLE_LEAD:
        found = projects.topic_project(ctx.state_dir, topic_id)
        project = projects.read_record(ctx.state_dir, found.id) if found else {}
        if projects.lead_of(project) != topic_id or project_end.cause(project):
            return None, "its project is over"
        name = " ".join(str(project.get("name") or "").split())
        who = f"专项「{literal(name)}」负责人" if name else "专项负责人"
    his = feishu_reply_id(record.get("mid"))
    if his:
        return Place(his, who, quoted=True), ""
    if not top_level_allowed(ctx.state_dir, chat, access=access):
        return None, "others read the chat"
    return Place("", who), ""


def words(where, record, how="") -> str:
    """The line at ``where``. One that may have arrived, or may be queued already, is never asked for again outright: only when
    nothing answers it (a second copy would run twice)."""
    unsure = how == MAYBE_QUEUED or not how and record.get("status") in ("submitting", "uncertain")
    if where.quoted:
        return SUPPLEMENT_UNCERTAIN if unsure else SUPPLEMENT_LOST
    preview = " ".join(message_words(shown_preview(record)).split())
    if preview:
        preview = f"（「{literal(preview[:PREVIEW_CHARS])}{'…' if len(preview) > PREVIEW_CHARS else ''}」）"
    task = f"任务 #{record['job_id']}" if record.get("job_id") is not None else "上一轮"
    became = {"": f"没赶上{task}：在它读到之前任务就结束了，没有自动接着做",
              NOT_QUEUED: f"没赶上{task}，也没能自动重新排队",
              MAYBE_QUEUED: f"没赶上{task}，自动重新排队的结果没有确认，不会再排"}[how]
    if unsure and not how:
        became = f"不确定有没有送到{task}，没有重发"
    return f"{where.who}有一条补充{became}{preview}；{'没看到回应的话' if unsure else '需要的话'}再说一次。"
