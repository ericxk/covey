"""一键反馈 at the Bridge (docs/usage.md 一键反馈; the records: core/feedback.py): a problem the owner meets with Covey goes, with
what helps whoever looks into it, to the butler as a fixed request for a read-only look, and what becomes of it comes back to them.

- In (only the owner's; each collects the same material, ``material``): 反馈问题 on a stopped turn's card
  (cards/recovery.py FEEDBACK_KIND, app/turns/diag_summary.py ``feedback_action``: the topic and its turn, one report a turn),
  ``/反馈 <描述>`` at the top of their private chat or their own group (``handle_event``: the record is written before the event
  is let go, the hand-on runs in a thread of its own), and the web page's ``feedback_submit`` (app/web/web_ops.py, data contract
  v107: a topic and a turn when the page names them, and up to IMAGES_MAX pictures they masked in the page's annotator).
- Material: the turn's diagnosis block (app/turns/diag_summary.py ``summary``: version, ids, Harness and model, last good step,
  retries, the error, each with what looks like a secret hidden), its last steps in words (core/progress.py activity_words,
  never a command) and the release this Bridge runs. No log is taken whole and nothing is "masked" here but by ``redact``: a
  picture is one the owner masked themselves.
- Handed on (``hand_on``): a line of the bot's at the top of the owner's private chat (``SHOWN``), then a turn of the butler's
  on it with the turn source ``handover`` (the owner asked for it), as a 周期任务's turn is queued (app/panels/schedules.py
  to_butler); its model reads ``PROMPT``: hand it, by where it belongs, to a project's lead or a new topic, for a read-only
  look whose rules (``TOPIC_RULES``) go to that topic word for word. Without Feishu (a web-only Covey) there is no line to
  send: the turn runs on a message id of the page's shape (``WEB_MESSAGE``) in the owner's web space. The record's
  ``handoff`` is written ``sending`` before the line goes (AGENTS.md rule 1) and what came of it after; one that failed is
  never sent again by itself, the owner is told. One a stop left ``sending`` is taken as ``uncertain`` by a later ``tick``,
  one it stopped before ``sending`` (no ``handoff`` at all) as ``failed``.
- Followed (``tick``, every TICK seconds, and ``collect`` after each turn): the topics the butler's turn (and the turns that
  retried or resumed it) opened or handed it to (app/butler/butler_asks.py opened_topics_for_chain, and a project's lead for a
  ``project_send``: forwarded_projects_for_chain) and the ones that wrote ``feedback`` into their checkpoint are its links; a
  link moves it to 排查中, a checkpoint's ``state`` to 有结论 or 不修 with its summary; an opened topic's first turn that ended
  done is taken as the conclusion when no topic wrote one; a link's delivery written since the report came in, read as the
  page's 结果 layers read it (core/delivery_state.py), moves it to 修复已合入 once its commits landed and 已上线 once they are
  live. Only the owner's own topics move a report (``refusal``): never a shared group's, an outside 直答话题's or a 代答 one.
- Told (``tell``): each state after 已收到 once, in the notify chat (as 超时提醒's notices go), out of the quiet hours; with no
  channel to tell it in, it is left untold and asked again NO_CHANNEL_WAIT later.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from covey.app.butler import butler_asks
from covey.app.channels.plain_presenter import feishu_outcome, route_system_notice
from covey.app.project.project_facts import newest_job
from covey.app.turns import diag_summary
from covey.app.panels.bot_menu import slash_text
from covey.core import butler, delivery_pipeline, delivery_state, feedback, quiet_hours, turn_source, web_sync
from covey.core import progress as turn_progress
from covey.core.channels import SEND_NOT_SENT
from covey.core.checkpoint import read_checkpoint
from covey.core.history_storage import append_history, maybe_save_full_text
from covey.core.jobs import find_job_record, harness_of, topic_job_records
from covey.core.loops import every
from covey.core.plugin_manifest import host_covey_version
from covey.core.state import Unreadable, epoch_seconds
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_label, topic_number
from covey.core.trace_store import load_trace

TICK = 60  # Seconds between looks at the reports still open.
START_WAIT = 60  # Seconds after the Bridge starts before the first.
COMMAND = re.compile(r"/(?:反馈|feedback)(?:\s+(.*))?", re.IGNORECASE | re.DOTALL)
HELP = ("用法：/反馈 加一句遇到的问题，比如“/反馈 网页上问题卡点了提交没反应”。任务停住时可以点任务卡上的「反馈问题」，"
        "网页上还能带打码后的截图。")
SHOWN_CHARS = 200
TOLD_CHARS = 30  # The owner's words in a notice.
CONCLUSION_CHARS = 300  # Of an opened topic's answer, taken as the conclusion when no topic wrote one.
DONE = "done"
STALE_SENDING = 600  # Seconds a hand-on may be left ``sending`` (or not begun) before it is taken as cut off by a stop (``tick``).
# Seconds the notices wait after one found no channel to go to: longer than app/channels/registry.py PUSH_DEDUP_SECONDS, so the
# notice key that one claimed there is free again when the next is tried.
NO_CHANNEL_WAIT = 600
WEB_MESSAGE = web_sync.PREFIX + "feedback-{fid}"  # Without Feishu, the butler's turn's message id (core/channel_ids.py WEB_MESSAGE_ID).
HELD_NOTE = "，自动上线停住了"  # A 修复已合入 history note's end when the release of its commits stopped (core/delivery_state.py held).

# The bot's line at the top of the private chat, which the butler's turn runs on.
SHOWN = "📮 反馈 {fid} · {category}\n{text}\n{where}已转给管家安排只读排查。"
# What a topic that looks into it is held to: the butler passes it on word for word (``PROMPT``).
TOPIC_RULES = (
    "- 这是反馈 {fid} 的只读排查：查清根因，给出修法（改哪里、怎么改、风险和怎么验证），不改代码、不部署、不发消息。\n"
    "- 材料在 {brief}（已脱敏：分类、描述、话题和任务号、诊断摘要、最近执行过程、版本、Harness 和模型、截图路径），先读它。\n"
    "- 开工时在检查点写 \"feedback\": {{\"id\": \"{fid}\"}}；查出结论时写 "
    "\"feedback\": {{\"id\": \"{fid}\", \"state\": \"concluded\", \"summary\": \"根因和修法，两三句\"}}；"
    "判断不用修时 state 写 \"wontfix\"，summary 写原因。\n"
    "- 之后动手修的话题也在检查点写 \"feedback\": {{\"id\": \"{fid}\"}}：修复合入和上线会自动告诉反馈人。")
PROMPT = (
    "{shown}\n\n"
    "这是用户用「一键反馈」交来的 Covey 问题（反馈 {fid}），请按归属安排一次只读排查：\n"
    "1. 有专门管 Covey 本身问题的专项，就用 project_send 交给它的负责人；没有就用 topic_start 开一个新话题。不要自己排查，"
    "不要推回给用户，也不要用 schedule_set。\n"
    "2. 交出去的任务说明里原样带上下面「排查要求」整段。\n"
    "3. 回复用户一句交给了谁。\n\n"
    "反馈材料摘要：\n{facts}\n\n"
    "排查要求：\n{rules}")
NO_CHAT = "还不知道你和机器人的飞书私聊，没能转给管家；先在飞书里给机器人发一句话，再交一次"
HANDED_WORDS = {
    "no_butler": "管家没开，没能转出去；可以把反馈编号发给管家，或在网页「我的反馈」里看材料",
    "failed": "转给管家的消息没发出去",
    "uncertain": "转给管家的消息可能已发出但没确认，没有再发",
    "not_queued": "消息发出去了，但管家这一轮没排上",
}
NOTICE = {
    feedback.INVESTIGATING: "📮 反馈 {fid}「{text}」排查中：{links}在看。",
    feedback.CONCLUDED: "📮 反馈 {fid}「{text}」有结论：{conclusion}",
    feedback.MERGED: "📮 反馈 {fid}「{text}」的修复已合入{links_tail}{held}，上线后会再告诉你。",
    feedback.RELEASED: "📮 反馈 {fid}「{text}」的修复已上线{links_tail}，可以再试试。",
    feedback.WONTFIX: "📮 反馈 {fid}「{text}」决定不修：{conclusion}",
}
LANDED_STAGES = frozenset(delivery_state.ORDER[delivery_state.ORDER.index(delivery_pipeline.LANDED):])
LIVE_STAGES = delivery_state.LIVE_STAGES
VIA_SOURCES = {"card": "card", "slash": "message", "web": "web"}  # core/turn_source.py VIAS of each way in.


def recent_steps(snapshot, limit=feedback.STEPS_KEPT) -> list[str]:
    """The last ``limit`` steps of the main task in ``snapshot`` (a trace), oldest first, each as "HH:MM:SS <what it did>
    (<status>)" in core/progress.py's words, never a command."""
    rows = []
    for step in ((snapshot or {}).get("steps") or {}).values():
        if not isinstance(step, dict) or step.get("agent_id") is not None:
            continue
        at = step.get("started")
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            rows.append((at, step))
    rows.sort(key=lambda row: row[0])
    return [f"{time.strftime('%H:%M:%S', time.localtime(at))} {turn_progress.activity_words(step)}"
            f"（{step.get('status') or '?'}）" for at, step in rows[-limit:]]


