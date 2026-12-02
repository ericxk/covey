"""转成专项提醒 (docs/projects.md 转成专项提醒, T1213): an ordinary topic that grew big or into several lines in its own thread is
offered, once, a card there that turns it into a project with one click; nothing changes without the click.

What the owner says in a topic's thread never reaches the butler, so a topic that started as a document and went on to code,
merge requests and experiments in its thread grew until it stalled (T1187's report: "在话题串里直接来回，轮数再多也不会转").
After each turn of an ordinary topic (``after_turn``, app/turns/detached.py after_job, the Bridge's side) any one of these
offers the card (``reason``): the turn's context at CONTEXT_TOKENS or more; the last LONG_TURNS turns each over LONG_SECONDS;
the topic started as reading or writing (RESEARCH) and the owner's words of this turn ask for heavy work (HEAVY).

- **Once**: the offer is written into the topic's flags (core/project_proposals.py ``change_topic``, key FLAG) before the card
  is sent, outside the lock (rule 1); a card that did not go out is not sent again, and a topic offered once, clicked or not,
  is never offered again.
- **The click** (``claim``, app/unified.py PANELS): the owner's only, each click once, the decision taken under the flags' lock.
  转成专项 makes a project of the topic (app/project/projects.py ``gather``, the way 整理专项's 建专项 does, its lead taking it
  on), named as the card's field says; 不管了 only ends the card. The card is redrawn whole (cards/topic_promote.py).
- **Which topics**: the owner's private chat with 专项 on (core/projects.py ``enabled``) and COVEY_PROJECT_NUDGE not off;
  an ordinary topic with a thread and a T number (not in a project, not the butler's family, not 代答, not a 咨询通道)."""
from __future__ import annotations

import re
import time
from pathlib import Path

from covey.app.card_lanes import after_ack
from covey.app.project import project_loop
from covey.app.project.tidy_words import TopicWords
from covey.cards import topic_promote as cards
from covey.core import butler, collab, projects, topic_gist, turn_source
from covey.core import project_proposals as proposals
from covey.core.jobs import find_job_record, never_started, topic_job_records
from covey.core.metrics import run_seconds
from covey.core.process_env import env_flag
from covey.core.state import claim_once
from covey.core.statuses import ENDED
from covey.core.text import cut
from covey.core.topics import load_topic, topic_label, topic_title

ENV = "COVEY_PROJECT_NUDGE"  # On unset (0/off: off); only with 专项 on.
FLAG = "promote"  # The topic's flags (core/project_proposals.py topic_flags): {at, why, message_id, decided, decided_at, project}.
CONTEXT_TOKENS = 400_000
LONG_SECONDS = 20 * 60
LONG_TURNS = 2
INBOUND = "inbound-messages"
# Where a topic started: reading, looking into or writing something, not changing it.
RESEARCH = re.compile(r"调研|文档|[Ww]iki|WIKI|报告|总结|梳理|排查|分析|解读|对比|评估|方案|review|Review|看看|了解|写一?份|出一?份")
# What the owner asks of it now: changing code, a merge request, a deploy, an experiment.
HEAVY = re.compile(r"改代码|写代码|开发|实现|重构|建\s*MR|提\s*MR|开\s*MR|合入|合进主干|合主干|revert|回滚|部署|上线|发版|跑实验|做实验|"
                   r"rollout|训练|跑评测|跑\s*[Bb]ench", re.IGNORECASE)


def enabled(environ=None) -> bool:
    """COVEY_PROJECT_NUDGE unset or anything but 0/off/false/no, with 专项 on (read on every call)."""
    return projects.enabled(environ) and env_flag(ENV, True, environ)


def ran(records) -> list:
    """The ended records of turns a backend ran, oldest first."""
    return sorted((record for record in records if record.get("status") in ENDED and not never_started(record)),
                  key=lambda record: int(record.get("job_id") or 0))


def heavy_now(start, words) -> bool:
    """Whether a topic that started as ``start`` (its title and first task) is asked for heavy work in ``words`` now: the
    start reads or writes (RESEARCH) and asks for no heavy work itself, the words do (HEAVY)."""
    start, words = str(start or ""), str(words or "")
    return bool(RESEARCH.search(start)) and not HEAVY.search(start) and bool(HEAVY.search(words))