def brief_text(record, own) -> str:
    """The brief a looking topic reads first (``feedback.BRIEF`` in the report's folder ``own``): every collected field."""
    topic = record.get("topic_label") or ""
    lines = [f"# 反馈 {record['id']}", "",
             f"- 分类：{feedback.CATEGORY_WORDS.get(record['category'], record['category'])}",
             f"- 来路：{feedback.VIA_WORDS.get(record['via'], record['via'])}",
             f"- 话题：{topic}（{record['topic_id']}）" if record.get("topic_id") else "- 话题：没有关联话题",
             f"- 任务：#{record['job_id']}" if record.get("job_id") else "- 任务：没有关联任务",
             f"- 版本：{record.get('version') or '没读到'}",
             f"- Harness 和模型：{' · '.join(part for part in (record.get('harness'), record.get('model')) if part) or '没有关联任务'}"]
    images = record.get("images") or []
    lines.append("- 截图（用户自己打过码）：" + ("、".join(str(own / image["name"]) for image in images) if images else "没有"))
    lines += ["", "## 描述", "", record.get("text") or "（没有写，见诊断摘要）"]
    if record.get("diag"):
        lines += ["", "## 诊断摘要（像密钥的字样已打码）", "", "```text", record["diag"], "```"]
    if record.get("steps"):
        lines += ["", "## 最近执行过程", "", *(f"- {step}" for step in record["steps"])]
    return "\n".join(lines) + "\n"


def facts(record) -> str:
    """The few lines the butler's model reads to judge where a report belongs."""
    where = " · ".join(part for part in (
        f"话题 {record['topic_label']}" if record.get("topic_label") else "",
        f"任务 #{record['job_id']}" if record.get("job_id") else "",
        " ".join(part for part in (record.get("harness"), record.get("model")) if part)) if part)
    return "\n".join(line for line in (
        f"- 分类：{feedback.CATEGORY_WORDS.get(record['category'], record['category'])}（{feedback.VIA_WORDS[record['via']]}）",
        f"- 描述：{record.get('text') or '（没有写）'}",
        f"- 出在：{where}" if where else "",
        f"- 版本：{record.get('version')}" if record.get("version") else "") if line)


def notice_text(record) -> str:
    """What the reporter is told of ``record``'s state now (``NOTICE``)."""
    links = "、".join(row.get("label") or row["topic_id"][:8] for row in record.get("links", []))
    held = any(row["state"] == feedback.MERGED and str(row.get("note") or "").endswith(HELD_NOTE) for row in record["history"])
    return NOTICE[record["state"]].format(
        fid=record["id"], text=cut(record["text"] or feedback.CATEGORY_WORDS[record["category"]], TOLD_CHARS),
        links=links or "管家安排的话题", links_tail=f"（{links}）" if links else "", held="，但自动上线停住了" if held else "",
        conclusion=record.get("conclusion") or "排查的话题没写原因")


def started(job) -> float | None:
    """When ``job`` (a job record) was made, in epoch seconds; None when it does not say."""
    began = job.get("created_at")
    return float(began) if isinstance(began, (int, float)) and not isinstance(began, bool) else epoch_seconds(began)