def reason(records, record, start) -> str:
    """Why the topic of ``record`` (its turn that just ended; ``records`` the topic's, ``start`` its title and first task) is
    offered the card, '' when it is not."""
    tokens = record.get("context_tokens")
    if isinstance(tokens, (int, float)) and tokens >= CONTEXT_TOKENS:
        return f"上下文已到 {round(tokens / 10000)} 万 token"
    done = ran(records)
    last = done[-LONG_TURNS:]
    seconds = [run_seconds(row.get("timings")) for row in last]
    if len(last) == LONG_TURNS and all(isinstance(value, (int, float)) and value > LONG_SECONDS for value in seconds):
        return f"连续 {LONG_TURNS} 轮每轮都超过 {LONG_SECONDS // 60} 分钟"
    if turn_source.kind(record) in (turn_source.LEGACY, turn_source.OWNER) and heavy_now(start, record.get("user_text")):
        return "起初是看资料、写文档，现在要改代码、建 MR 或跑实验"
    return ""


def eligible(state, topic, chat, access) -> bool:
    """An ordinary topic of the owner's private chat with a thread and a T number: not in a project, not taken out of one by
    the owner, not the butler's family (a lead is of it), not a 代答 topic, not a 咨询通道."""
    if (not topic or not projects.TOPIC_RE.fullmatch(topic) or collab.is_channel(topic) or butler.is_butler_topic(topic, chat)
            or not access.agent_chat(chat) or projects.topic_project(state, topic) is not None
            or proposals.never_auto(state, topic)):
        return False  # never_auto: the owner took it out of a project (移出) and wants it ordinary.
    try:
        data = load_topic(Path(state), topic)
    except (OSError, ValueError):
        return False
    return (not data.get("proxy") and data.get("chat_id") == chat and bool(data.get("root_id"))
            and bool(topic_label(Path(state), topic)))


def start_text(state, topic, records) -> str:
    """The topic's title and its first task's words."""
    first = next((str(row.get("user_text") or "") for row in sorted(records, key=lambda row: int(row.get("job_id") or 0))
                  if row.get("user_text")), "")
    return " ".join(part for part in (topic_title(state, topic) or "", first) if part)