class Feedback:
    """The feature object (app/unified.py): its thread, the slash command, and what the card click, the web page and the
    after-turn collect call. ``on_change``: told (no arguments) after a record changed, for the web page's push."""

    name = "feedback"

    def __init__(self, runtime, topics, messenger, voice, butler_feature) -> None:
        self.runtime, self.topics, self.messenger, self.voice, self.butler = runtime, topics, messenger, voice, butler_feature
        self.on_change = None
        self.looker = None  # core/delivery_state.py Looker, the state directory's (on the first look).
        self.card_lock = threading.Lock()  # One report a turn from its card, however many clicks come at once.
        self.quiet_until = 0.0  # No notice is tried before this (NO_CHANNEL_WAIT after one found no channel).

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    # -- collect ---------------------------------------------------------------------------------------------------------

    def release(self, state) -> tuple[str, str]:
        """(the release this Bridge runs, with its commit; its Manager generation), as 复制诊断 names them."""
        return (diag_summary.code_version(Path(self.runtime.script_path).resolve().parents[1]),
                diag_summary.manager_generation(state))

    def material(self, state, topic_id, job=None) -> dict:
        """The Draft fields of a report on ``topic_id`` (its turn ``job``, else its newest; '' topic: none): the topic's label,
        the turn's ids, Harness and model, its diagnosis block and last steps, and the version. A block that cannot be read
        is left out and logged: the report goes on without it."""
        release, generation = self.release(state)
        version = f"Covey {host_covey_version()} · Bridge {release}（第 {generation} 代）"
        if not topic_id:
            return {"version": version}
        job = job if job is not None else newest_job(state, topic_id)
        found = {"topic_id": topic_id, "topic_label": topic_label(state, topic_id), "version": version}
        if not job:
            return {**found, "harness": str(load_topic(state, topic_id).get("harness_id") or "")}
        found.update(job_id=int(job.get("job_id") or 0), job_key=str(job.get("key") or ""),
                     harness=harness_of(job),
                     model=" ".join(str(job.get(name) or "") for name in ("model", "effort")).strip())
        try:
            found["diag"] = diag_summary.summary(state, job, bridge_release=release, generation=generation)
            snapshot = load_trace(state, job) if job.get("key") else job.get("trace_snapshot")
            found["steps"] = tuple(recent_steps(snapshot))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.runtime.log(f"feedback material partly unread job=#{job.get('job_id')}: {type(exc).__name__}")
        return found

    def submit(self, state, category, text, via, *, chat, topic_id="", job=None, message_id="", images=()) -> dict:
        """A report of the owner's: written (``write``), then handed on to the butler (``pass_on``). The record as it stands
        after the hand-on; core/feedback.py Refused when it cannot be taken."""
        record = self.write(state, category, text, via, chat=chat, topic_id=topic_id, job=job, images=images)
        return self.pass_on(state, record, message_id)

    def write(self, state, category, text, via, *, chat, topic_id="", job=None, images=()) -> dict:
        """A report's record written with the material, its brief beside it: the record; Refused when it cannot be taken."""
        state = Path(state)
        draft = feedback.Draft(category=category, text=text, via=via, reporter=self.runtime.access.owner_id(), chat_id=chat,
                               **self.material(state, topic_id, job))
        record = feedback.create(state, draft, time.time(), images)
        own = feedback.files_dir(state, record["id"])
        (own / feedback.BRIEF).write_text(brief_text(record, own), encoding="utf-8")
        self.runtime.log(f"feedback {record['id']} taken via={via} topic={topic_id[-8:]} job=#{record.get('job_id') or '-'}")
        return record

    def pass_on(self, state, record, message_id="") -> dict:
        """``record`` handed on to the butler (``hand_on``) and the page told: the record as it stands after."""
        state = Path(state)
        self.hand_on(state, record, message_id)
        self.changed()
        return feedback.read(state, record["id"]) or record

    # -- hand on ---------------------------------------------------------------------------------------------------------

    def hand_on(self, state, record, message_id="") -> None:
        """``record`` to the butler (the module docstring): ``handoff`` written ``sending`` first, then what came of it."""
        fid, access = record["id"], self.runtime.access
        chat, owner = access.owner_space(), access.owner_id()
        where = " · ".join(part for part in (record.get("topic_label"), f"任务 #{record['job_id']}" if record.get("job_id")
                                             else "") if part)
        shown = SHOWN.format(fid=fid, category=feedback.CATEGORY_WORDS[record["category"]],
                             text=cut(record.get("text") or "（没有写，带了诊断摘要）", SHOWN_CHARS),
                             where=f"来自 {where}，" if where else "")
        rules = TOPIC_RULES.format(fid=fid, brief=feedback.files_dir(state, fid) / feedback.BRIEF)
        prompt = PROMPT.format(shown=shown, fid=fid, facts=facts(record), rules=rules)
        source = turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER, via=VIA_SOURCES[record["via"]],
                                  origin={"chat": chat, **({"message_id": message_id} if message_id else {}),
                                          **({"topic": record["topic_id"]} if record.get("topic_id") else {})})
        feedback.handed(state, fid, time.time(), state="sending")
        outcome, message, queued, why = "failed", "", "", ""
        try:
            base = self.topics.apps[self.topics.default].harness.context
            event = {"chat_id": chat, "chat_type": "p2p", "sender_id": owner, "sender_type": "user", "message_type": "text"}
            app = self.butler.app_for(base, event, True) if chat else None
            if not chat:  # Feishu on, the owner's private chat with the bot not known yet.
                why = NO_CHAT
            elif app is None:
                outcome = "no_butler"
            elif not access.feishu_deliverable(chat):  # No Feishu: no line to send, the turn runs on the page's own id.
                message, outcome = WEB_MESSAGE.format(fid=fid), "not_queued"
            else:
                outcome = "uncertain"
                message = self.messenger.send_text(base.profile, chat, shown, self.voice.safe_key(f"feedback-{fid}"))
                if not message:
                    outcome = "failed" if feishu_outcome(self.messenger, message) == SEND_NOT_SENT else "uncertain"
                else:
                    outcome = "not_queued"
            if message:
                queued = self.queue(state, base, app, chat, message, shown, prompt, owner, source)
                outcome = "sent" if queued else "not_queued"
        except Exception as exc:  # noqa: BLE001 - said on the record and to the owner; never sent again by itself
            self.runtime.log(f"feedback {fid} hand-on raised as {outcome}: {type(exc).__name__}: {cut(str(exc), 200)}")
        feedback.handed(state, fid, time.time(), state=outcome, message_id=message, butler_job=queued,
                        why=why or HANDED_WORDS.get(outcome, ""))
        self.runtime.log(f"feedback {fid} hand-on {outcome}" + (f" message={message[-8:]}" if message else ""))

    def queue(self, state, base, app, chat, message, shown, prompt, owner, source) -> str:
        """The butler's turn on the bot's ``message`` (app/panels/schedules.py to_butler): the message id of its job, '' when it
        was not queued (the butler's model settings refused it, said under the message)."""
        app = self.topics.apps.get(self.butler.keep_topic(base, app, chat)) or app
        topic = butler.butler_topic_id(chat)
        remember_topic_message(state, topic, chat, message)
        target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if target.topic_id != topic or app.submission.precheck(target, chat, message):
            return ""
        full_path = maybe_save_full_text(target.history_path, message, shown, prompt)
        append_history(target.history_path, "user", shown, {"message_id": message, "chat_id": chat, "sender_id": owner,
                                                             **({"full_text_path": full_path} if full_path else {})})
        job = app.submission.enqueue_chat_job(target, shown, chat, message, prompt_content=prompt, sender_id=owner,
                                              source=source)
        return "" if job is None else str(getattr(job, "message_id", "") or message)

    def receipt(self, record) -> str:
        """The line the owner reads where they reported it: taken, and whether it went on to the butler."""
        handed = record.get("handoff") or {}
        if handed.get("state") == "sent":
            return f"📮 已记下反馈 {record['id']}，转给管家安排只读排查；有进展会私聊告诉你。"
        return f"📮 已记下反馈 {record['id']}，但{handed.get('why') or '没能转给管家'}。"

    # -- in: the card, the slash command ------------------------------------------------------------------------------------

    def from_card(self, ctx, chat, job, event_id) -> None:
        """反馈问题 on a stopped turn's card (app/turns/diag_summary.py feedback_action, after the click's ack): a report of
        that turn (one a turn), its receipt in the topic's thread."""
        reason = (job.get("status_message") or "").strip()
        job_id = int(job.get("job_id") or 0)
        text = f"任务 #{job_id} 停住了" + (f"：{reason}" if reason else "")
        try:
            # One report a turn from its card: a second click (or one on a card sent again, or one that came in at the same
            # time on another lane) names the first.
            with self.card_lock:
                same = next((row for row in feedback.records(ctx.state_dir) if row.get("via") == "card"
                             and row.get("topic_id") == ctx.topic_id and row.get("job_id") == job_id), None)
                record = None if same else self.write(ctx.state_dir, "stuck", text, "card", chat=chat, topic_id=ctx.topic_id,
                                                      job=job)
            if same:
                said = f"📮 这一轮已经反馈过了：反馈 {same['id']}，{feedback.STATE_WORDS.get(same['state'], '')}。"
            else:
                said = self.receipt(self.pass_on(ctx.state_dir, record))
        except (feedback.Refused, Unreadable, OSError) as exc:
            self.runtime.log(f"feedback from card not taken job=#{job.get('job_id')}: {type(exc).__name__}")
            said = f"反馈没记下：{exc}" if isinstance(exc, feedback.Refused) else "反馈没记下（写记录时出错），稍后再点一次。"
        self.messenger.reply(ctx, chat, said, self.voice.key("feedback-card", event_id), voice=self.voice)

    def handle_event(self, ctx, event, admitted, personal_group=False) -> bool:
        """``/反馈 <描述>`` at the top of the owner's private chat or their own group: a report written before the message is
        let go (so a stop after cannot lose it), handed on and answered in a thread of its own (``from_slash``), the message
        going no further. Any other message: False."""
        if not getattr(admitted, "owner", False) or (admitted.group and not personal_group):
            return False
        found = COMMAND.fullmatch(slash_text(event).strip())
        chat, source = str(event.get("chat_id") or ""), str(event.get("message_id") or "")
        if found is None or not chat or not source:
            return False
        text, record, said = (found[1] or "").strip(), None, HELP
        if text:
            try:
                record = self.write(ctx.state_dir, "other", text, "slash", chat=chat)
            except (feedback.Refused, Unreadable, OSError) as exc:
                self.runtime.log(f"feedback from slash not taken: {type(exc).__name__}")
                said = f"反馈没记下：{exc}" if isinstance(exc, feedback.Refused) else "反馈没记下（写记录时出错），稍后再发一次。"
        threading.Thread(target=self.from_slash, args=(ctx, chat, record, said, source), name="feedback-slash",
                         daemon=True).start()
        return True

    def from_slash(self, ctx, chat, record, said, source) -> None:
        """The slash command's ``record`` handed on, and the owner answered where they wrote it: ``said`` without a record (the
        usage, or why it was not taken), else its receipt. In the owner's private chat a report handed on needs none: the
        bot's line at the top says it already; in their own group the receipt says where it went."""
        if record is not None:
            record = self.pass_on(ctx.state_dir, record, source)
            if (record.get("handoff") or {}).get("state") == "sent" and chat == self.runtime.access.owner_space():
                return
            said = self.receipt(record)
        self.messenger.send_text(ctx.profile, chat, said, self.voice.safe_key(f"feedback-slash-{source}"))

    # -- follow ----------------------------------------------------------------------------------------------------------

    def collect(self, job, ctx) -> None:
        """After a turn's runner exited (app/turns/detached.py after_job): its checkpoint's ``feedback`` links the topic to that
        report and moves it (core/feedback.py wanted). Never in a task runner; never raises."""
        if getattr(self.runtime, "in_runner", False):
            return
        try:
            record = find_job_record(Path(ctx.state_dir), str(getattr(job, "message_id", "") or ""))
            if not record or record.get("status") not in butler_asks.ENDED_WELL or not record.get("checkpoint_path"):
                return
            ask = feedback.wanted(read_checkpoint(Path(record["checkpoint_path"])))
            if ask is not None:
                self.take(ctx, record, ask)
        except Exception as exc:  # noqa: BLE001 - the turn's ending goes on; its checkpoint keeps the field for the next one
            self.runtime.log(f"feedback collect failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}")

    def refusal(self, state, job) -> str:
        """Why the turn ``job`` (a job record) may not move a report ('' when it may): its reply not one the Bridge checked and
        let go (``verified_reply_authorized``, AGENTS.md rule 5), or its topic not the owner's own: the owner's primary space,
        or one of their private chats or groups on Feishu (never a shared group's, an outside 直答话题's), and a topic that may
        hand on there (app/butler/butler_asks.py topic_ok: never the butler's own, never a 代答 one)."""
        access = self.runtime.access
        topic, chat = str(job.get("topic_id") or ""), str(job.get("chat_id") or "")
        if job.get("verified_reply_authorized") is not True:
            return "not-authorized"
        if chat != access.owner_space() and not (access.agent_chat(chat) and access.feishu_deliverable(chat)):
            return "not-the-owners"
        return "" if butler_asks.topic_ok(state, topic, chat, access) else "topic"

    def take(self, ctx, job, ask) -> None:
        """A topic's checkpoint ``feedback`` (``ask``) on its turn ``job``: the topic linked, the report moved, its reporter told;
        nothing when the turn may not (``refusal``)."""
        state, topic, now = Path(ctx.state_dir), str(job.get("topic_id") or ""), time.time()
        refused = self.refusal(state, job)
        if refused:
            self.runtime.log(f"feedback {ask.id} named by job=#{job.get('job_id')} ignored reason={refused}")
            return
        found = feedback.read(state, ask.id)
        if not found or not topic:
            self.runtime.log(f"feedback {ask.id} named by job=#{job.get('job_id')} is no report here")
            return
        label = topic_label(state, topic)
        _, added = feedback.link(state, ask.id, topic, label, "checkpoint", now)
        moved = False
        if ask.state:
            _, moved = feedback.advance(state, ask.id, ask.state, now, note=label, conclusion=ask.summary)
        elif found["state"] == feedback.RECEIVED:
            _, moved = feedback.advance(state, ask.id, feedback.INVESTIGATING, now, note=label)
        if added or moved or ask.summary:
            self.runtime.log(f"feedback {ask.id} from {label or topic[-8:]}: linked={added} moved={moved}")
            self.changed()
            self.tell(ctx, feedback.read(state, ask.id), now)

    def tick(self, ctx, now=None) -> None:
        """One look at the reports still open: each followed, then told of where it is."""
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        moved = False
        for record in feedback.open_records(state):
            handoff = record.get("handoff") or {}
            if handoff.get("state") == "sending" and float(handoff.get("at") or 0) < now - STALE_SENDING:
                # The Bridge stopped between writing ``sending`` and what came of it: it may have gone, never sent again.
                feedback.handed(state, record["id"], now, state="uncertain", why=HANDED_WORDS["uncertain"])
                self.runtime.log(f"feedback {record['id']} hand-on left sending: taken as uncertain")
                moved = True
            elif not handoff and float(record.get("created_at") or 0) < now - STALE_SENDING:
                # It stopped after the record was written and before the hand-on began: nothing went.
                feedback.handed(state, record["id"], now, state="failed", why=HANDED_WORDS["failed"])
                self.runtime.log(f"feedback {record['id']} never handed on: taken as failed")
                moved = True
            try:
                moved = self.follow(state, record, now) or moved
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.runtime.log(f"feedback {record['id']} not followed: {type(exc).__name__}")
        if moved:
            self.changed()
        for record in feedback.records(state):  # Every one with a notice due, however many there are.
            if feedback.due_notice(record):
                self.tell(ctx, record, now)

    def follow(self, state, record, now) -> bool:
        """``record`` moved as its links say (the module docstring); whether it changed."""
        fid, changed = record["id"], False
        opened = self.opened(state, record)
        for row in opened:
            _, added = feedback.link(state, fid, row["topic_id"], row["label"], "opened", now)
            changed = changed or added
        record = feedback.read(state, fid) or record
        links = record.get("links", [])
        if links and record["state"] == feedback.RECEIVED:
            _, moved = feedback.advance(state, fid, feedback.INVESTIGATING, now,
                                        note="、".join(row.get("label") or "" for row in links))
            changed = changed or moved
        shipped = self.shipped(state, record, now)
        if shipped:
            _, moved = feedback.advance(state, fid, shipped[0], now, note=shipped[1])
            return changed or moved
        concluded = self.answered(state, record, opened)
        if concluded:
            _, moved = feedback.advance(state, fid, feedback.CONCLUDED, now, note=concluded[0], conclusion=concluded[1])
            changed = changed or moved
        return changed

    @staticmethod
    def opened(state, record) -> list[dict]:
        """The topics the butler's turn for ``record`` (and each turn that retried or resumed it in its topic, at most
        HANDOVER_HOPS) opened, forked or handed it to, and the lead topic of each project it handed it to with
        ``project_send``: [{topic_id, label, kind, …}], each topic once."""
        queued = str((record.get("handoff") or {}).get("butler_job") or "")
        job = find_job_record(state, queued) if queued else None
        keys = []
        while job and job.get("key") and job["key"] not in keys and len(keys) < butler_asks.HANDOVER_HOPS:
            keys.append(job["key"])
            after = str(job.get("resumed_by" if job.get("status") == "continued" else "retried_by") or "")
            follow = find_job_record(state, after) if after else None
            job = follow if follow and follow.get("topic_id") == job.get("topic_id") else None
        keys.reverse()  # Newest first, as the chains' readers take them.
        found = butler_asks.opened_topics_for_chain(state, keys)
        found += [{"topic_id": row["lead_topic_id"], "label": f"专项「{row['project_name']}」负责人", "kind": "lead"}
                  for row in butler_asks.forwarded_projects_for_chain(state, keys)]
        unique = {}
        for row in found:
            unique.setdefault(row["topic_id"], row)
        return list(unique.values())

    def shipped(self, state, record, now) -> tuple[str, str] | None:
        """(RELEASED or MERGED, the note: the link's label, HELD_NOTE when its release stopped) when the newest delivery a linked
        topic wrote since ``record`` came in is live or landed, read as the page's 结果 layers read it (core/delivery_state.py
        topic_state, as last measured; a measure is started when one is due): commits no longer followed are not guessed at,
        ones nothing here can follow count by what their ``deployed`` says; None while none is."""
        links = record.get("links", [])
        if not links:
            return None
        if self.looker is None:
            self.looker = delivery_state.looker(state)
        best = None
        for row in links:
            topic, label = row["topic_id"], row.get("label") or ""
            since = [job for job in topic_job_records(state, topic, readonly=True) if (started(job) or 0) >= record["created_at"]]
            job, delivery = delivery_state.newest(sorted(since, key=lambda job: int(job.get("job_id") or 0)))
            if not job:
                continue
            key = delivery_state.topic_key(job, delivery, topic_number(state, topic), topic)
            if key:
                stage = self.looker.stage(key)
            elif delivery_state.commits_of(delivery) and not job.get("device"):
                continue  # Past FOLLOW_DAYS: no stage, rather than one guessed.
            else:
                stage = {"stage": delivery_state.UNKNOWN}
            if stage is None:
                continue  # Not measured yet: the look below takes it.
            fields = delivery_state.code_fields(delivery, stage)
            if fields["stage"] in LIVE_STAGES:
                return feedback.RELEASED, label
            if fields["stage"] in LANDED_STAGES and best is None:
                best = (feedback.MERGED, label + (HELD_NOTE if fields.get("held") or fields["stage"] == delivery_pipeline.HELD
                                                  else ""))
        self.looker.look(now, log=self.runtime.log)
        return best

    @staticmethod
    def answered(state, record, opened) -> tuple[str, str] | None:
        """(label, the start of its answer) of a topic the butler's turn opened for ``record`` whose newest turn, begun after
        the report came in, ended done, while the report is 排查中 and no topic wrote a conclusion; None otherwise. A
        project's lead topic is not one: its turns hand work on, they do not answer it."""
        if record["state"] != feedback.INVESTIGATING or record.get("conclusion"):
            return None
        for row in opened:
            # A lead topic sits in the owner's primary space whatever chat the report came from: its own record says which.
            if row.get("kind") == "lead" or butler_asks.is_lead_topic(state, row["topic_id"], ""):
                continue
            job = newest_job(state, row["topic_id"]) or {}
            began = started(job)
            if job.get("status") == DONE and began is not None and began >= record["created_at"] \
                    and str(job.get("final_text") or "").strip():
                return row["label"], feedback.masked(job["final_text"], CONCLUSION_CHARS)
        return None

    # -- tell ------------------------------------------------------------------------------------------------------------

    def tell(self, ctx, record, now) -> None:
        """The reporter told of ``record``'s state once (core/feedback.py claim_notice), out of the quiet hours; one that may
        have gone is never sent again, one that surely did not goes at a later look."""
        state = record.get("state") if record else ""
        if not state or not feedback.due_notice(record) or self.messenger is None or now < self.quiet_until:
            return
        if quiet_hours.quiet(now, Path(ctx.state_dir)):
            return
        if not feedback.claim_notice(ctx.state_dir, record["id"], state):
            return
        text = notice_text(record)
        try:
            how = self.send(ctx, text, record["id"], state)
        except Exception as exc:  # noqa: BLE001 - it may have gone out: kept as told (AGENTS.md rule 1)
            self.runtime.log(f"feedback {record['id']} notice uncertain state={state}: {type(exc).__name__}")
            return
        if how in (SEND_NOT_SENT, ""):  # Surely not gone (or nowhere to go): told at a later look.
            feedback.change(ctx.state_dir, record["id"], lambda current: {
                **current, "notified": [name for name in current.get("notified", []) if name != state]})
        if not how:
            self.quiet_until = now + NO_CHANNEL_WAIT
        self.runtime.log(f"feedback {record['id']} notice state={state} outcome={how or 'no channel'}")

    def send(self, ctx, text, fid, state) -> str:
        """``text`` to the notify channel (app/panels/wait_remind.py send): SEND_SENT, SEND_NOT_SENT, SEND_UNCERTAIN, or ''
        with no channel."""
        key = self.voice.safe_key(f"feedback-{fid}-{state}")
        channel_used, how = route_system_notice(self.runtime, f"feedback:{fid}:{state}", text, key)
        if channel_used != "feishu":
            return how
        chat = self.runtime.access.notify_chat()
        if not chat:
            return ""
        return feishu_outcome(self.messenger, self.messenger.send_message(ctx.profile, chat, text, key, voice=self.voice))