class TopicPromote:
    """转成专项提醒. ``runtime``: the log, the owner's access. ``messenger``, ``voice``: the card. ``env``:
    app/butler/butler_env.py ButlerEnv (``projects`` makes the project)."""

    def __init__(self, runtime, messenger, voice, env) -> None:
        self.runtime, self.messenger, self.voice, self.env = runtime, messenger, voice, env
        self.words = TopicWords(runtime)

    # Offering ----------------------------------------------------------------------------------------------------------

    def after_turn(self, job, ctx) -> None:
        """After a turn ended (the Bridge's side): the card in the topic's thread when it is to be offered. Never raises."""
        if getattr(self.runtime, "in_runner", False) or not enabled():
            return
        try:
            self._after_turn(job, ctx)
        except Exception as exc:  # noqa: BLE001 - the turn's end does not depend on it
            self.runtime.log(f"topic promote check failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}: {str(exc)[:160]}")

    def _after_turn(self, job, ctx) -> None:
        state = Path(ctx.state_dir)
        record = find_job_record(state, str(getattr(job, "message_id", "") or "")) or {}
        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        if record.get("status") not in ENDED or never_started(record) or not eligible(state, topic, chat, self.runtime.access):
            return
        if proposals.topic_flags(state, topic).get(FLAG):
            return  # Offered once already: never again, clicked or not.
        records = topic_job_records(state, topic, chat_id=chat)
        why = reason(records, record, start_text(state, topic, records))
        if not why:
            return
        offered = []

        def mark(flags):
            if not flags.get(FLAG):
                flags[FLAG] = {"at": round(time.time(), 3), "why": why, "job_id": record.get("job_id"), "message_id": ""}
                offered.append(True)
        proposals.change_topic(state, topic, mark)
        if offered:
            self.offer(ctx, chat, topic, why)

    def view(self, ctx, chat, topic, why) -> dict:
        state = Path(ctx.state_dir)
        rows = self.words.topic_rows(ctx, chat, [topic])
        return {"topic": topic, "row": rows[0] if rows else {}, "why": why,
                "name": cut(topic_title(state, topic) or "", 30), "state": cards.OPEN}

    def offer(self, ctx, chat, topic, why) -> bool:
        """The card sent in the topic's thread (outside every lock); its message id kept. Never sent twice: a send that
        failed is a log line."""
        state = Path(ctx.state_dir)
        root = str(load_topic(state, topic).get("root_id") or "")
        view = self.view(ctx, chat, topic, why)
        sent = []
        text = f"这个话题越做越大（{why}），要不要转成专项？"
        ok = self.messenger.send_message(ctx.profile, chat, text, self.voice.safe_key(self.voice.key("topic-promote", topic)),
                                         reply_to_message_id=root, voice=self.voice, card=cards.promote_card(view),
                                         on_card=sent.append)
        if not ok:
            self.runtime.log(f"topic promote card not sent topic={topic[:12]}")
            return False
        message = sent[0] if sent else ""
        proposals.change_topic(state, topic, lambda flags: (flags.get(FLAG) or {}).update(message_id=message, view=view))
        self.runtime.log(f"topic promote offered topic={topic[:12]} why={why}")
        return True

    # Clicks -------------------------------------------------------------------------------------------------------------

    @staticmethod
    def matches(raw):
        return isinstance(raw, dict) and raw.get("kind") in cards.KINDS

    def claim(self, ctx, event, raw, owner):
        """A click on the card (app/unified.py PANELS), else None. The owner's only; each click once; decided once."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        event_id = str(event.get("event_id") or "")
        if not event_id or not claim_once(Path(ctx.state_dir) / INBOUND, "promote-" + event_id):
            return "duplicate"
        state, topic = Path(ctx.state_dir), str(raw.get("topic") or "")
        if not projects.TOPIC_RE.fullmatch(topic):
            return "promote_bad_value"
        message = str(event.get("message_id") or "")
        chat = str(event.get("chat_id") or "")
        promote = raw["kind"] == cards.PROMOTE_KIND
        taken = []

        def decide(flags):
            offer = flags.get(FLAG)
            if isinstance(offer, dict) and not offer.get("decided"):
                offer.update(decided="promote" if promote else "skip", decided_at=round(time.time(), 3))
                taken.append(dict(offer))
        proposals.change_topic(state, topic, decide)
        if not taken:
            return "promote_decided"
        view = {**(taken[0].get("view") or {"topic": topic, "name": topic_title(state, topic) or ""})}
        if not promote:
            shown = {**view, "state": cards.SKIPPED, "note": "不管了：这个话题照常做，不会再提醒。"}
            after_ack(lambda: self.redraw(ctx, state, topic, message, shown))
            return "promote_skip"
        from covey.app.card_actions import form_fields
        name = " ".join(str((form_fields(event) or {}).get(cards.NAME_FIELD) or "").split()) or view.get("name") or ""
        after_ack(lambda: self.build(ctx, state, chat, topic, message, {**view, "name": name}, taken[0].get("why") or ""))
        return "promote"

    def build(self, ctx, state, chat, topic, message, view, why) -> None:
        """转成专项: the project of the topic (``gather``, keyed by the topic: a second try finds the same one), the card redrawn."""
        made, words = "", ""
        current = projects.topic_project(state, topic)
        projects_ = getattr(self.env, "projects", None)
        if current is not None:
            words = f"这个话题已经在专项「{projects.read_record(state, current.id).get('name') or '专项'}」里了。"
        elif projects_ is None:
            words = "专项没开，没转。"
        else:
            room = project_loop.make_room(state, self.runtime.log)
            if not room.ok:
                words = "没转：" + room.words + "。"
            else:
                goal = str(topic_gist.read(state, topic).get("goal") or "")
                made = projects_.gather(chat=chat or self.env.chat(), name=view.get("name") or "", goal=goal, topics=[topic],
                                        key="promote-" + topic, why=f"转成专项提醒：{why}", owner_named=True)
                words = (f"已转成专项「{view.get('name') or '专项'}」：专项卡在聊天区，负责人接着统筹，这个话题照常做。"
                         + project_loop.room_words(room) if made else "专项没建成，过一会儿对管家说“把这个话题转成专项”。")
        proposals.change_topic(state, topic, lambda flags: (flags.get(FLAG) or {}).update(project=made))
        self.redraw(ctx, state, topic, message, {**view, "state": cards.DONE if made else cards.FAILED, "note": words})
        self.runtime.log(f"topic promote {'made' if made else 'not made'} topic={topic[:12]} project={made[:8]}")

    def redraw(self, ctx, state, topic, message, view) -> bool:
        proposals.change_topic(state, topic, lambda flags: (flags.get(FLAG) or {}).update(view=view))
        return self.messenger.patch_card(ctx.profile, message, cards.promote_card(view)) if message else False
