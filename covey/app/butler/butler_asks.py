"""话题转交管家 (docs/architecture.md 话题转交管家, docs/projects.md 在话题里说开专项, COVEY_PROJECTS=1 with the butler on):
what the owner asks of a topic that only the butler can do (open a project, put this topic into one, open another topic,
hand something to another topic, set, change or stop a 周期任务) goes from the topic to the butler, so he does not say it
again at the top level. The butler sees every project and topic (its snapshot, projects_list), so it, not the topic, judges
whether a project for it is there already; 周期任务 are the butler's tools alone (core/butler_tool_specs.py SCHEDULE_TOOLS: a
schedule starts a butler turn, which routes it), so a topic asks for one this way instead of trying cron or a loop of its own.

- The rule (``rule``: ``RULE``, or ``SCHEDULE_RULE`` with 周期任务 on (core/schedules.py enabled); ``offered``; app/turns/runs.py
  puts it after the checkpoint file): in the owner's own turn (``direct``: his
  Feishu message, his words from the web page or his answer to the topic's question (``owner_answer``), his by rule 11's
  ``owner_turn``; not a hand-on of the butler's or a lead's, an answer the butler or a lead gave for him, a wake-up he did
  not write into himself (``steered_in``), a revisit, an automatic retry, a 协作 turn) of an ordinary topic or a project's
  topic in a chat with a butler; not the butler's family (its leads too), not a 代答 topic. The topic writes
  ``ask_butler`` ({ask, why, background}, ``wanted``) into its checkpoint and says in its reply that it is handed on;
  ``background`` (what the butler needs that the owner's words do not say: what a 周期任务's turn is to look at, where its
  result goes) is for the butler's model only (``butler_prompt``), not the message shown.
- Handed on (``collect``, the Bridge once the turn's runner is gone: app/turns/detached.py after_job, never in a task runner,
  which queues no job): a turn that ended well (done or waiting_user, its reply authorized: rule 5) with ``ask_butler``
  is handed on once (its record <state>/butler-asks/<key>.json is written before anything is sent, rule 1; the same
  words of the same topic within SAME_DAYS days are not handed again, a later turn copying its checkpoint): a text
  message of the bot's at the top level of the chat (``message_text``: "↪ T12 转给管家", the owner's words in the topic,
  the topic's reading of them; the butler's model also reads his words whole, ``butler_prompt``: a forward's messages, the
  message he quoted, W0-3), then a turn of the butler's on that message, queued (never a 补充 of a running one) with
  the turn source ``handover`` (core/turn_source.py: the owner asserted it, the Bridge recorded it, its origin the topic
  and the owner's message). The butler answers it as any of his turns (its rule: app/prompts.py ASKED_RULE), its answer
  under that message, and one line of it in the topic's thread (``answered``: seen where it was asked, T1142).
- 交回 (T1142, with 协作 on): an ask with ``"back": true`` (``BACK_RULE``) wants the result of what the butler opens or hands
  on: its record keeps ``back``, the butler's model is told it goes back by itself (``BACK_NOTE``), and the topics the
  butler's turn opens or hands it to are linked to the asking topic (``back_of``; app/butler/butler_topics.py link_back,
  app/collab/collab_flow.py hand_back), whose next turn goes on with their result.
- Not handed on: no butler can take it (the butler off, its Harness not available), the message did not go out (a send
  that may have gone is never sent again, rule 1) or the butler's turn could not be queued: a line in the topic's thread
  says so (``NOT_HANDED``) and the owner says it to the butler himself. A step that raises counts as what it left (the
  message not sent, perhaps sent, or the turn not queued): never ``sending`` or ``sent`` with nothing said. An automatic
  retry's ask is not handed on either, and its thread says so (the rule is not in such a turn; a copied checkpoint would
  else be taken as handed on).
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.parse
from pathlib import Path

from covey.app import answers
from covey.app.artifacts import write_result_file
from covey.app.questions import provenance
from covey.app.butler.butler_handoff import (EXCERPT_CHARS, Asked, asked, build_handoff, carry, make_handoff_ref, model_words,
                                             summary)
from covey.app.memory import memory_proof
from covey.core import butler, butler_opened, deliveries, handoff_gate, limits, projects, schedules, state_router, triage, turn_source
from covey.core.channel_ids import is_owner_direct_message_id
from covey.core.attachments import attachment_block, dedup_attachments, listed_attachments, message_words, quoted_or_kept
from covey.core.checkpoint import read_checkpoint
from covey.core.history_storage import append_history, history_lines, maybe_save_full_text
from covey.core.jobs import context_for_job, find_job_record, job_field, job_key, records_dir
from covey.core.locks import resource_lock
from covey.core.state import Unreadable, epoch_seconds, read_for_write, read_object, write_json
from covey.core.statuses import OPEN_QUESTIONS, retry_pending, retry_queued
from covey.core.store import directory_store
from covey.core.text import cut, cut_middle, kept_lines
from covey.core.topics import load_topic, remember_topic_message, route_message, topic_file, topic_label

FIELD = "ask_butler"
_log = logging.getLogger(__name__)
LEAD_FIELD = "ask_lead"
FOLDER = "butler-asks"
ASK_CHARS, WHY_CHARS, WORDS_CHARS = 400, 120, 200
HANDOVER_HOPS = 12  # Cycle/depth bound when walking back answer- and retry_of chains.
HANDOVER_RECENT_SECONDS = 24 * 3600  # Completed/failed handovers shown in a project lead's state pack.
STATUS_RECEIPTS_KEPT = 6
BACKGROUND_CHARS = 1500  # A 周期任务's prompt is at most 2000 (core/schedules.py PROMPT_CHARS): the butler writes it from this.
ENDED_WELL = ("done", "waiting_user")
FAILED_STATUSES = ("failed", "cancelled", "interrupted")
ANSWER = "answer-"  # An answer's continuation: "answer-<question token>" (app/questions/questions.py).
NOT_HIS = ("main-", "lead-")  # The answer events of the butler's question_answer and a lead's project_answer.
SAME_DAYS = 7
TARGET_BUTLER, TARGET_LEAD, TARGET_PEER = "butler", "lead", "peer"
# Asks that reach another project's lead, through the butler's project_send or straight from a lead (负责人直连,
# app/project/project_peers.py): one state machine follows the target lead's turn for both (``target_projects``).
CROSS_TARGETS = (TARGET_BUTLER, TARGET_PEER)
LEAD_KEY_SUFFIX = ":lead"
MEMBER_ASK_KIND = "member_ask"
CROSS_PROJECT_REPLY_KIND = "cross_project_reply"
TARGET_SUMMARY_CHARS = 240
TARGET_PREVIEW_CHARS = 160
TARGET_STATE_WORDS = {
    "queued": "排队中",
    "running": "处理中",
    "waiting_user": "等你确认",
    "done": "已回复",
    "failed": "未完成",
}
BUTLER_ONLY_HINT = (
    "新专项", "开专项", "开一个专项", "开个专项", "另开专项", "别的专项", "其他专项", "迁入", "移出专项",
    "专项外", "跨专项", "独立话题", "不属于本专项", "不属于这个专项", "专项以外",
    "周期任务", "定期", "定时提醒", "每天", "每周", "工作日", "每隔",
)
# Put after the checkpoint file in the owner's own turns of a topic (app/turns/runs.py ``_ask_note``), only where ``offered``.
RULE = ("要管家办的事：用户这一轮要的事只有管家能办（开专项、把这个话题收进某个专项、另开一个话题、交给别的话题）时，"
        "不要请他再去对管家说一遍：在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚：专项名、目标、"
        "要收进的话题（这个话题算一个）\",\"why\":\"一句：为什么要管家办\"}。"
        "只有成功写入本轮检查点后，才在回复里说明已登记转交管家、本轮结束后由 Bridge 发出；未写入或写入被拒时不要说已转交。"
        "本轮结束后 Bridge 把它连同用户这一轮的原话交给管家；管家看得到全部专项和话题，"
        "开新专项还是归进已有的由它判断，你不用猜有哪些专项。用户只是问要不要开、或这件事你自己能做，就不写。")
# RULE with 周期任务 on (core/schedules.py enabled): a schedule is the butler's alone (a topic spent half an hour finding a way
# to set one itself), so the topic hands it on with what the schedule's turn will need, which it alone knows.
SCHEDULE_RULE = (
    "要管家办的事：用户这一轮要的事只有管家能办（开专项、把这个话题收进某个专项、另开一个话题、交给别的话题、建或改、停周期任务）时，"
    "不要请他再去对管家说一遍：在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚：专项名、目标、"
    "要收进的话题（这个话题算一个）；周期任务写规则（每天、工作日、每周几或每隔几小时，几点）和每次要做的事\","
    "\"why\":\"一句：为什么要管家办\",\"background\":\"管家办这件事要知道、用户原话里没有的背景：周期任务到点那一轮看不到这里的对话，"
    "写清看哪里、怎么算正常、异常怎么办，结果交回这个话题还是由管家判断\"}。"
    "只有成功写入本轮检查点后，才在回复里说明已登记转交管家、本轮结束后由 Bridge 发出；未写入或写入被拒时不要说已转交。"
    "本轮结束后 Bridge 把它连同用户这一轮的原话交给管家；管家看得到全部专项和话题，"
    "开新专项还是归进已有的由它判断，你不用猜有哪些专项。用户只是问要不要开、或这件事你自己能做，就不写。"
    "周期任务只有管家能建，不要用 crontab、Harness 自带的定时工具或后台循环自己搭；只等一次外部结果的用到点回来看。")
# Added to RULE / SCHEDULE_RULE with 协作 on (core/turn_source.py enabled): ``back`` asks that the topics the butler opens or
# hands it to give their result back here (交回, app/collab/collab_flow.py hand_back), so the topic goes on with it itself.
BACK_RULE = ("要别的话题做完把结论交回这里时（换一家模型另开一个话题来做或审、请别的话题查清楚），ask_butler 里再加 "
             "\"back\":true：管家开话题或交给它之后，Bridge 等它做完把结论交回这个话题，你接着做、合起来交给用户；"
             "写入检查点后在回复里说明做完会交回这里，不用让用户去别处找。")
# Rules for a member topic of an active project: in-project collaboration goes directly to the project's lead via
# ``ask_lead``, while ``ask_butler`` stays strictly for out-of-project butler-only actions.
MEMBER_LEAD_RULE = (
    "要本专项负责人办的事：你是专项里的子话题，用户这一轮要在本专项内协作（换一家模型另开只读话题审视、开同专项并行子话题、"
    "请同专项别的话题配合），或要别的专项负责人给意见、配合时（负责人会直接找对方），不要绕开负责人去写 ask_butler，"
    "也不要让用户去别处重说：在检查点写 ask_lead："
    "{\"ask\":\"要负责人办什么，用用户的说法写清楚\",\"why\":\"一句：为什么要负责人办\","
    "\"background\":\"负责人派活要知道、用户原话里没有的背景\"}。"
    "只有成功写入本轮检查点后，才在回复里说明已登记交给本专项负责人、本轮结束后由 Bridge 发出；未写入或写入被拒时不要说已转交。"
    "本轮结束后 Bridge 会把请求连同用户这一轮的原话全文和附件直接写入负责人收件箱并叫醒负责人。"
)
MEMBER_BACK_RULE = (
    "要负责人派出的话题或找的别的专项负责人做完把结论交回这里时（如换一家模型审完交回本话题），ask_lead 里再加 \"back\":true："
    "负责人开话题、交给它或找对方负责人之后，Bridge 等它做完把结论交回这个话题，你接着合起来交给用户；"
    "写入检查点后在回复里说明做完会交回这里，不用让用户去别处找。"
)
MEMBER_BUTLER_RULE = (
    "要管家办的事（只限跨出本专项）：只有用户这一轮明确提出本专项外的事（另开新专项、迁入别的专项、开本专项外的独立话题）时，"
    "才在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚\",\"why\":\"一句：为什么本专项办不了、要管家办\"}。"
    "只有成功写入本轮检查点后，才在回复里说明已登记转交管家、本轮结束后由 Bridge 发出；未写入或写入被拒时不要说已转交；"
    "本专项内的换模型审视、并行子话题和话题配合一律写 ask_lead，不要写 ask_butler。"
)
MEMBER_BUTLER_SCHEDULE_RULE = (
    "要管家办的事（只限跨出本专项）：只有用户这一轮明确提出本专项外的事（另开新专项、迁入别的专项、开本专项外的独立话题、"
    "建或改、停周期任务）时，才在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚；周期任务写规则和每次要做的事\","
    "\"why\":\"一句：为什么本专项办不了、要管家办\",\"background\":\"周期任务到点那一轮要知道的背景\"}。"
    "只有成功写入本轮检查点后，才在回复里说明已登记转交管家、本轮结束后由 Bridge 发出；未写入或写入被拒时不要说已转交；"
    "本专项内的换模型审视、并行子话题和话题配合一律写 ask_lead，不要写 ask_butler。"
    "周期任务只有管家能建，不要用 crontab 或后台循环自己搭；只等一次外部结果的用到点回来看。"
)
# What the butler's model reads of an ask with ``back`` (``butler_prompt``), with 协作 on.
BACK_NOTE = ("{label} 要这件事做完把结论交回它：你照常开话题、交给已有话题或用 project_send 转给专项负责人，"
             "做完 Bridge 会把结论交回 {label}，它接着合起来交给用户；你不用转述，也不用等。")
# What the butler's model reads of an ask from a project's lead (``butler_prompt``): identify the source project and
# prevent bouncing derived out-of-project requests back via project_send.
LEAD_NOTE = ("来源专项：「{project_name}」（id={project_id}）。这是该专项负责人转出的本专项外衍生需求，"
             "不要用 project_send 弹回「{project_name}」，也不要把负责人话题塞进 topics；"
             "请按用户原话决定另开新专项、转给别的专项、开独立话题或建、改、停周期任务。")
LEAD_BACK_NOTE = ("这是跨专项征询（back=true）：请用 project_send 转给目标专项负责人处理；目标负责人答完那一轮后，"
                  "Bridge 会自动把它的结论摘要与全文路径写回「{project_name}」收件箱并唤醒对方负责人"
                  "（不要让目标负责人反调 project_ask_butler 踢回，也不要用 project_send 弹回「{project_name}」）；"
                  "你不用转述，也不用等。")
# The butler's answer and lifecycle status receipts in the asking topic's thread (``answered``).
ANSWERED_LINE = "↩ 管家回复（{label} 转的事）：{text}"
WAITING_LINE = "⏳ 管家正在等你确认（{label} 转的事）：{text}（请在私聊问题卡确认）"
WAITING_PLAIN = "⏳ 管家正在等你确认（{label} 转的事），请在私聊问题卡确认。"
FAILED_LINE = "⚠️ 管家处理未完成（{label} 转的事）：{text}"
BUTLER_QUEUED_LINE = "⏳ 已转交管家，排队处理中：{ask}"
BUTLER_RUNNING_LINE = "⏳ 管家正在处理（{label} 转的事）：{ask}"
FORWARDED_LINE = "⏳ 管家已转给专项「{targets}」负责人处理（{label} 转的事），等待对方回复：{text}"
FORWARDED_PLAIN = "⏳ 管家已转给专项「{targets}」负责人处理（{label} 转的事），等待对方回复。"
FORWARDED_BACK_LINE = "⏳ 管家已转给专项「{targets}」负责人处理（{label} 转的事），对方答完将自动交回：{text}"
FORWARDED_BACK_PLAIN = "⏳ 管家已转给专项「{targets}」负责人处理（{label} 转的事），对方答完将自动交回。"
TARGET_WAITING_LINE = "⏳ 专项「{target_name}」负责人正在等你确认（{label} 转的事）：{text}（请在问题卡确认）"
TARGET_WAITING_PLAIN = "⏳ 专项「{target_name}」负责人正在等你确认（{label} 转的事），请在问题卡确认。"
TARGET_ANSWERED_LINE = "↩ 专项「{target_name}」负责人已回复（{label} 转的事{job_tag}）：{text}"
TARGET_FAILED_LINE = "⚠️ 专项「{target_name}」负责人处理未完成（{label} 转的事）：{text}"
# A lead's ask sent straight to another project's lead (``TARGET_PEER``): the butler took no part in it. The first line is
# written as the other lead's turn is queued; the running one is live_receipt's while that turn runs.
PEER_BACK_PLAIN = "⏳ 已直接转给专项「{targets}」负责人（{label} 转的事），对方答完将自动交回。"
PEER_PLAIN = "↪ 已直接转给专项「{targets}」负责人（{label} 转的事），对方的回复直接发给用户。"
PEER_RUNNING_LINE = "⏳ 专项「{targets}」负责人正在处理（{label} 直接转的事）。"
# A member topic's ask_lead its lead took on to another project's lead (负责人直连): the member's receipt names that lead,
# and the ask stays open until that lead's turn ends (reconcile_waiting settles it then).
LEAD_PEER_LINE = "↪ 专项「{project_name}」负责人已直接转给专项「{targets}」负责人（{label} 转的事）{tail}"
LEAD_PEER_BACK = "，对方答完会交回这里。"
LEAD_PEER_INBOX = "，对方的结论交回专项负责人。"
# A 负责人直连 record left ``sending`` (the Bridge stopped between writing it and queuing the other lead's turn) and no turn
# queued after this long: nothing reached the other lead (reconcile_waiting, peer_sent).
SENDING_SECONDS = 300
LEAD_HANDED_LINE = "↪ 已交给本专项「{project_name}」负责人处理：{ask}"
LEAD_QUEUED_LINE = "⏳ 已交给本专项「{project_name}」负责人，排队处理中：{ask}"
LEAD_RUNNING_LINE = "⏳ 专项「{project_name}」负责人正在处理（{label} 转的事）：{ask}"
LEAD_ANSWERED_LINE = "↩ 专项「{project_name}」负责人已处理（{label} 转的事）：{text}"
LEAD_WAITING_LINE = "⏳ 专项「{project_name}」负责人正在等你确认（{label} 转的事）：{text}（请在问题卡确认）"
LEAD_WAITING_PLAIN = "⏳ 专项「{project_name}」负责人正在等你确认（{label} 转的事），请在问题卡确认。"
LEAD_FAILED_LINE = "⚠️ 专项「{project_name}」负责人处理未完成（{label} 转的事）：{text}"
LEAD_RETRY_LINE = "⚠️ 这一轮是自动重试，要本专项负责人办的事没有转过去（只有你亲自发的那一轮才转）。请直接在话题里再说一句。"
LEAD_NOT_OWNER_LINE = "⚠️ 本轮不是你亲自发来或作答的轮次（{source}），检查点里要交给本专项负责人的请求没有自动发出；如需转交，请在这个话题里直接说一句。"
LEAD_INACTIVE_LINE = "⚠️ 当前话题不在活跃专项里（{state}），检查点里要交给本专项负责人的请求没有发出；如需继续，请在话题里说明或直接找管家。"
LEAD_TOPIC_LINE = "⚠️ 当前话题不支持自动转发要本专项负责人办的请求，检查点里的转交没有发出。"
ANSWERED_CHARS = 300
HEAD = butler.HANDOVER_HEAD  # The message's first line, as the butler's rule names it.
NOT_HANDED = {
    "no_butler": "⚠️ 这件事没能交给管家：管家现在没有开（或它的 Harness 不可用）。请直接在私聊里对管家说。",
    "failed": "⚠️ 这件事没能交给管家：消息没发出去。请直接在私聊里对管家说。",
    "uncertain": "⚠️ 交给管家的消息可能没发出去：私聊里没看到“↪ {label} 转给管家”的话，请直接对管家说。",
    "not_queued": "⚠️ “↪ {label} 转给管家”那条消息发出去了，但管家的这一轮没排上。请引用那条消息对管家再说一遍。",
    "retry": "⚠️ 这一轮是自动重试，要管家办的事没有转过去（只有你亲自发的那一轮才转）。请直接在私聊里对管家说。",
    "not_owner": "⚠️ 本轮不是你亲自发来或作答的轮次（{source}），检查点里转交管家的请求没有自动发出；如需转交，请在这个话题里直接说一句或直接对管家说。",
    "cross_project_loop": "⚠️ 这一轮是跨专项转来的，为防循环互踢，检查点里转交管家的请求没有自动发出；如需继续，请直接在私聊里对管家说。",
    "topic": "⚠️ 当前话题不支持自动转交管家，检查点里转交管家的请求没有发出；如需办理，请直接在私聊里对管家说。",
}


def enabled() -> bool:
    """Whether a topic may hand work to the butler: COVEY_PROJECTS=1 and the butler on (core/butler.py enabled)."""
    return projects.enabled() and butler.enabled()


def rule(member: bool = False) -> str:
    """The rule a turn ``offered`` it carries: for ordinary topics ``SCHEDULE_RULE``/``RULE`` + ``BACK_RULE``; for
    member topics of an active project, ``MEMBER_LEAD_RULE`` (+ ``MEMBER_BACK_RULE``) for in-project collaboration plus
    narrowed ``MEMBER_BUTLER_RULE``/``MEMBER_BUTLER_SCHEDULE_RULE`` for out-of-project butler-only actions."""
    if member:
        lead_part = MEMBER_LEAD_RULE + (MEMBER_BACK_RULE if turn_source.enabled() else "")
        butler_part = MEMBER_BUTLER_SCHEDULE_RULE if schedules.enabled() else MEMBER_BUTLER_RULE
        return lead_part + "\n" + butler_part
    return (SCHEDULE_RULE if schedules.enabled() else RULE) + (BACK_RULE if turn_source.enabled() else "")


retried = provenance.retried  # The one test of an automatic retry (app/questions/provenance.py).
TALK = "talk-"  # The project card's 发消息 form (app/project/project_talk.py): the owner's words, a form only he may send.


def owner_steer(part, chat_id, access) -> bool:
    """Whether ``part`` (a ``Said`` of a turn's supplements) is a message the owner sent into it himself: his message in the
    topic (Feishu's, as it arrived ``QUEUED_STEER``, the web page's, an external channel's) sent by him (``owner_turn`` of
    its sender), or his words from the project card's 发消息 form (``TALK``). Never the butler's project_send (main-…), a
    daily briefing's hand-on or the Bridge's own words (``internal``: never among ``asked``'s parts)."""
    mid = part.id.removeprefix(deliveries.QUEUED_STEER)
    if mid.startswith(TALK):
        return True
    return is_owner_direct_message_id(mid) and bool(access.owner_turn(str(chat_id or ""), part.sender))


def steered_in(state_dir, job, access) -> Asked:
    """The messages the owner sent himself (``owner_steer``) into the lead's wake-up turn ``job`` (a job or its record)
    and its model took in (``Said.taken``: merged into its request before it started, or read as it ran; never one held,
    unread or its task ended without), as one ``Asked``: their words, their whole text, their attachments. The wake-up's
    own first message (``asked``'s first part) is the Bridge's, never his. Asked() for any other turn: not a wake-up, none
    of his words in it (``projects.OWNER_PRESENT``, which the butler's project_send into it also writes, and which is
    written before a supplement goes), an automatic retry, only the butler's or the Bridge's supplements in it, or no
    ``access`` to tell who sent them."""
    if (not state_dir or access is None or not projects.wake_turn(job)
            or job_field(job, projects.OWNER_PRESENT) is not True or retried(job)):
        return Asked()
    whole = asked(state_dir, job_key(str(job_field(job, "message_id") or ""), job_field(job, "job_id")))
    chat = str(job_field(job, "chat_id") or "")
    parts = tuple(part for part in whole.parts[1:] if part.taken and owner_steer(part, chat, access))
    if not parts:
        return Asked()
    return Asked(said=tuple((part.words, part.at) for part in parts), full=tuple(part.full for part in parts),
                 attachments=dedup_attachments(item for part in parts for item in part.attachments), roots=whole.roots,
                 ids=tuple(part.id for part in parts), parts=parts)


def owner_answer(state_dir, message_id) -> bool:
    """Whether ``message_id`` is the continuation of an answer the owner gave himself (single check in core/handoff_gate.py)."""
    return handoff_gate.owner_answer(state_dir, message_id)


def direct(job, access, state_dir="") -> bool:
    """Whether ``job`` (a job or its record) is the owner's own words to the topic: started by his Feishu message, his
    words from the web page or his answer to the topic's question (``owner_answer``, read under ``state_dir``; not the
    butler's or a lead's hand-on or answer, a wake-up, a revisit), of a source whose words are his as before (no 协作
    turn), not an automatic retry, and his (app/access.py owner_turn); or a lead's wake-up he wrote into himself as it ran
    (``steered_in``: never one only the butler's project_send went into)."""
    if provenance.owner_said(job, access):
        return True
    if steered_in(state_dir, job, access).said:
        return True
    if turn_source.of(job) is not None:
        return False  # A stamped job says whose words it carries (a stamped answer is the owner's by its origin.question).
    message = str(job_field(job, "message_id") or "")  # Without the field: the answer's question record says who answered.
    return (owner_answer(state_dir, message) and not retried(job)
            and bool(access.owner_turn(str(job_field(job, "chat_id") or ""), str(job_field(job, "sender_id") or ""))))


def is_lead_topic(state_dir, topic_id, chat_id="") -> bool:
    """Whether ``topic_id`` is a project's lead topic in ``state_dir`` (works whether or not butler.configure_state ran)."""
    if not topic_id:
        return False
    return (butler.is_lead(topic_id, chat_id)
            or (bool(state_dir) and projects.is_lead_topic(Path(state_dir), topic_id, str(chat_id or "") or None)))


def lead_project(state_dir, topic_id, chat_id="") -> dict:
    """The project record when ``topic_id`` is a project's lead topic; {} otherwise."""
    if not topic_id or not state_dir or not is_lead_topic(state_dir, topic_id, chat_id):
        return {}
    state = Path(state_dir)
    record = projects.lead_record(state, topic_id, str(chat_id or "") or None)
    if record:
        return record
    found = projects.topic_project(state, topic_id)
    if found is not None and found.role == projects.LEAD:
        return projects.read_record(state, found.id)
    return {}


def asker_label(state_dir, topic_id, chat_id="") -> str:
    """How ``topic_id`` is named in HEAD, message_text, NOT_HANDED and ANSWERED_LINE:
    '专项「名称」负责人' for a project's lead, else its topic label (T12) or short id."""
    if topic_id and is_lead_topic(state_dir, topic_id, chat_id):
        record = lead_project(state_dir, topic_id, chat_id)
        name = cut(" ".join(str(record.get("name") or "").split()), projects.NAME_CHARS) or "专项"
        return f"专项「{name}」负责人"
    return topic_label(state_dir, topic_id) or str(topic_id or "")[:8]


def reply_root(state_dir, topic_id, chat_id) -> tuple[str, bool]:
    """``(feishu_root_message_id, same_chat)`` for ``topic_id`` in ``chat_id``: a project lead's thread root is its
    专项卡 message id (its topic.json keeps root_id empty); an ordinary topic uses root_id."""
    state = Path(state_dir)
    if not topic_id or not chat_id:
        return "", False
    if is_lead_topic(state, topic_id, chat_id):
        proj = lead_project(state, topic_id, chat_id)
        if proj:
            if str(proj.get("chat_id") or "") != chat_id:
                return "", False
            return projects.card_message(proj), True
    try:
        data = load_topic(state, topic_id)
    except (OSError, ValueError):
        return "", False
    if not data or str(data.get("chat_id") or "") != chat_id:
        return "", False
    return str(data.get("root_id") or ""), True


def topic_ok(state_dir, topic_id, chat_id, access) -> bool:
    """Whether ``topic_id`` may hand on: an ordinary topic, a project's topic, or a project's lead of a chat with a
    butler; never the butler's own root or tracks, never a 代答 topic."""
    if not topic_id or not access.agent_chat(chat_id):
        return False
    if butler.is_butler_topic(topic_id, chat_id) and not is_lead_topic(state_dir, topic_id, chat_id):
        return False
    try:
        return not load_topic(Path(state_dir), topic_id).get("proxy")
    except (OSError, ValueError):
        return False


def offered(access, state_dir, job, topic_id="") -> bool:
    """Whether ``job``'s turn message carries the checkpoint rule (``rule``): on (``enabled``), the owner's own turn,
    a non-lead topic that may hand on (``topic_id``, else the job's; a lead uses project_ask_butler)."""
    topic_id = str(topic_id or job_field(job, "topic_id") or "")
    chat_id = str(job_field(job, "chat_id") or "")
    return (enabled() and not is_lead_topic(state_dir, topic_id, chat_id) and direct(job, access, state_dir)
            and topic_ok(state_dir, topic_id, chat_id, access))


def _parse_ask(raw) -> dict | None:
    if isinstance(raw, str):
        raw = {"ask": raw}
    if not isinstance(raw, dict):
        return None
    ask = " ".join(str(raw.get("ask") or "").split())
    if not ask:
        return None
    background = "\n".join(" ".join(line.split()) for line in str(raw.get("background") or "").strip().splitlines()).strip()
    return {"ask": cut(ask, ASK_CHARS), "why": cut(" ".join(str(raw.get("why") or "").split()), WHY_CHARS),
            **({"background": background[:BACKGROUND_CHARS - 1] + "…" if len(background) > BACKGROUND_CHARS else background}
               if background else {}), **({"back": True} if raw.get("back") is True else {})}


def wanted(cp) -> dict | None:
    """The checkpoint's ``ask_butler`` as {ask, why} (a text alone is the ask), cut to what is shown, with ``background``
    (its lines kept, at most BACKGROUND_CHARS) when it has one and ``back`` (交回: BACK_RULE) when it says true; None without
    an ask."""
    return _parse_ask(cp.get(FIELD)) if isinstance(cp, dict) else None


def wanted_lead(cp) -> dict | None:
    """The checkpoint's ``ask_lead`` (in-project collaboration routed to the project's lead) parsed like ``wanted``."""
    return _parse_ask(cp.get(LEAD_FIELD)) if isinstance(cp, dict) else None


def should_redirect_to_lead(ask: dict) -> bool:
    """Whether an ``ask_butler`` written by an active project member topic should route to its project lead instead:
    an ask requesting ``back: true`` hand-back that does not explicitly ask for a butler-only action (new/other project
    or schedule)."""
    if not isinstance(ask, dict) or not ask.get("back"):
        return False
    combined = f"{ask.get('ask') or ''} {ask.get('why') or ''}"
    return not any(token in combined for token in BUTLER_ONLY_HINT)


def record_path(state_dir, key) -> Path:
    return Path(state_dir) / FOLDER / (hashlib.sha256(str(key).encode()).hexdigest()[:32] + ".json")


def lead_record_path(state_dir, key) -> Path:
    """Dedicated record file for a member-to-lead handover so same-turn ask_lead and ask_butler never collide."""
    raw = str(key or "")
    lead_key = raw if raw.endswith(LEAD_KEY_SUFFIX) else raw + LEAD_KEY_SUFFIX
    return record_path(state_dir, lead_key)


def ask_record_path(state_dir, key, target: str = TARGET_BUTLER) -> Path:
    """Resolve the record file for ``(key, target)``, falling back to legacy unsuffixed files for old lead records."""
    if target == TARGET_LEAD:
        dedicated = lead_record_path(state_dir, key)
        if state_router.exists(dedicated):
            return dedicated
        legacy = record_path(state_dir, key)
        if state_router.exists(legacy):
            try:
                if read_for_write(legacy).get("target") == TARGET_LEAD:
                    return legacy
            except (OSError, ValueError) as exc:
                _log.warning("ask_record_path legacy unreadable key=%s: %s", str(key)[:16], type(exc).__name__)
        return dedicated
    return record_path(state_dir, key)


def same_words(text) -> str:
    return "".join(str(text or "").split())


HANDED = ("sending", "sent", "uncertain", "not_queued")  # Words that reached the butler, or may have: not handed again.


def handed_before(state_dir, topic_id, ask, now, *, target: str = TARGET_BUTLER) -> bool:
    """Whether ``topic_id`` handed the same words on to ``target`` in the last SAME_DAYS days (a later turn that copied
    its checkpoint); words that certainly did not reach the target (no butler, a send that failed) may go with a later turn."""
    try:
        paths = state_router.json_paths(Path(state_dir) / FOLDER)
    except OSError:
        return False
    words = same_words(ask)
    for path in paths:
        record = read_object(path)
        rec_target = str(record.get("target") or TARGET_BUTLER)
        if (record.get("topic_id") == topic_id and rec_target == target and same_words(record.get("ask")) == words
                and record.get("state") in HANDED and now - float(record.get("at") or 0) < SAME_DAYS * 86400):
            return True
    return False


HISTORY_LOOK = 400  # Lines of the topic's history read back, newest first, for the owner's message.


def owner_words(state_dir, topic_id, message_id, key, *, steered: Asked = Asked()) -> str:
    """The owner's words the turn began with, as the Bridge took them in: the user line of ``message_id`` in the topic's
    history (core/attachments.py message_words: without the blocks the Bridge added), else the turn's record
    (app/butler/butler_handoff.py asked). A lead's wake-up began with the Bridge's words: his are only those he wrote
    into it (``steered``, ``steered_in``), '' without them (app/butler/config_basis.py reads none of the Bridge's or the
    butler's words there as his)."""
    if steered.said:
        return steered.words
    if projects.is_wake(message_id):
        return ""  # A wake-up's own words are the Bridge's; its history line and its record hold no others of his alone.
    path = topic_file(Path(state_dir), topic_id).parent / "history.jsonl"
    try:
        for number, line in enumerate(history_lines(path, newest_first=True)):
            if number >= HISTORY_LOOK:
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") == "user" and row.get("message_id") == message_id:
                words = message_words(str(row.get("display_content") or row.get("content") or ""))
                if words:
                    return words
    except OSError:
        pass
    return asked(state_dir, key).words


def summarize_words(words, limit: int | None = WORDS_CHARS) -> str:
    """The owner's words on one line, for display at most ``limit`` characters (None: all of them): when a question-card
    answer skipped questions (``answers.SKIPPED``), prioritize actual answers and owner supplements ahead of the
    skipped-question boilerplate so the owner's real directive is never chopped off at ``limit``."""
    raw = str(words or "")
    if answers.SKIPPED in raw and raw.lstrip().startswith(answers.ANSWER_START):
        parts = answers.answer_parts(raw)
        if parts:
            answered_items, notes, skipped, pending_q = [], [], 0, ""
            for kind, body in parts:
                if kind == "question":
                    pending_q = body
                elif kind == "answer":
                    choices = [part.strip() for part in body.split("；") if part.strip()]
                    real = [part for part in choices if part != answers.SKIPPED]
                    if real:
                        joined = "；".join(real)
                        answered_items.append(f"{cut(pending_q, 32)}：{joined}" if pending_q else joined)
                    else:
                        skipped += 1
                    pending_q = ""
                elif kind == "note":
                    cleaned = " ".join(body.split())
                    if cleaned:
                        notes.append(cleaned)
            segments = []
            if answered_items:
                segments.append("；".join(answered_items))
            if notes:
                segments.append("补充说明：" + "；".join(notes))
            if skipped:
                segments.append(f"跳过 {skipped} 题")
            if segments:
                raw = "；".join(segments)
    line = " ".join(raw.split())
    return line if limit is None else cut(line, limit)


def message_text(label, ask, words) -> str:
    """The message the butler's turn reads, as the owner sees it at the top level: the owner's words first (what the butler
    goes by), then the topic's reading of them (a note)."""
    said = summarize_words(words, WORDS_CHARS)
    return "\n".join((HEAD.format(label=label), *((butler.HANDOVER_SAID.format(label=label) + said,) if said else ()), f"{label} 转交说明：{ask}"))


handover_words = butler.handover_words


WHOLE_HEAD = butler.HANDOVER_WHOLE + "（含合并转发和引用的消息，上面只是开头）："
BACKGROUND_HEAD = "{label} 补充的背景（只给你看；建周期任务时写进 prompt，到点那一轮看不到 {label} 的对话）："


def _owner_direct_message(record) -> bool:
    mid = str((record or {}).get("message_id") or "")
    return is_owner_direct_message_id(mid) or mid.startswith("talk-") or turn_source.kind(record) == turn_source.OWNER


def whole_words(record, words, state_dir=None, *, shown="", steered: Asked = Asked()) -> str:
    """The owner's full words of the topic's turn ``record``, including merged forwards, quoted messages, question-card
    answers, and mid-run supplements (when ``state_dir`` is given), or of what he wrote into a lead's wake-up
    (``steered``, ``steered_in``: never the wake-up's own words); '' only when the displayed summary ``shown`` (by
    default ``summarize_words(words)``) already contains the full text without truncation or omission."""
    record = record or {}
    mid = str(record.get("message_id") or "")
    key = str(record.get("key") or "")
    if steered.said:
        whole = steered.model_words
    elif _owner_direct_message(record):
        if state_dir and key:
            owner = asked(state_dir, key)
            whole = owner.model_words or model_words(str(record.get("prompt_text") or ""))
        else:
            whole = model_words(str(record.get("prompt_text") or ""))
    elif mid.startswith(ANSWER):
        parts = []
        base = str(record.get("user_text") or "").strip()
        if base:
            parts.append(base)
        if state_dir and key:
            owner = asked(state_dir, key)
            extra = [text for text in owner.full[1:] if str(text).strip()]
            parts.extend(extra)
        whole = "\n\n".join(parts).strip()
    else:
        return ""
    displayed = shown if shown else summarize_words(words, WORDS_CHARS)
    return whole if whole and " ".join(whole.split()) != " ".join(str(displayed or "").split()) else ""


def butler_prompt(text, label, whole, items=(), background="", back=False, *, lead_project=None, keep=()) -> str:
    """What the butler's model reads of the handed-on message ``text``: the message itself, then the owner's words whole when
    there is more of them (``whole_words``), then the topic's ``background`` (``wanted``), then the attachments of his message
    (``items``, by the paths the topic got them at: ``carried``), then either ``LEAD_NOTE`` (anti-bounce for a project lead,
    no auto hand-back in phase 1) or, for an ordinary topic's ask with ``back`` and 协作 on, ``BACK_NOTE``; the card and
    history show ``text`` alone. ``keep``: where words too long to stand in it are kept (core/attachments.py quoted_or_kept)."""
    def quoted(words):
        return WHOLE_HEAD.format(label=label) + "\n" + "\n".join("> " + line for line in words.split("\n"))

    out = text
    if whole:
        out += "\n\n" + quoted_or_kept(quoted(whole), lambda: quoted(cut_middle(whole, EXCERPT_CHARS, EXCERPT_CHARS // 3)), keep)
    if background:
        out += "\n\n" + BACKGROUND_HEAD.format(label=label) + "\n" + background
    if items:
        out += f"\n\n用户在 {label} 的这条消息带了附件：{summary(items)}（本机路径列在下面，直接读取）\n" \
               + "\n".join(attachment_block(items))
    if lead_project:
        pid = str(lead_project.get("id") or "")
        pname = cut(" ".join(str(lead_project.get("name") or "").split()), projects.NAME_CHARS) or "专项"
        out += "\n\n" + LEAD_NOTE.format(project_name=pname, project_id=pid or "未知")
        if back:
            out += "\n" + LEAD_BACK_NOTE.format(project_name=pname)
    elif back and turn_source.enabled():
        out += "\n\n" + BACK_NOTE.format(label=label)
    return out


def carried(state_dir, record, chat, *, steered: Asked = Asked()) -> list:
    """The attachments of the owner's turn ``record`` (direct message, question-card continuation, and any mid-run
    supplements), or of the messages he wrote into a lead's wake-up (``steered``, ``steered_in``), validated under the
    topic's or state directory's incoming_media; [] when none."""
    record = record or {}
    mid = str(record.get("message_id") or "")
    state, topic = Path(state_dir), str(record.get("topic_id") or "")
    roots = (state / "topics" / topic / "incoming_media", state / "incoming_media")
    if steered.said:
        return carry(steered.attachments, roots) if steered.attachments else []
    if not (_owner_direct_message(record) or mid.startswith(ANSWER)):
        return []
    key = str(record.get("key") or "")
    owner = asked(state, key) if key else None
    items = list(owner.attachments) if owner and owner.attachments else []
    for item in listed_attachments(str(record.get("prompt_text") or "")):
        if item not in items:
            items.append(item)
    return carry(items, roots) if items else []


def collect(gateway, job, ctx) -> None:
    """After a task's runner exited: its ``ask_butler`` handed on, as the module says. Never raises. Nothing in a task
    runner (app/turns/detached.py after_job calls none there): a runner queues no job; its Bridge hands it on once it exits."""
    if getattr(gateway.runtime, "in_runner", False):
        return
    try:
        if not enabled():
            return
        record = find_job_record(ctx.state_dir, str(getattr(job, "message_id", "") or ""))
        path = str((record or {}).get("checkpoint_path") or "")
        ask = wanted(read_checkpoint(Path(path))) if path else None
        if not ask:
            return
        hand_on(gateway, job, ctx, record, ask)
    except Exception as exc:  # noqa: BLE001 - the turn's ending goes on; the checkpoint keeps the ask
        gateway.runtime.log(f"butler ask collect failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}: {str(exc)[:200]}")


def hand_on(gateway, job, ctx, record, ask) -> None:
    state, access = Path(ctx.state_dir), gateway.runtime.access
    topic, chat, key = str(record.get("topic_id") or ""), str(record.get("chat_id") or ""), str(record.get("key") or "")
    from_lead = is_lead_topic(state, topic, chat)
    member_proj = {} if from_lead else projects.active_member(state, topic, chat)
    redirected_candidate = bool(member_proj) and should_redirect_to_lead(ask)
    reason = ("not-finished" if record.get("status") not in ENDED_WELL
              else "not-authorized" if not record.get("verified_reply_authorized")
              else "retry" if retried(record) or retried(job)
              else "cross-project-loop" if (from_lead and key and cross_project_ask_for_turn(state, key, topic))
              else "not-the-owners" if not direct(record, access, state)
              else "topic" if not topic_ok(state, topic, chat, access) else "")
    if reason or not key:
        if reason == "retry" and redirected_candidate:
            gateway.runtime.log(f"butler ask ignored reason=retry-redirected-to-lead job=#{record.get('job_id')}")
            return
        gateway.runtime.log(f"butler ask ignored reason={reason or 'no-key'} job=#{record.get('job_id')}")
        if reason == "retry" and topic_ok(state, topic, chat, access):
            tell(gateway, job, ctx, record, "retry", asker_label(state, topic, chat))
        elif reason in ("not-the-owners", "cross-project-loop", "topic") and key:
            outcome = {"not-the-owners": "not_owner", "cross-project-loop": "cross_project_loop", "topic": "topic"}[reason]
            line = NOT_HANDED[outcome].format(
                label=asker_label(state, topic, chat),
                source=handoff_gate.source_label(record),
            )
            tell_ignored(gateway, job, ctx, record, target=TARGET_BUTLER, reason=outcome, line=line,
                         ask_text=ask.get("ask", ""))
        return
    path, now = record_path(state, key), time.time()
    steered = steered_in(state, record, access)  # A lead's wake-up he wrote into: his words are those, not the wake-up's.
    if redirected_candidate:
        lead_rec = read_object(ask_record_path(state, key, TARGET_LEAD))
        if lead_rec.get("redirected_from_butler") or handed_before(state, topic, ask["ask"], now, target=TARGET_LEAD):
            gateway.runtime.log(f"butler ask skipped job=#{record.get('job_id')}: handled via project lead")
            return
    proj = lead_project(state, topic, chat) if from_lead else {}
    pid = str(proj.get("id") or "")
    pname = cut(" ".join(str(proj.get("name") or "").split()), projects.NAME_CHARS) if proj else ""
    member_pid = str(member_proj.get("id") or "")
    member_pname = cut(" ".join(str(member_proj.get("name") or "").split()), projects.NAME_CHARS) if member_proj else ""
    label = asker_label(state, topic, chat)
    want_back = bool(ask.get("back"))
    with resource_lock("butler-ask", str(path)):  # The Bridge's own lock: collect runs in the Bridge alone.
        if state_router.exists(path) and read_for_write(path):
            return  # Handed on (or tried) once already: a turn read twice hands on once.
        if handed_before(state, topic, ask["ask"], now, target=TARGET_BUTLER):
            gateway.runtime.log(f"butler ask skipped job=#{record.get('job_id')}: the same words were handed on")
            return
        words = owner_words(state, topic, str(record.get("message_id") or ""), key, steered=steered)
        shown_said = summarize_words(words, WORDS_CHARS)
        full_words = whole_words(record, words, state, shown=shown_said, steered=steered)
        full_owner = full_words or words
        saved_owner = model_words(full_owner)
        items = carried(state, record, chat, steered=steered)
        text = message_text(label, ask["ask"], words)
        prompt = butler_prompt(text, label, full_words, items,
                               ask.get("background", ""), back=want_back, lead_project=proj or None,
                               keep=(state, butler.butler_topic_id(chat), f"ask-{path.stem}"))
        ask_ref = make_handoff_ref(
            "ask_butler", from_room=f"lead:{pid}" if (from_lead and pid) else f"topic:{topic}", to_room="butler",
            from_job_key=key, source_message_id=str(record.get("message_id") or ""),
        )
        handoff = build_handoff(
            "handover", by="lead" if from_lead else "topic", task_text=ask["ask"], origin_text=full_owner, items=items,
            meta={"from_job_key": key, "source_topic_id": topic,
                  "source_message_id": str(record.get("message_id") or ""), "at": now,
                  **({"project_id": pid} if from_lead and pid else {}),
                  **({"member_project_id": member_pid} if member_pid else {}),
                  **({"handoff_ref": ask_ref} if ask_ref else {})},
        )
        group = chat in getattr(getattr(access, "spaces", None), "personal_groups", ())
        mine = {"job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat, "ask": ask["ask"],
                "why": ask["why"], "target": TARGET_BUTLER,
                **({"background": ask["background"]} if ask.get("background") else {}),
                **({"back": True} if want_back else {}),
                **({"from_lead": True, "project_id": pid, "project_name": pname} if from_lead else {}),
                **({"member_project_id": member_pid, "member_project_name": member_pname} if member_pid else {}),
                **({"owner_words": saved_owner} if saved_owner else {}),
                "text": text, "group": group, "state": "sending", "at": now}
        write_json(path, mine, ensure_ascii=False, indent=2)
    base = gateway.topics.apps[gateway.topics.default].harness.context
    owner = gateway.runtime.owner_open_id or ""
    event = {"chat_id": chat, "chat_type": "group" if group else "p2p", "sender_id": owner, "sender_type": "user",
             "message_type": "text"}
    from covey.feishu.transport import last_failure

    # What it settles as when a step raises: the message not sent, perhaps sent (never sent again, rule 1), sent with no
    # turn of the butler's; never left "sending" or "sent" with nothing to come of it and nothing said (T688).
    outcome, stage, queued = "", "failed", None
    try:
        app = gateway.butler.app_for(base, event, True)
        if app is None:
            outcome = "no_butler"
        else:
            stage = "uncertain"
            message = gateway.messenger.send_text(base.profile, chat, text,
                                                  gateway.voice.safe_key(f"butler-ask-{path.stem[:24]}"))
            if not message:
                failure = last_failure()
                outcome = "failed" if failure is not None and not failure.ambiguous else "uncertain"
            else:
                stage, mine = "not_queued", {**mine, "message_id": message, "sent_at": time.time()}
                with resource_lock("butler-ask", str(path)):
                    current = read_for_write(path) if state_router.exists(path) else {}
                    write_json(path, {**mine, **current, "message_id": message, "sent_at": mine["sent_at"],
                                      "state": "sent"}, ensure_ascii=False, indent=2)
                # The turn's words are the topic's and its model's; what he said himself goes with it apart.
                queued = queue_turn(gateway, base, app, chat, message, text, owner,
                                    (topic, str(record.get("message_id") or ""), memory_proof.owner_rows(access, state, record)),
                                    prompt=prompt, handoff=handoff)
                outcome = "" if queued is not None else "not_queued"
    except Exception as exc:  # noqa: BLE001 - said in the topic as what became of it
        gateway.runtime.log(f"butler ask raised job=#{record.get('job_id')} as {stage}: "
                            f"{type(exc).__name__}: {str(exc)[:200]}")
        outcome = stage
    if outcome:
        return settle(gateway, job, ctx, record, path, mine, outcome, label)
    with resource_lock("butler-ask", str(path)):
        current = read_for_write(path) if state_router.exists(path) else {}
        merged = {**mine, **current, "state": "sent", "butler_job": queued}
        if not current.get("lifecycle"):
            merged["lifecycle"] = "queued"
            merged["lifecycle_at"] = time.time()
            merged["lifecycle_job"] = queued
        write_json(path, merged, ensure_ascii=False, indent=2)
    notify_web(gateway, topic)
    gateway.runtime.log(f"butler ask handed on job=#{record.get('job_id')} topic={topic[-8:]} "
                        f"message={mine['message_id'][-8:]}")


def queue_turn(gateway, base, app, chat, message, text, owner, origin, *, prompt="", handoff=None) -> str | None:
    """The butler's turn on ``message`` (the bot's message at the top level), queued behind whatever of the butler's runs:
    its topic.json as the settings say (app/butler/butler.py keep_topic), the message the butler's, its history line, and the job
    with the turn source ``handover``; its model reads ``prompt`` (``butler_prompt``: the owner's words whole), its card and
    history ``text``. ``origin``: the topic, its turn's message id and what he said in it himself (core/spoken.py). The job's
    message id, None when it was not queued."""
    topic, said, spoken = origin
    app = gateway.topics.apps.get(gateway.butler.keep_topic(base, app, chat)) or app
    topic_id = butler.butler_topic_id(chat)
    remember_topic_message(base.state_dir, topic_id, chat, message)
    target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    if target.topic_id != topic_id:
        return None
    source = turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER,
                              origin={"topic": topic, "message_id": said, "chat": chat,
                                      **({"question": said.removeprefix(ANSWER)} if said.startswith(ANSWER) else {})})
    if app.submission.precheck(target, chat, message):
        return None  # Refused by the butler's model settings, said under the message: no history line left behind.
    full_path = maybe_save_full_text(target.history_path, message, text, prompt or text)
    append_history(target.history_path, "user", text,
                   {"message_id": message, "chat_id": chat,
                    **({"sender_id": owner} if owner else {}),
                    **({"full_text_path": full_path} if full_path else {})})
    job = app.submission.enqueue_chat_job(target, text, chat, message, prompt_content=prompt or text,
                                          sender_id=owner, source=source, handoff=handoff, spoken=spoken)
    return None if job is None else str(getattr(job, "message_id", "") or message)


def notify_web(gateway, topic: str) -> None:
    """Wake web sync right away for ``topic`` so handover receipts show without waiting for a full pass."""
    sync = getattr(gateway, "web_sync", None)
    if sync is None or not topic:
        return
    fn = getattr(sync, "handover_changed", None) or getattr(sync, "task_ended", None)
    if callable(fn):
        try:
            fn(topic)
        except Exception as exc:  # noqa: BLE001 - handover record is already persisted on disk
            gateway.runtime.log(f"butler ask web notify failed topic={str(topic)[-8:]}: {type(exc).__name__}")


def settle(gateway, job, ctx, record, path, mine, outcome, label) -> None:
    """Not handed on: the record says why (including a failed receipt for web), and the thread tells the owner."""
    now = time.time()
    line = NOT_HANDED[outcome].format(label=label)
    with resource_lock("butler-ask", str(path)):
        current = read_for_write(path) if state_router.exists(path) else {}
        receipts = [row for row in current.get("status_receipts") or () if isinstance(row, dict)]
        if not any(row.get("lifecycle") == "failed" and row.get("line") == line for row in receipts):
            receipts.append({"at": now, "lifecycle": "failed", "job": str(record.get("key") or ""), "line": line})
            receipts = receipts[-STATUS_RECEIPTS_KEPT:]
        write_json(path, {**mine, **current, "state": outcome, "lifecycle": "failed", "lifecycle_at": now,
                          "failure_reason": outcome, "status_receipts": receipts}, ensure_ascii=False, indent=2)
    notify_web(gateway, str(record.get("topic_id") or ""))
    gateway.runtime.log(f"butler ask not handed on job=#{record.get('job_id')}: {outcome}")
    tell(gateway, job, ctx, record, outcome, label)


def tell(gateway, job, ctx, record, outcome, label) -> None:
    jctx = context_for_job(ctx, job)
    chat, topic = str(record.get("chat_id") or ""), str(record.get("topic_id") or "")
    line = NOT_HANDED[outcome].format(label=label, source=handoff_gate.source_label(record))
    voice_key = gateway.voice.key("butler-ask-" + outcome, record.get("key") or "")
    if is_lead_topic(ctx.state_dir, topic, chat):
        send_topic_receipt(gateway, Path(ctx.state_dir), job, ctx, topic, chat, line, voice_key, from_lead=True)
        return
    gateway.messenger.send_message(jctx.profile, chat, line, voice_key, voice=gateway.voice,
                                   reply_to_message_id=jctx.reply_to_message_id)


def tell_ignored(gateway, job, ctx, record, *, target: str, reason: str, line: str, ask_text: str = "") -> None:
    """Persist a non-dedup failure receipt for web visibility and send a visible notice to the topic thread."""
    state = Path(ctx.state_dir)
    chat, topic = str(record.get("chat_id") or ""), str(record.get("topic_id") or "")
    key = str(record.get("key") or "")
    if not chat or not topic:
        return
    try:
        if load_topic(state, topic).get("proxy"):
            return
    except (OSError, ValueError) as exc:
        gateway.runtime.log(f"ignored ask topic unreadable job=#{record.get('job_id')} topic={topic[-8:]}: {type(exc).__name__}")
        return
    if key:
        path = lead_record_path(state, key) if target == TARGET_LEAD else record_path(state, key)
        now = time.time()
        try:
            with resource_lock("butler-ask", str(path)):
                current = read_for_write(path) if state_router.exists(path) else {}
                if not current:
                    write_json(path, {
                        "job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat,
                        "message_id": str(record.get("message_id") or ""), "ask": cut(ask_text, ASK_CHARS),
                        "target": target, "state": reason, "lifecycle": "failed", "lifecycle_at": now, "at": now,
                        "failure_reason": reason,
                        "status_receipts": [{"at": now, "lifecycle": "failed", "job": key, "line": line}],
                    }, ensure_ascii=False, indent=2)
        except (OSError, ValueError) as exc:
            gateway.runtime.log(f"ignored ask receipt not persisted job=#{record.get('job_id')}: {type(exc).__name__}")
        notify_web(gateway, topic)
    prefix = "member-ask-" if target == TARGET_LEAD else "butler-ask-"
    voice_key = gateway.voice.key(prefix + reason, key or str(record.get("message_id") or ""))
    if is_lead_topic(state, topic, chat):
        send_topic_receipt(gateway, state, job, ctx, topic, chat, line, voice_key, from_lead=True)
        return
    root, same_chat = reply_root(state, topic, chat)
    jctx = context_for_job(ctx, job)
    reply_to = root if (same_chat and root) else jctx.reply_to_message_id
    gateway.messenger.send_message(jctx.profile, chat, line, voice_key, voice=gateway.voice,
                                   reply_to_message_id=reply_to)


def _question_prior_job(state: Path, record: dict, auto: bool = False) -> str:
    """Prior job key that asked the question whose owner-answered continuation is ``record``; '' otherwise. ``auto``:
    夜间自动推进's continuation (``answer_for`` the Bridge asserts) goes back too, for the walks that must not lose a turn's
    start (``_lead_turn_chain``: a turn another lead's ask came in by goes on in such a continuation, still one hop)."""
    mid = str(record.get("message_id") or "")
    if not mid.startswith(ANSWER):
        return ""
    token = mid.removeprefix(ANSWER)
    if not token or "/" in token or token.startswith("."):
        return ""
    stamped = turn_source.of(record)
    owner_answer = turn_source.kind(record) == turn_source.ANSWER and turn_source.level(record) == turn_source.LEVEL_OWNER
    auto_answer = (auto and turn_source.kind(record) == turn_source.ANSWER_FOR
                   and stamped.get("asserted_by") == turn_source.PARTY_BRIDGE)
    if stamped is not None and not owner_answer and not auto_answer:
        return ""
    question = read_object(state / "questions" / f"{token}.json")
    if not question:
        return ""
    answer_by = question.get("answer_by") if isinstance(question.get("answer_by"), dict) else {}
    if (triage.state(question) == triage.ANSWERED
            or str(question.get("answer_event") or "").startswith("lead-")
            or answer_by.get("party") == "lead"):
        return ""
    return str(question.get("job_key") or "")


def _typed_prior_job(state: Path, record: dict) -> str:
    """Prior job key that ``record`` went on from when it is the owner's own words typed while that turn of the topic
    waited for an answer; '' otherwise. Its record does not name it: that turn's does, ``continued`` with ``resumed_by`` this message
    (app/turns/runs.py _continue_previous, app/clicks/task_controls.py acknowledge_waiting_answer). A turn folded or
    superseded by a newer question (``superseded_question_by``, app/questions/questions.py) names in ``resumed_by`` one
    that did not go on from it; an ``answer-`` continuation is ``_question_prior_job``'s."""
    mid, topic = str(record.get("message_id") or ""), str(record.get("topic_id") or "")
    if not mid or not topic or mid.startswith(ANSWER) or turn_source.level(record) != turn_source.LEVEL_OWNER:
        return ""
    rows = directory_store(records_dir(state)).query(
        lambda row: row.get("resumed_by") == mid and not row.get("superseded_question_by"),
        topic_id=topic, status="continued", readonly=True)
    return str(rows[0][1].get("key") or "") if rows else ""


def handover_chain(state_dir, start_key) -> tuple[str, dict | None, list[tuple[str, dict]]]:
    """Walk back from ``start_key`` through ``retry_of``, owner-answered ``answer-<token>`` continuations and the
    owner's typed replies to a waiting turn (``_typed_prior_job``), bounded and cycle-safe. Returns
    ``("handover", handover_record, chain)`` when the chain reaches a ``handover`` turn, else ``("", None, chain)``
    where ``chain`` is ``[(key, record), ...]`` newest first."""
    state = Path(state_dir)
    current = str(start_key or "")
    seen: set[str] = set()
    chain: list[tuple[str, dict]] = []
    topic, chat = "", ""
    while current and current not in seen and len(seen) < HANDOVER_HOPS:
        seen.add(current)
        rec = find_job_record(state, current)
        if not rec:
            break
        rec_topic = str(rec.get("topic_id") or "")
        rec_chat = str(rec.get("chat_id") or "")
        if topic and rec_topic and rec_topic != topic:
            break
        if chat and rec_chat and rec_chat != chat:
            break
        topic, chat = topic or rec_topic, chat or rec_chat
        rec_key = str(rec.get("key") or current)
        seen.add(rec_key)
        chain.append((rec_key, rec))
        retry_of = str(rec.get("retry_of") or "")
        if retry_of and retry_of not in seen:
            current = retry_of
            continue
        if turn_source.kind(rec) == turn_source.HANDOVER:
            return turn_source.HANDOVER, rec, chain
        prior = _question_prior_job(state, rec) or _typed_prior_job(state, rec)
        current = prior if prior and prior not in seen else ""
    for _, rec in reversed(chain):
        if turn_source.kind(rec) == turn_source.HANDOVER:
            return turn_source.HANDOVER, rec, chain
    return "", None, chain


def taken_member_asks(state_dir, project_id, lead_job_key) -> list[dict]:
    """Structured ``member_ask`` inbox receipts of ``project_id`` taken by ``lead_job_key``, paired with their
    ``butler-asks`` record when present, oldest first. Reads project inbox files directly without importing
    ``app/project/*`` so layer direction stays strictly downward."""
    if not state_dir or not project_id or not lead_job_key:
        return []
    state = Path(state_dir)
    folder = projects.folder(state) / str(project_id) / "inbox"
    try:
        paths = state_router.json_paths(folder)
    except OSError:
        return []
    found = []
    for path in paths:
        item = read_object(path)
        if item.get("kind") != MEMBER_ASK_KIND or item.get("taken_by") != lead_job_key:
            continue
        ask_key = str(item.get("ask_key") or "")
        if not ask_key:
            ask_key = str(item.get("job") or "")
        ask_rec = read_object(ask_record_path(state, ask_key, TARGET_LEAD)) if ask_key else {}
        found.append({"receipt": item, "ask": ask_rec, "ask_key": ask_key})
    found.sort(key=lambda row: (float(row["receipt"].get("at") or 0), str(row["receipt"].get("id") or "")))
    return found


def back_of(state_dir, job_key_str) -> dict:
    """交回: the topic a butler handover turn (or its owner-answered ``answer-`` / retry continuation) OR a project
    lead turn responding to a member topic's ``ask_lead(back=True)`` hands results back to:
    ``{topic, chat, message_id, job_key, job_id, words, ask[, via]}``; ``{}`` otherwise. Project leads asking the
    butler (``from_lead``) still never open ``back_of`` links in phase 1."""
    state = Path(state_dir)
    kind, handover_rec, chain = handover_chain(state, job_key_str)
    if kind == turn_source.HANDOVER and handover_rec is not None:
        origin = turn_source.origin(handover_rec)
        topic, said = origin.get("topic", ""), origin.get("message_id", "")
        asker = find_job_record(state, said) if topic and said else None
        if not asker or str(asker.get("topic_id") or "") != topic:
            return {}
        key = str(asker.get("key") or "")
        mine = read_object(record_path(state, key)) if key else {}
        chat = str(handover_rec.get("chat_id") or "")
        if not chat:
            chat = str(mine.get("chat_id") or "")
        if not mine.get("back") or mine.get("topic_id") != topic or mine.get("from_lead") or is_lead_topic(state, topic, chat):
            return {}
        return {"topic": topic, "chat": chat, "message_id": said,
                "job_key": key, "job_id": int(asker.get("job_id") or 0), "ask": str(mine.get("ask") or ""),
                "words": str(mine.get("owner_words") or "") or owner_words(state, topic, said, key)}
    # One member topic's ``back`` ask taken is the topic what the lead hands on answers; with two or more, which one a
    # hand-on is for is not known, and nothing is linked rather than the newest guessed: the result comes to the lead,
    # which hands it on itself.
    found = member_backs(state, chain)
    return found[0] if len(found) == 1 else {}


def member_backs(state_dir, chain) -> list[dict]:
    """The member topics whose ``ask_lead(back=True)`` the lead turn of ``chain`` (``handover_chain``'s, newest first) took,
    each once (its newest ask), as ``back_of`` says one: [] when the chain is not a project lead's."""
    state = Path(state_dir)
    if not chain:
        return []
    head_rec = chain[0][1]
    lead_topic = str(head_rec.get("topic_id") or "")
    chat = str(head_rec.get("chat_id") or "")
    if not is_lead_topic(state, lead_topic, chat):
        return []
    proj = lead_project(state, lead_topic, chat)
    pid = str(proj.get("id") or "")
    if not pid:
        return []
    found: dict[str, dict] = {}
    for k, _ in chain:
        for row in reversed(taken_member_asks(state, pid, k)):
            receipt, mine, ask_key = row["receipt"], row["ask"], row["ask_key"]
            topic = str(receipt.get("thread") or "")
            if not topic:
                topic = str(mine.get("topic_id") or "")
            said = str(receipt.get("message_id") or "")
            if not said:
                said = str(mine.get("message_id") or "") or ask_key
            if not topic or not ask_key or topic in found:
                continue
            if not (mine.get("back") is True and mine.get("target") == TARGET_LEAD and mine.get("project_id") == pid):
                continue
            asker = find_job_record(state, ask_key) or find_job_record(state, said) or {}
            if asker and str(asker.get("topic_id") or "") not in ("", topic):
                continue
            use_chat = chat or str(mine.get("chat_id") or "")
            job_id_val = int(asker.get("job_id") or 0)
            if not job_id_val:
                job_id_val = int(mine.get("job_id") or 0)
            found[topic] = {"topic": topic, "chat": use_chat, "message_id": str(asker.get("message_id") or said),
                            "job_key": ask_key, "job_id": job_id_val,
                            "ask": str(mine.get("ask") or ""),
                            "words": str(mine.get("owner_words") or "") or owner_words(state, topic, said, ask_key),
                            "via": TARGET_LEAD}
    return list(found.values())


def reply_preview(text: str, limit: int = TARGET_PREVIEW_CHARS) -> str:
    """First two non-empty lines of a reply for compact web chips, clipped with an ellipsis when longer."""
    cleaned = kept_lines(text)
    if not cleaned:
        return ""
    lines = [line for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return ""
    more = len(lines) > 2
    head = "\n".join(lines[:2])
    if len(head) > limit:
        return head[:max(1, limit - 1)].rstrip() + "…"
    return head.rstrip() + "…" if more else head


def target_anchor(project_id: str, job_id: int = 0, job_key_str: str = "") -> str:
    """Direct web workbench anchor to a target project's lead chat and specific downstream turn."""
    pid = str(project_id or "").strip()
    if not pid:
        return ""
    base = f"/projects/{urllib.parse.quote(pid, safe='')}"
    if isinstance(job_id, int) and not isinstance(job_id, bool) and job_id > 0:
        return f"{base}/chat?job={job_id}"
    key = str(job_key_str or "").strip()
    if key:
        return f"{base}/chat?job_key={urllib.parse.quote(key, safe='')}"
    return base


def cross_project_origin(state_dir, butler_job_key: str) -> dict:
    """Resolve the originating ``butler-asks`` record for a butler handover turn (walking answer/retry chains).

    Returns ``{ask_key, source_topic_id, source_project_id, source_project_name, source_label, from_lead, back, ask,
    butler_job_key, chat_id}`` or ``{}`` when ``butler_job_key`` is not handling a handover ask (``source_label``: how the
    asker is named, ``asker_label``).
    """
    if not state_dir or not butler_job_key:
        return {}
    state = Path(state_dir)
    kind, handover_rec, _ = handover_chain(state, butler_job_key)
    if kind != turn_source.HANDOVER or handover_rec is None:
        return {}
    origin = turn_source.origin(handover_rec)
    source_topic, said = origin.get("topic", ""), origin.get("message_id", "")
    if not source_topic or not said:
        return {}
    asker = find_job_record(state, said)
    if not asker or str(asker.get("topic_id") or "") != source_topic:
        return {}
    ask_key = str(asker.get("key") or "")
    if not ask_key:
        return {}
    mine = read_object(record_path(state, ask_key))
    if not mine or str(mine.get("state") or "") != "sent" or mine.get("topic_id") != source_topic:
        return {}
    handover_key = str(handover_rec.get("key") or "")
    if mine.get("butler_job") and handover_key and mine.get("butler_job") != handover_key:
        return {}
    chat = str(handover_rec.get("chat_id") or "") or str(mine.get("chat_id") or "")
    from_lead = bool(mine.get("from_lead")) or is_lead_topic(state, source_topic, chat)
    source_pid = str(mine.get("project_id") or "")
    source_pname = str(mine.get("project_name") or "")
    if from_lead and not source_pid:
        proj = lead_project(state, source_topic, chat)
        source_pid = str(proj.get("id") or "")
        source_pname = cut(" ".join(str(proj.get("name") or "").split()), projects.NAME_CHARS)
    return {
        "ask_key": ask_key,
        "source_topic_id": source_topic,
        "source_project_id": source_pid,
        "source_project_name": source_pname or "专项",
        "source_label": asker_label(state, source_topic, chat),
        "from_lead": from_lead,
        "back": bool(mine.get("back")),
        "ask": str(mine.get("ask") or ""),
        "butler_job_key": handover_key or str(butler_job_key),
        "chat_id": chat,
    }


def forwarded_projects_for_chain(state_dir, job_keys) -> list[dict]:
    """``project_send`` targets dispatched by any job in ``job_keys``, oldest first, deduplicated by token/target."""
    state = Path(state_dir)
    seen, found = set(), []
    for k in reversed(list(job_keys)):
        for token, row in butler_opened.by_job(state, k):
            if not butler_opened.answered(row) or butler_opened.topic_of(row):
                continue
            data = (row.get("answer") or {}).get("data") or {}
            lead_tid = str(row.get("lead_topic_id") or "")
            pid = str(row.get("project_id") or "")
            if not lead_tid or not pid:
                continue
            if row.get("requeued_message_id"):
                down_key = job_key(str(row["requeued_message_id"]), row.get("requeued_job_id") or "")
                steered = False
            elif data.get("steered") is True and data.get("job_key"):
                down_key = str(data["job_key"])
                steered = True
            else:
                down_key = str(data.get("job_key") or "") or (butler_opened.HANDED + token)
                steered = False
            dedup = token or f"{pid}:{down_key}"
            if dedup in seen:
                continue
            seen.add(dedup)
            proj = projects.read_record(state, pid, readonly=True) or {}
            pname = cut(" ".join(str(proj.get("name") or "").split()), projects.NAME_CHARS) or "专项"
            found.append({
                "project_id": pid,
                "project_name": pname,
                "lead_topic_id": lead_tid,
                "job_key": down_key,
                "request_token": token,
                "steered": steered,
                "at": float(row.get("at") or 0),
                "phase": "queued",
            })
    return found


def _target_phase(item: dict) -> str:
    val = item.get("phase")
    if val:
        return str(val)
    return str(item.get("status") or "")


def _target_identity(item: dict) -> tuple[str, str]:
    token = str(item.get("request_token") or "")
    if token:
        return ("token", token)
    return ("pair", f"{item.get('project_id') or ''}:{item.get('job_key') or ''}")


def _merge_targets(existing, incoming) -> list[dict]:
    """Merge target project entries preserving order and keeping richer settled phase/summary metadata."""
    merged: list[dict] = []
    index: dict[tuple[str, str], int] = {}
    for raw in existing or ():
        if not isinstance(raw, dict) or not raw.get("project_id"):
            continue
        item = dict(raw)
        ident = _target_identity(item)
        index[ident] = len(merged)
        merged.append(item)
    rank = {"": 0, "queued": 1, "running": 2, "waiting_user": 3, "failed": 4, "done": 5}
    for raw in incoming or ():
        if not isinstance(raw, dict) or not raw.get("project_id"):
            continue
        item = dict(raw)
        ident = _target_identity(item)
        pos = index.get(ident)
        if pos is None:
            for idx, prev in enumerate(merged):
                if (prev.get("project_id") == item.get("project_id")
                        and prev.get("lead_topic_id") == item.get("lead_topic_id")
                        and (not prev.get("request_token") or not item.get("request_token")
                             or prev.get("job_key") == item.get("job_key"))):
                    pos = idx
                    break
        if pos is None:
            index[ident] = len(merged)
            merged.append(item)
            continue
        prev = merged[pos]
        combined = dict(prev)
        prev_phase = _target_phase(prev)
        next_phase = _target_phase(item)
        for key, value in item.items():
            if key in ("phase", "status"):
                if rank.get(next_phase, 0) >= rank.get(prev_phase, 0) or (
                        prev_phase == "waiting_user" and next_phase in ("queued", "running")) or (
                        prev.get("steered") and prev_phase == "running" and next_phase == "queued"):
                    combined["phase"] = next_phase
                    combined.pop("status", None)
            elif value not in (None, "", 0, [], {}) or key not in combined:
                combined[key] = value
        if item.get("steered") is False and prev.get("steered") is True and item.get("job_key") != prev.get("job_key"):
            combined["steered"] = False
        merged[pos] = combined
        index[_target_identity(combined)] = pos
    return merged


def register_target_project(state_dir, ask_key: str, topic: str, target: dict) -> bool:
    """Persist a ``project_send`` target onto ``butler-asks/<ask_key>.json`` as soon as it is dispatched."""
    if not state_dir or not ask_key or not topic or not isinstance(target, dict) or not target.get("project_id"):
        return False
    state = Path(state_dir)
    path = record_path(state, ask_key)
    with resource_lock("butler-ask", str(path)):
        if not state_router.exists(path):
            return False
        mine = read_for_write(path)
        if not mine or mine.get("topic_id") != topic:
            return False
        targets = _merge_targets(mine.get("target_projects"), [target])
        updated = {**mine, "target_projects": targets}
        if str(mine.get("lifecycle") or "") in ("", "queued"):
            updated["lifecycle"] = "running"
            updated["lifecycle_at"] = time.time()
        write_json(path, updated, ensure_ascii=False, indent=2)
    return True


def _lead_turn_chain(state: Path, start_key: str) -> list[tuple[str, dict]]:
    """Walk backward from ``start_key`` inside a project lead topic through retry/question/typed continuations (夜间自动推进's
    answers among them: a turn that came in from another project goes on in them, and stays one hop)."""
    current = str(start_key or "")
    seen: set[str] = set()
    chain: list[tuple[str, dict]] = []
    topic, chat = "", ""
    while current and current not in seen and len(seen) < HANDOVER_HOPS:
        seen.add(current)
        rec = find_job_record(state, current)
        if not rec:
            break
        rec_topic = str(rec.get("topic_id") or "")
        rec_chat = str(rec.get("chat_id") or "")
        if topic and rec_topic and rec_topic != topic:
            break
        if chat and rec_chat and rec_chat != chat:
            break
        topic, chat = topic or rec_topic, chat or rec_chat
        rec_key = str(rec.get("key") or current)
        seen.add(rec_key)
        chain.append((rec_key, rec))
        retry_of = str(rec.get("retry_of") or "")
        if retry_of and retry_of not in seen:
            current = retry_of
            continue
        prior = _question_prior_job(state, rec, auto=True) or _typed_prior_job(state, rec)
        current = prior if prior and prior not in seen else ""
    return chain


def _handoff_cross_ask(record: dict) -> dict:
    """The validated source and action of a direct project-lead ask (the shared ``cross_turn`` reading)."""
    from covey.app.project.cross_turn import anchor

    return anchor(record)


def cross_project_ask_for_turn(state_dir, job_key_str: str, lead_topic_id: str = "") -> dict:
    """Return the originating ``cross_project_ask`` anchor if ``job_key_str`` (or any ancestor along its
    question-answer / retry / typed continuation chain, or an active ``steered=True`` supplement) came from
    another project's cross-project handover; ``{}`` otherwise. Guards against A -> B -> A ping-pong loops."""
    if not state_dir or not job_key_str:
        return {}
    state = Path(state_dir)
    chain = _lead_turn_chain(state, str(job_key_str))
    chain_keys = {str(job_key_str)}
    cur_topic = str(lead_topic_id or "")
    for ck, rec in chain:
        chain_keys.add(ck)
        if not cur_topic:
            cur_topic = str(rec.get("topic_id") or "")
        anchor = _handoff_cross_ask(rec)
        if anchor:
            return anchor
        if ck.startswith("requeue-"):
            resolved = butler_opened.resolve_requeued(state, ck, cur_topic)
            if resolved is not None and _handoff_cross_ask(resolved[1]):
                return _handoff_cross_ask(resolved[1])
    if not cur_topic:
        return {}
    cutoff = time.time() - SAME_DAYS * 86400
    try:
        paths = state_router.json_paths(state / FOLDER)
    except OSError:
        return {}
    for p in paths:
        try:
            if state_router.mtime(p) < cutoff:
                continue
        except OSError:
            continue
        mine = read_object(p)
        if not mine or str(mine.get("state") or "") != "sent" or not mine.get("target_projects"):
            continue
        if str(mine.get("lifecycle") or "") in ("failed", "skipped"):
            continue
        for tp in mine.get("target_projects") or ():
            if not isinstance(tp, dict) or str(tp.get("lead_topic_id") or "") != cur_topic:
                continue
            if not tp.get("steered"):
                continue
            token = str(tp.get("request_token") or "")
            if token and butler_opened.by_token(state, token).get("requeued_message_id"):
                continue
            if str(tp.get("job_key") or "") in chain_keys:
                return {
                    "ask_key": str(mine.get("job_key") or ""),
                    "source_project_id": str(mine.get("project_id") or ""),
                    "source_project_name": str(mine.get("project_name") or ""),
                    "source_topic_id": str(mine.get("topic_id") or ""),
                    "back": bool(mine.get("back")),
                    "steered": True,
                }
    return {}


def _steered_held_for_question(state: Path, entry: dict) -> bool:
    """Whether a ``steered=True`` supplement was held unread because the target busy turn paused on its own question."""
    if not entry.get("steered"):
        return False
    lead_tid = str(entry.get("lead_topic_id") or "")
    token = str(entry.get("request_token") or "")
    if not lead_tid or not token:
        return False
    delivery = deliveries.read_delivery(deliveries.delivery_path(state, lead_tid, butler_opened.HANDED + token))
    if not isinstance(delivery, dict):
        return False
    if str(delivery.get("requeue_state") or "") == "held":
        return True
    status = str(delivery.get("status") or "")
    return bool(delivery.get("requeue_next") and status and status != "read")


def _walk_target_job(state: Path, entry: dict) -> tuple[dict, list[str]]:
    """Resolve live downstream lead turn state for one ``target_projects`` entry without scanning ``opened/``."""
    out = dict(entry)
    cur_key = str(out.get("job_key") or "")
    token = str(out.get("request_token") or "")
    if token and (out.get("steered") or not cur_key):
        opened_row = butler_opened.by_token(state, token)
        if opened_row.get("requeued_message_id"):
            cur_key = job_key(str(opened_row["requeued_message_id"]), opened_row.get("requeued_job_id") or "")
            out["job_key"] = cur_key
            out["steered"] = False
    if not cur_key:
        return out, []
    walked: list[str] = []
    seen: set[str] = set()
    saved_wq = out.get("waiting_question") if isinstance(out.get("waiting_question"), dict) else {}
    for _ in range(HANDOVER_HOPS):
        if not cur_key or cur_key in seen:
            break
        seen.add(cur_key)
        job = find_job_record(state, cur_key)
        if not job:
            if _target_phase(out) == "waiting_user" and len(seen) <= 1:
                qtok = str(saved_wq.get("token") or "")
                if qtok and (ANSWER + qtok) not in seen and find_job_record(state, ANSWER + qtok):
                    cur_key = ANSWER + qtok
                    continue
                closed, close_reason, close_at = _closed_question_info(state, qtok, cur_key)
                if closed:
                    out.update({"phase": "failed", "failure_reason": close_reason,
                                "updated_at": close_at or out.get("updated_at") or 0.0})
                    out.pop("status", None)
            return out, walked
        job_k = str(job.get("key") or cur_key)
        seen.add(job_k)
        walked.append(job_k)
        jid = int(job.get("job_id") or 0)
        if jid > 0:
            out["job_id"] = jid
        out["job_key"] = job_k
        out.pop("status", None)
        jstatus = str(job.get("status") or "")
        if jstatus == "queued":
            out["phase"] = "queued"
            return out, walked
        if jstatus in ("running", "cancel_requested"):
            out["phase"] = "running"
            return out, walked
        if jstatus == "done":
            if job.get("verified_reply_authorized") is not True:
                # Rule 5: never expose or settle an unauthorized turn's raw final_text.
                if str(job.get("verified_reply_state") or "") in ("invalidated", "revoked"):
                    out["phase"] = "failed"
                    out["failure_reason"] = "对端回复未通过授权校验"
                    out["updated_at"] = max(float(out.get("updated_at") or 0), _record_time(job))
                else:
                    out["phase"] = "running"
                out.pop("waiting_question", None)
                return out, walked
            out["phase"] = "done"
            out["updated_at"] = max(float(out.get("updated_at") or 0), _record_time(job))
            if not out.get("replied_at"):
                out["replied_at"] = _record_time(job)
            final_text = str(job.get("final_text") or "").strip()
            if final_text and not out.get("reply_summary"):
                out["reply_summary"] = receipt_text(final_text, TARGET_SUMMARY_CHARS)
            if final_text and not out.get("reply_preview"):
                out["reply_preview"] = reply_preview(final_text)
            if job.get("result_file_path") and not out.get("result_file_path"):
                out["result_file_path"] = str(job["result_file_path"])
            out.pop("waiting_question", None)
            out.pop("failure_reason", None)
            return out, walked
        if jstatus in FAILED_STATUSES:
            retried_by = str(job.get("retried_by") or "")
            nxt = _followup_job(state, job, retried_by, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or retried_by)
                continue
            if retry_pending(job, include_queued=True) or retry_queued(job):
                out["phase"] = "queued"
                return out, walked
            out["phase"] = "failed"
            out["failure_reason"] = str(out.get("failure_reason") or failed_reason(job, TARGET_LEAD))
            out["updated_at"] = max(float(out.get("updated_at") or 0), _record_time(job))
            return out, walked
        if jstatus == "continued":
            resumed = str(job.get("resumed_by") or "").strip()
            nxt = _followup_job(state, job, resumed, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or resumed)
                continue
            if resumed.startswith(ANSWER) and resumed not in seen:
                qtok = resumed.removeprefix(ANSWER)
                qpath = (state / "questions" / f"{qtok}.json"
                         if qtok and "/" not in qtok and not qtok.startswith(".") else None)
                if qpath is not None and state_router.exists(qpath) and read_object(qpath).get("status") == "answered":
                    out["phase"] = "queued"
                    return out, walked
            qtok = str(saved_wq.get("token") or "")
            closed, close_reason, close_at = _closed_question_info(state, qtok, job_k)
            out["phase"] = "failed"
            out["failure_reason"] = close_reason if closed else failed_reason(job, TARGET_LEAD)
            out["updated_at"] = max(float(out.get("updated_at") or 0), close_at or _record_time(job))
            return out, walked
        if jstatus == "waiting_user":
            wq = waiting_question_info(state, job_k)
            qtok = str(wq.get("token") or "") or str(saved_wq.get("token") or "")
            if qtok:
                nxt = _followup_job(state, job, ANSWER + qtok, seen)
                if nxt is not None:
                    cur_key = str(nxt.get("key") or (ANSWER + qtok))
                    continue
            if _steered_held_for_question(state, out):
                # Busy target turn paused on its own unrelated question before reading our steered ask:
                # keep queued until the held note is claimed by the next turn; never leak unrelated question headers.
                if walked and walked[-1] == job_k:
                    walked.pop()
                out["phase"] = "queued"
                out.pop("waiting_question", None)
                return out, walked
            closed, close_reason, close_at = _closed_question_info(state, qtok, job_k)
            if closed:
                out["phase"] = "failed"
                out["failure_reason"] = close_reason
                out["updated_at"] = max(float(out.get("updated_at") or 0), close_at or _record_time(job))
                return out, walked
            out["phase"] = "waiting_user"
            out["waiting_question"] = wq or saved_wq
            return out, walked
        return out, walked
    return out, walked


def target_web_fields(state_dir, entry: dict, resolve_live: bool = True) -> dict:
    """Additive web-chip fields for a ``kind='lead'`` handover target: ``turn_state``, ``state``, optional
    ``summary``, ``turn_job_id``, ``turn_job_key``, and ``anchor``. Returns ``{}`` when no downstream turn exists."""
    if not isinstance(entry, dict) or not entry.get("project_id"):
        return {}
    state = Path(state_dir) if state_dir else None
    item = dict(entry)
    if resolve_live and state is not None:
        cur_phase = _target_phase(item)
        if cur_phase not in ("done", "failed") or (
                cur_phase == "done" and not item.get("reply_preview") and not item.get("reply_summary")):
            item, walked = _walk_target_job(state, item)
            if not walked and not entry.get("reply_summary") and not entry.get("reply_preview") and not entry.get("job_id") and not _target_phase(entry):
                return {}
    turn_state = _target_phase(item)
    if turn_state not in TARGET_STATE_WORDS:
        return {}
    pid = str(item.get("project_id") or "")
    jid = int(item.get("job_id") or 0)
    jkey = str(item.get("job_key") or "")
    summary_text = str(item.get("reply_preview") or "") or reply_preview(str(item.get("reply_summary") or ""))
    out: dict = {
        "turn_state": turn_state,
        "state": TARGET_STATE_WORDS[turn_state],
        "anchor": target_anchor(pid, jid, jkey),
    }
    if summary_text:
        out["summary"] = summary_text
    if jid > 0:
        out["turn_job_id"] = jid
    if jkey:
        out["turn_job_key"] = jkey
    return out


def linked_lead_turns(state_dir, source_project_id: str, chat_id: str = "") -> dict[str, dict]:
    """Target project lead turns associated with ``source_project_id``'s ``butler-asks`` records:
    ``{target_lead_topic_id: {"project_id": pid, "job_keys": set[str]}}``.

    Strictly scoped to turns belonging to handovers initiated by ``source_project_id`` (its lead or member topics),
    never granting read access to unrelated projects or unrelated turns of a linked target lead.
    """
    if not state_dir or not source_project_id or not projects.enabled():
        return {}
    state = Path(state_dir)
    proj = projects.read_record(state, str(source_project_id), readonly=True) or {}
    if not proj:
        return {}
    pid = str(proj.get("id") or source_project_id)
    lead_topic = str(proj.get("lead_topic_id") or "")
    members = {str(t) for t in proj.get("threads") or () if isinstance(t, str)}
    try:
        paths = state_router.json_paths(state / FOLDER)
    except OSError:
        return {}
    linked: dict[str, dict] = {}
    for path in paths:
        rec = read_object(path)
        if not rec or str(rec.get("target") or TARGET_BUTLER) not in CROSS_TARGETS or str(rec.get("state") or "") != "sent":
            continue
        if chat_id and str(rec.get("chat_id") or "") not in ("", str(chat_id)):
            continue
        topic = str(rec.get("topic_id") or "")
        belongs = (str(rec.get("project_id") or "") == pid
                   or str(rec.get("member_project_id") or "") == pid
                   or (lead_topic and topic == lead_topic)
                   or (topic and topic in members))
        if not belongs:
            continue
        targets = [row for row in rec.get("target_projects") or () if isinstance(row, dict)]
        if not targets:
            anchor_job = str(rec.get("lifecycle_job") or "") or str(rec.get("butler_job") or "")
            if anchor_job:
                _, _, chain = handover_chain(state, anchor_job)
                targets = forwarded_projects_for_chain(state, [k for k, _ in chain])
        for tp in targets:
            target_pid = str(tp.get("project_id") or "")
            target_lead = str(tp.get("lead_topic_id") or "")
            if not target_pid or not target_lead or target_pid == pid:
                continue
            resolved, walked = _walk_target_job(state, tp)
            keys = set(walked)
            resolved_key = str(resolved.get("job_key") or "")
            if resolved_key:
                keys.add(resolved_key)
            # Once a steered supplement was requeued (or still held unread on an unrelated busy turn),
            # never retain the unrelated busy turn or walk backward into its private prior history.
            is_steered = bool(resolved.get("steered")) or bool(tp.get("steered"))
            if is_steered:
                if _steered_held_for_question(state, tp) or _steered_held_for_question(state, resolved):
                    orig_key = str(tp.get("job_key") or "")
                    if orig_key:
                        keys.discard(orig_key)
                    if resolved_key and (resolved_key == orig_key or _target_phase(resolved) == "queued"):
                        keys.discard(resolved_key)
            elif resolved_key:
                for ck, crecord in _lead_turn_chain(state, resolved_key):
                    keys.add(ck)
                    if ck.startswith(butler_opened.HANDED) or ck.startswith("requeue-") or _handoff_cross_ask(crecord):
                        break
            if not keys:
                continue
            slot = linked.setdefault(target_lead, {"project_id": target_pid, "job_keys": set()})
            slot["job_keys"].update(keys)
    return linked


def opened_topics_for_chain(state_dir, job_keys) -> list[dict]:
    """Topics successfully opened, forked or fed by any job in ``job_keys``, oldest first, deduplicated by topic_id."""
    state = Path(state_dir)
    seen, found = set(), []
    for k in reversed(list(job_keys)):
        for _, row in butler_opened.by_job(state, k):
            if not butler_opened.answered(row):
                continue
            tid = str(butler_opened.topic_of(row) or "")
            if not tid or tid in seen:
                continue
            seen.add(tid)
            data = (row.get("answer") or {}).get("data") or {}
            label = str(data.get("label") or "") or topic_label(state, tid) or tid[:8]
            title = str(row.get("title") or "")
            if not title:
                title = str(load_topic(state, tid).get("title") or "")
            found.append({"topic_id": tid, "label": label, "title": cut(title, 36), "kind": butler_opened.kind_of(row)})
    return found


def waiting_question_info(state_dir, job_key_str) -> dict:
    """Open question card metadata for ``job_key_str``: ``{token, headers}``, or ``{}`` when none."""
    if not state_dir or not job_key_str:
        return {}
    rows = [row for _, row in directory_store(Path(state_dir) / "questions").query(
        status=OPEN_QUESTIONS, where=lambda item: item.get("job_key") == job_key_str)]
    if not rows:
        return {}
    latest = max(rows, key=lambda item: float(item.get("created_at") or 0))
    headers = []
    for q in latest.get("questions") or ():
        if not isinstance(q, dict):
            continue
        raw_head = str(q.get("header") or "").strip()
        if not raw_head:
            raw_head = str(q.get("question") or "").strip()
        head = cut(" ".join(raw_head.split()), 36)
        if head and head not in headers:
            headers.append(head)
    return {"token": str(latest.get("token") or ""), "headers": headers[:3]}


def format_opened_topics(topics: list[dict]) -> str:
    """Short human-readable summary of opened/fed topics: '已开 T14「标题」；已转给 T15'."""
    parts = []
    for item in topics or ():
        label = str(item.get("label") or "")
        title = str(item.get("title") or "")
        named = f"{label}「{title}」" if label and title else label or title
        if not named:
            continue
        verb = "已转给" if item.get("kind") == butler_opened.SEND else "已开"
        parts.append(f"{verb} {named}")
    return "；".join(parts)


def update_lifecycle(state: Path, ask_key: str, topic: str, *, lifecycle: str, job_key_str: str, now: float,
                     receipt_line: str = "", detail: dict | None = None, answer_line: str = "",
                     target: str = TARGET_BUTLER) -> bool:
    """Persist lifecycle state and status receipt onto ``butler-asks/<ask_key>.json`` via ``read_for_write``.
    ``detail`` may carry ``opened_topics``, ``waiting_question`` and ``failure_reason``.
    Returns True if this transition added a new receipt (not already recorded for ``(lifecycle, job_key_str)``)."""
    if not ask_key:
        return False
    info = detail if isinstance(detail, dict) else {}
    opened_topics = info.get("opened_topics")
    target_projects = info.get("target_projects")
    butler_reply = str(info.get("butler_reply") or "")
    waiting_question = info.get("waiting_question")
    failure_reason = str(info.get("failure_reason") or "")
    path = ask_record_path(state, ask_key, target)
    changed = False
    with resource_lock("butler-ask", str(path)):
        if not state_router.exists(path):
            return False
        mine = read_for_write(path)
        if not mine or mine.get("topic_id") != topic:
            return False
        prev_lc = str(mine.get("lifecycle") or "")
        saved_tp = mine.get("target_projects")
        has_targets = bool(saved_tp) or bool(target_projects)
        if prev_lc == "done" and lifecycle != "done":
            return False
        already_terminal = (
            (prev_lc == "done" and lifecycle == "done" and (has_targets or mine.get("answered_line") == answer_line))
            or (prev_lc == "failed" and lifecycle == "failed")
        )
        receipts = [row for row in mine.get("status_receipts") or () if isinstance(row, dict)]
        if already_terminal:
            updated = dict(mine)
            if opened_topics:
                merged = list(mine.get("opened_topics") or ())
                seen = {str(x.get("topic_id") or "") for x in merged if isinstance(x, dict)}
                for item in opened_topics:
                    tid = str(item.get("topic_id") or "")
                    if tid and tid not in seen:
                        seen.add(tid)
                        merged.append(item)
                updated["opened_topics"] = merged
            if target_projects:
                updated["target_projects"] = _merge_targets(mine.get("target_projects"), target_projects)
            if butler_reply and not mine.get("butler_reply"):
                updated["butler_reply"] = butler_reply
            if updated != mine:
                write_json(path, updated, ensure_ascii=False, indent=2)
            return False
        duplicate = any(
            (row.get("lifecycle") == lifecycle and row.get("job") == job_key_str and row.get("line") == receipt_line)
            or (has_targets and lifecycle == "running" and row.get("lifecycle") == "running"
                and "转给专项" in str(row.get("line") or ""))
            for row in receipts
        )
        if receipt_line and not duplicate:
            receipts.append({"at": now, "lifecycle": lifecycle, "job": job_key_str, "line": receipt_line})
            receipts = receipts[-STATUS_RECEIPTS_KEPT:]
            changed = True
        updated = {**mine, "lifecycle": lifecycle, "lifecycle_at": now, "lifecycle_job": job_key_str,
                   "status_receipts": receipts}
        if opened_topics:
            merged = list(mine.get("opened_topics") or ())
            seen = {str(x.get("topic_id") or "") for x in merged if isinstance(x, dict)}
            for item in opened_topics:
                tid = str(item.get("topic_id") or "")
                if tid and tid not in seen:
                    seen.add(tid)
                    merged.append(item)
            updated["opened_topics"] = merged
        if target_projects:
            updated["target_projects"] = _merge_targets(mine.get("target_projects"), target_projects)
        if butler_reply:
            updated["butler_reply"] = butler_reply
        if lifecycle == "waiting_user":
            if waiting_question:
                updated["waiting_question"] = waiting_question
        else:
            updated.pop("waiting_question", None)
        if failure_reason:
            updated["failure_reason"] = cut(failure_reason, 160)
        elif lifecycle == "done":
            updated.pop("failure_reason", None)
        if answer_line:
            if mine.get("answered_by") != job_key_str or mine.get("answered_line") != answer_line:
                changed = True
            updated["answered_at"] = now
            updated["answered_line"] = answer_line
            updated["answered_by"] = job_key_str
        write_json(path, updated, ensure_ascii=False, indent=2)
    return changed


CLOSED_QUESTIONS = frozenset({"cancelled", "superseded", "set_aside"})


class HandoverList(list):
    """Recent handovers shown to a project lead, carrying ``more`` when additional items were omitted."""
    more = 0


def _record_time(record: dict) -> float:
    for field in ("stale_closed_at", "interrupted_at", "cancelled_at", "updated_at", "finished_at"):
        raw = record.get(field)
        if isinstance(raw, (int, float)) and raw > 0:
            return float(raw)
        parsed = epoch_seconds(raw)
        if parsed is not None and parsed > 0:
            return parsed
    return 0.0


def failed_reason(job: dict, target: str = TARGET_BUTLER) -> str:
    """Plain Chinese failure reason for a terminal or unresumed job without exposing internal task-card status_message."""
    if job.get("stale_closed_at"):
        return "长时间未处理，已自动关闭"
    jstatus = str(job.get("status") or "")
    if jstatus == "cancelled":
        return "已取消"
    if jstatus == "interrupted":
        return "中途停住了"
    return "负责人那边这件事没做完" if target == TARGET_LEAD else "管家那边这件事没做完"


def _followup_job(state: Path, current_job: dict, key: str, seen: set[str]) -> dict | None:
    """Return the follow-up job record ``key`` points to when it exists in the same topic/chat and is not in ``seen``."""
    ref = str(key or "").strip()
    if not ref or ref in seen:
        return None
    nxt = find_job_record(state, ref)
    if not nxt:
        return None
    nxt_key = str(nxt.get("key") or ref)
    if nxt_key in seen:
        return None
    cur_topic, nxt_topic = str(current_job.get("topic_id") or ""), str(nxt.get("topic_id") or "")
    cur_chat, nxt_chat = str(current_job.get("chat_id") or ""), str(nxt.get("chat_id") or "")
    if (cur_topic and nxt_topic and nxt_topic != cur_topic) or (cur_chat and nxt_chat and nxt_chat != cur_chat):
        return None
    return nxt


def _question_close_reason(qrec: dict) -> str:
    qstatus = str(qrec.get("status") or "")
    if qstatus == "superseded":
        return "确认问题已被后续问题收起"
    if qstatus == "set_aside":
        return "用户已选择暂不处理"
    if str(qrec.get("cancel_reason") or "").strip() == "stale":
        return "长时间未回答已关闭"
    return "确认问题已关闭"


def _closed_question_info(state: Path, token: str, job_key_str: str) -> tuple[bool, str, float]:
    """Return ``(closed, reason, closed_at)`` when the question card(s) of a waiting turn are closed/superseded."""
    if token and "/" not in token and not token.startswith("."):
        qpath = state / "questions" / f"{token}.json"
        if state_router.exists(qpath):
            qrec = read_object(qpath)
            qstatus = str(qrec.get("status") or "")
            if qstatus in CLOSED_QUESTIONS:
                return True, _question_close_reason(qrec), _record_time(qrec)
            return False, "", 0.0
    if not job_key_str:
        return False, "", 0.0
    rows = [row for _, row in directory_store(state / "questions").query(
        where=lambda item: item.get("job_key") == job_key_str)]
    if not rows:
        return False, "", 0.0
    if any(str(row.get("status") or "pending") in OPEN_QUESTIONS | {"answered"} for row in rows):
        return False, "", 0.0
    latest = max(rows, key=lambda item: (_record_time(item), float(item.get("created_at") or 0)))
    return True, _question_close_reason(latest), _record_time(latest)


def live_lifecycle(state_dir, record: dict, with_opened: bool = True) -> tuple[str, dict]:
    """Derive current live lifecycle ``(phase, detail)`` of a ``butler-asks`` record without writing anything:
    ``phase`` is one of ``queued``, ``running``, ``waiting_user``, ``done``, ``failed``; ``detail`` carries
    ``headers`` (when waiting_user), ``opened`` (list of opened topic dicts), ``reason`` (when failed), and
    optional ``closed_at`` / ``terminal_job`` when an in-flight waiting turn ended without a final sync.
    ``with_opened=False``: the phase alone matters (live_receipt, on every web sync look), so a finished turn's
    opened topics are not walked out of main-thread/opened/ and ``opened`` stays what the record saved."""
    state = Path(state_dir)
    if str(record.get("state") or "") != "sent":
        reason = str(record.get("failure_reason") or "")
        if not reason:
            reason = str(record.get("state") or "未送达")
        return "failed", {"reason": reason}
    saved = str(record.get("lifecycle") or "")
    target = str(record.get("target") or TARGET_BUTLER)
    opened = [row for row in record.get("opened_topics") or () if isinstance(row, dict)]
    saved_targets = [row for row in record.get("target_projects") or () if isinstance(row, dict)]
    if saved == "done" or record.get("answered_line"):
        targets = saved_targets
        if with_opened and (not opened or not targets) and record.get("lifecycle_job"):
            _, _, chain = handover_chain(state, record.get("lifecycle_job"))
            keys = [k for k, _ in chain]
            if not opened:
                opened = opened_topics_for_chain(state, keys)
            if not targets and target == TARGET_BUTLER:
                targets = [_walk_target_job(state, tp)[0] for tp in forwarded_projects_for_chain(state, keys)]
        return "done", {"opened": opened, **({"targets": targets} if targets else {})}
    if saved == "failed":
        return "failed", {"reason": str(record.get("failure_reason") or "未完成"), "opened": opened,
                          **({"targets": saved_targets} if saved_targets else {})}
    if saved_targets and not _butler_still_active(state, record):
        fb_job = str(record.get("lifecycle_job") or "")
        if not fb_job:
            fb_job = str(record.get("butler_job") or "")
        fb_at = float(record.get("lifecycle_at") or 0)
        if not fb_at:
            fb_at = float(record.get("at") or 0)
        return _aggregate_targets_lifecycle(state, saved_targets, opened, fallback_job=fb_job, fallback_at=fb_at)
    saved_wq = record.get("waiting_question") if isinstance(record.get("waiting_question"), dict) else {}
    saved_job = str(record.get("lifecycle_job") or "")
    cur_key = str(record.get("butler_job") or "") if saved_targets else (saved_job if saved_job else str(record.get("butler_job") or ""))
    seen: set[str] = set()
    walked: list[str] = []
    for _ in range(HANDOVER_HOPS):
        if cur_key in seen:
            break
        if cur_key:
            seen.add(cur_key)
        job = find_job_record(state, cur_key) if cur_key else None
        if not job:
            if saved_targets:
                return _aggregate_targets_lifecycle(state, saved_targets, opened, fallback_job=cur_key)
            if saved == "waiting_user" and len(seen) <= 1:
                token = str(saved_wq.get("token") or "")
                if token and (ANSWER + token) not in seen and find_job_record(state, ANSWER + token):
                    cur_key = ANSWER + token
                    continue
                closed, close_reason, close_at = _closed_question_info(state, token, cur_key)
                if closed:
                    return "failed", {"reason": close_reason, "opened": opened,
                                      "closed_at": close_at, "terminal_job": cur_key}
                return "waiting_user", {"headers": list(saved_wq.get("headers") or ()),
                                        "token": token, "opened": opened,
                                        **({"targets": saved_targets} if saved_targets else {})}
            return "queued", {"opened": opened, **({"targets": saved_targets} if saved_targets else {})}
        job_k = str(job.get("key") or cur_key)
        seen.add(job_k)
        walked.append(job_k)
        jstatus = str(job.get("status") or "")
        if jstatus == "queued":
            return "queued", {"opened": opened, **({"targets": saved_targets} if saved_targets else {})}
        if jstatus in ("running", "cancel_requested"):
            return "running", {"opened": opened, **({"targets": saved_targets} if saved_targets else {})}
        if jstatus == "done":
            if saved_targets:
                return _aggregate_targets_lifecycle(state, saved_targets, opened, fallback_job=job_k, fallback_at=_record_time(job))
            if not with_opened:
                return "done", {"opened": opened, "closed_at": _record_time(job), "terminal_job": job_k}
            _, _, chain = handover_chain(state, job_k)
            keys = list(dict.fromkeys([*(k for k, _ in chain), *reversed(walked)]))
            discovered_targets = forwarded_projects_for_chain(state, keys) if target == TARGET_BUTLER else []
            if discovered_targets:
                return _aggregate_targets_lifecycle(state, discovered_targets, opened_topics_for_chain(state, keys) or opened,
                                                    fallback_job=job_k, fallback_at=_record_time(job))
            return "done", {"opened": opened_topics_for_chain(state, keys) or opened,
                            "closed_at": _record_time(job), "terminal_job": job_k}
        if jstatus in FAILED_STATUSES:
            retried_by = str(job.get("retried_by") or "")
            nxt = _followup_job(state, job, retried_by, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or retried_by)
                continue
            if retry_pending(job, include_queued=True) or retry_queued(job):
                return "queued", {"opened": opened}
            return "failed", {"reason": failed_reason(job, target), "opened": opened,
                              "closed_at": _record_time(job), "terminal_job": job_k}
        if jstatus == "continued":
            # Follow any valid resumed_by job before checking whether the prior turn's question card closed:
            # a direct user reply transitions the prior turn to continued and may close/fold its card while
            # the new turn continues handling the handover.
            resumed = str(job.get("resumed_by") or "").strip()
            nxt = _followup_job(state, job, resumed, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or resumed)
                continue
            if resumed.startswith(ANSWER) and resumed not in seen:
                token = resumed.removeprefix(ANSWER)
                qpath = (state / "questions" / f"{token}.json"
                         if token and "/" not in token and not token.startswith(".") else None)
                if qpath is not None and state_router.exists(qpath) and read_object(qpath).get("status") == "answered":
                    return "queued", {"opened": opened}
            token = str(saved_wq.get("token") or "") if job_k == saved_job else ""
            closed, close_reason, close_at = _closed_question_info(state, token, job_k)
            return "failed", {"reason": close_reason if closed else failed_reason(job, target),
                              "opened": opened, "closed_at": close_at or _record_time(job),
                              "terminal_job": job_k}
        if jstatus == "waiting_user":
            wq = waiting_question_info(state, job_k)
            token = str(wq.get("token") or "")
            if not token and job_k == saved_job:
                token = str(saved_wq.get("token") or "")
            if token:
                nxt = _followup_job(state, job, ANSWER + token, seen)
                if nxt is not None:
                    cur_key = str(nxt.get("key") or (ANSWER + token))
                    continue
            closed, close_reason, close_at = _closed_question_info(state, token, job_k)
            if closed:
                return "failed", {"reason": close_reason, "opened": opened,
                                  "closed_at": close_at or _record_time(job), "terminal_job": job_k}
            headers = list(wq.get("headers") or ())
            if not headers and job_k == saved_job:
                headers = list(saved_wq.get("headers") or ())
            return "waiting_user", {"headers": headers, "token": token, "opened": opened}
        return "queued", {"opened": opened}
    return "queued", {"opened": opened}


def _lead_inbox_job(state: Path, record: dict) -> str:
    """Job key of the project lead turn that took a ``member_ask`` inbox receipt; '' while still queued."""
    pid = str(record.get("project_id") or "")
    rid = str(record.get("receipt_id") or "")
    if not pid or not rid or "/" in pid or "/" in rid or rid.startswith("."):
        return ""
    inbox_file = projects.folder(state) / pid / "inbox" / f"{rid}.json"
    if not state_router.exists(inbox_file):
        return ""
    return str(read_object(inbox_file).get("taken_by") or "")


def live_receipt(state_dir, record: dict, now: float | None = None, *,
                 done_jobs: set | None = None) -> tuple[float, str, str] | None:
    """Live in-flight ``(at, line, phase)`` for a recent handover still queued or running; None once settled
    or for legacy records without lifecycle tracking whose backing job is no longer active.
    Called for every record on every web sync look: it walks only the record's own job chain (never
    main-thread/opened/). ``done_jobs``: the caller's set of start jobs whose chain already ended done (a done
    turn stays done), filled here and skipped without a read the next time."""
    if not state_dir or not isinstance(record, dict) or str(record.get("state") or "") != "sent":
        return None
    saved = str(record.get("lifecycle") or "")
    if saved in ("done", "failed", "skipped") or record.get("answered_line"):
        return None
    now = time.time() if now is None else now
    at = 0.0
    for field in ("lifecycle_at", "sent_at", "at"):
        raw = record.get(field)
        if isinstance(raw, (int, float)) and raw > 0:
            at = float(raw)
            break
    if at <= 0 or now - at > SAME_DAYS * 86400:
        return None
    state = Path(state_dir)
    target = str(record.get("target") or TARGET_BUTLER)
    topic = str(record.get("topic_id") or "")
    chat = str(record.get("chat_id") or "")
    ask_text = cut(" ".join(str(record.get("ask") or "").split()), 80) or "转交事项"
    if target == TARGET_LEAD and not record.get("target_projects"):  # Taken on to another lead: as the butler's below.
        if saved not in ("queued", "running", "waiting_user"):
            return None
        lead_job = str(record.get("lifecycle_job") or "") or _lead_inbox_job(state, record)
        if lead_job and done_jobs is not None and lead_job in done_jobs:
            return None
        if lead_job:
            phase, _ = live_lifecycle(state, {**record, "lifecycle_job": lead_job}, with_opened=False)
            if phase == "done" and done_jobs is not None:
                done_jobs.add(lead_job)
        elif saved == "queued":
            pid = str(record.get("project_id") or "")
            rid = str(record.get("receipt_id") or "")
            inbox_ok = bool(pid and rid and state_router.exists(projects.folder(state) / pid / "inbox" / f"{rid}.json"))
            phase = "queued" if inbox_ok else ""
        else:
            phase = ""
        if phase not in ("queued", "running"):
            return None
        pname = cut(" ".join(str(record.get("project_name") or "").split()), projects.NAME_CHARS) or "专项"
        label = asker_label(state, topic, chat)
        line = (LEAD_RUNNING_LINE.format(project_name=pname, label=label, ask=ask_text) if phase == "running"
                else LEAD_QUEUED_LINE.format(project_name=pname, ask=ask_text))
        return at, line, phase
    # Butler target: avoid turning old pre-lifecycle records with missing/purged jobs into phantom queued lines.
    has_targets = bool(record.get("target_projects"))
    cur_key = str(record.get("lifecycle_job") or "") or str(record.get("butler_job") or "")
    if not has_targets and cur_key and done_jobs is not None and cur_key in done_jobs:
        return None
    if not saved and not has_targets and not (cur_key and find_job_record(state, cur_key)):
        return None
    phase, detail = live_lifecycle(state, record, with_opened=False)
    if phase == "done" and cur_key and done_jobs is not None and not has_targets:
        done_jobs.add(cur_key)
    if phase == "queued" and not has_targets and cur_key and find_job_record(state, cur_key) is None and now - at > 3600:
        return None
    if phase not in ("queued", "running"):
        return None
    if has_targets:
        if any(isinstance(row, dict) and row.get("lifecycle") == "running"
               for row in record.get("status_receipts") or ()):
            return None
        targets = detail.get("targets")
        if not targets:
            targets = record.get("target_projects") or ()
        names = "、".join(str(tp.get("project_name") or "专项") for tp in targets if isinstance(tp, dict)) or "目标专项"
        label = asker_label(state, topic, chat)
        if target == TARGET_PEER:  # Its first line, saved as the turn was queued, says queued: a line of its own once it runs.
            return (at, PEER_RUNNING_LINE.format(targets=names, label=label), phase) if phase == "running" else None
        return at, forwarded_line(record, names, label), "running"
    label = asker_label(state, topic, chat)
    line = (BUTLER_RUNNING_LINE.format(label=label, ask=ask_text) if phase == "running"
            else BUTLER_QUEUED_LINE.format(ask=ask_text))
    return at, line, phase


def project_handovers(state_dir, project_record: dict, now: float | None = None, limit: int = 6) -> HandoverList:
    """Active (queued / running / waiting_user) and recent (within 24h) butler handovers belonging to ``project_record``
    (originated by its lead or any of its member topics), newest first, for surfacing in the project lead's state pack."""
    if not state_dir or not isinstance(project_record, dict) or not enabled():
        return HandoverList()
    state = Path(state_dir)
    pid = str(project_record.get("id") or "")
    lead_topic = str(project_record.get("lead_topic_id") or "")
    members = {str(t) for t in project_record.get("threads") or () if isinstance(t, str)}
    if not pid:
        return HandoverList()
    now = time.time() if now is None else now
    try:
        paths = state_router.json_paths(state / FOLDER)
    except OSError:
        return HandoverList()
    found = []
    for path in paths:
        rec = read_object(path)
        if not rec or str(rec.get("target") or TARGET_BUTLER) not in CROSS_TARGETS:
            continue
        if str(rec.get("state") or "") != "sent":
            continue
        topic = str(rec.get("topic_id") or "")
        belongs = (str(rec.get("project_id") or "") == pid
                   or str(rec.get("member_project_id") or "") == pid
                   or (lead_topic and topic == lead_topic)
                   or (topic and topic in members))
        if not belongs:
            continue
        at = float(rec.get("at") or 0)
        if now - at > SAME_DAYS * 86400:
            continue
        phase, detail = live_lifecycle(state, rec)
        updated = float(rec.get("lifecycle_at") or 0)
        if not updated:
            updated = float(rec.get("answered_at") or 0)
        if not updated:
            updated = at
        closed_at = float(detail.get("closed_at") or 0)
        if closed_at > updated:
            updated = closed_at
        if phase in ("done", "failed") and now - updated > HANDOVER_RECENT_SECONDS:
            continue
        source = "负责人" if rec.get("from_lead") or topic == lead_topic else (topic_label(state, topic) or topic[:8])
        targets = detail.get("targets") if isinstance(detail.get("targets"), list) else (
            [row for row in rec.get("target_projects") or () if isinstance(row, dict)]
        )
        found.append({
            "at": at, "updated_at": updated, "source": source, "topic_id": topic,
            "ask": cut(str(rec.get("ask") or ""), 60), "phase": phase, "detail": detail,
            "back": bool(rec.get("back")), "targets": targets, "peer": rec.get("target") == TARGET_PEER,
            "butler_reply": str(rec.get("butler_reply") or ""),
            "answered_line": str(rec.get("answered_line") or ""),
        })
    found.sort(key=lambda row: (0 if row["phase"] in ("waiting_user", "running", "queued") else 1, -row["updated_at"]))
    shown = HandoverList(found[:limit])
    shown.more = max(0, len(found) - len(shown))
    return shown


def send_topic_receipt(gateway, state: Path, job, ctx, topic: str, chat: str, line: str, voice_key: str,
                       *, from_lead: bool = False, internal: bool = False) -> None:
    """Deliver a one-line status or answer receipt to ``topic``'s Feishu thread without writing history or inbox."""
    if internal:
        return  # A lead-to-lead consultation keeps its exchange on the web page and in the source project's inbox.
    root, same_chat = reply_root(state, topic, chat)
    if not same_chat or not root:
        return
    jctx = context_for_job(ctx, job) if job is not None else ctx
    send_kwargs = {"voice": gateway.voice, "reply_to_message_id": root}
    if from_lead:
        def on_sent(message):
            remember_topic_message(state, topic, chat, message)
            route_message(state, chat, message, topic, holder=topic)
        send_kwargs["on_sent"] = on_sent
    gateway.messenger.send_message(jctx.profile, chat, line, voice_key, **send_kwargs)


def reconcile_waiting(gateway, ctx, *, target_job: str = "", kinds: tuple = ()) -> int:
    """Settle recent ``butler-asks`` records still saved as ``waiting_user`` whose live chain has ended: silently
    persist ``done`` when a follow-up turn finished it, or persist ``failed`` and post one closing receipt to the
    asking topic when the turn was cancelled, interrupted, failed, or its question card closed without a follow-up."""
    if getattr(gateway.runtime, "in_runner", False) or not projects.enabled():
        return 0
    state = Path(ctx.state_dir)
    try:
        paths = state_router.json_paths(state / FOLDER)
    except OSError:
        return 0
    settled = 0
    now = time.time()
    cutoff = now - SAME_DAYS * 86400
    for path in paths:
        if not target_job:
            try:
                if state_router.mtime(path) < cutoff:
                    continue
            except OSError:
                continue
        try:
            rec = read_for_write(path)
        except Unreadable:
            continue
        if rec.get("state") == "sending" and rec.get("target") == TARGET_PEER:
            # 负责人直连 left between its record and its turn (the Bridge stopped there): ``sent`` once the turn is queued,
            # settled below as any; gone when it never was, and a member topic's hand-back waiting on it ends.
            outcome, rec = peer_sent(state, path, now=now)
            if (outcome == "expired" and isinstance(rec.get("hand_back"), dict) and rec["hand_back"].get("linked") is not False
                    and getattr(gateway, "collab", None) is not None):
                for tp in rec.get("target_projects") or ():
                    gateway.collab.handover_settled(ctx, str(rec.get("chat_id") or ""), handover=str(rec.get("job_key") or ""),
                                                    helper=str(tp.get("lead_topic_id") or ""), reason="没有提交给对方")
            if outcome == "expired":
                gateway.runtime.log(f"peer send left sending removed ask={str(rec.get('job_key') or '')[-16:]}")
        if not rec or str(rec.get("state") or "") != "sent":
            continue
        saved_lc = str(rec.get("lifecycle") or "")
        has_targets = bool(rec.get("target_projects"))
        if saved_lc != "waiting_user" and not (saved_lc == "running" and has_targets):
            continue
        if not target_job:
            rec_at = max(float(rec.get("lifecycle_at") or 0), float(rec.get("at") or 0))
            if rec_at and rec_at < cutoff:
                continue
        rec_target = str(rec.get("target") or TARGET_BUTLER)
        if kinds and rec_target not in kinds:
            continue
        lifecycle_job = str(rec.get("lifecycle_job") or "")
        phase, detail = live_lifecycle(state, rec)
        if phase not in ("done", "failed"):
            continue
        terminal_job = str(detail.get("terminal_job") or lifecycle_job)
        target_keys: set[str] = set()
        for src_list in (rec.get("target_projects") or (), detail.get("targets") or ()):
            for tp in src_list:
                if not isinstance(tp, dict):
                    continue
                if tp.get("job_key"):
                    target_keys.add(str(tp["job_key"]))
                _, walked_tp = _walk_target_job(state, tp)
                target_keys.update(walked_tp)
        if target_job and target_job not in ({lifecycle_job, terminal_job, str(rec.get("butler_job") or "")} | target_keys):
            continue
        ask_key = str(rec.get("job_key") or "")
        topic = str(rec.get("topic_id") or "")
        chat = str(rec.get("chat_id") or "")
        if not ask_key or not topic or not chat:
            continue
        if phase == "done":
            targets = detail.get("targets") or ()
            if targets:
                hydrated = _hydrate_done_targets(gateway, state, list(targets))
                for tp in hydrated:
                    if not isinstance(tp, dict):
                        continue
                    if _target_phase(tp) == "done" and rec.get("back"):
                        tjob = find_job_record(state, str(tp.get("job_key") or "")) or {}
                        _deliver_back(gateway, ctx, path, rec, tp, full_reply=_authorized_reply_text(gateway, tjob))
                    elif _target_phase(tp) == "failed" and rec.get("back"):
                        _deliver_back(gateway, ctx, path, rec, tp, failure_text=str(tp.get("failure_reason") or "未完成"))
                label = asker_label(state, topic, chat)
                line = _format_targets_done_line(label, hydrated)
                changed = update_lifecycle(
                    state, ask_key, topic, lifecycle="done", job_key_str=terminal_job, now=now,
                    receipt_line=line, detail={"opened_topics": detail.get("opened"), "target_projects": hydrated},
                    answer_line=line, target=rec_target,
                )
                if changed:
                    notify_web(gateway, topic)
                    if rec.get("target") == TARGET_PEER and rec.get("back") and rec.get("owner_present") is False:
                        continue  # The web receipt stays; the private chat gets none for an internal consultation.
                    send_topic_receipt(gateway, state, None, ctx, topic, chat, line,
                                       gateway.voice.key("butler-answered", ask_key),
                                       from_lead=is_lead_topic(state, topic, chat))
                    settled += 1
                continue
            update_lifecycle(
                state, ask_key, topic, lifecycle="done", job_key_str=terminal_job, now=now,
                detail={"opened_topics": detail.get("opened")}, target=rec_target,
            )
            notify_web(gateway, topic)
            settled += 1
            continue
        targets = detail.get("targets") or ()
        if rec.get("back") and targets:
            for tp in targets:
                if isinstance(tp, dict) and _target_phase(tp) == "failed":
                    _deliver_back(gateway, ctx, path, rec, tp, failure_text=str(tp.get("failure_reason") or "未完成"))
        elif rec.get("back") and rec.get("from_lead"):
            _deliver_cross_project_reply(
                gateway, state, path, rec,
                {"project_id": "", "project_name": "管家", "lead_topic_id": "", "job_key": terminal_job},
                failure_text=cut(" ".join(str(detail.get("reason") or "已关闭").split()), 120) or "已关闭",
            )
        label = asker_label(state, topic, chat)
        reason = cut(" ".join(str(detail.get("reason") or "已关闭").split()), 120) or "已关闭"
        if rec_target == TARGET_LEAD:
            pname = cut(" ".join(str(rec.get("project_name") or "").split()), projects.NAME_CHARS) or "专项"
            line = LEAD_FAILED_LINE.format(project_name=pname, label=label, text=reason)
            voice_key = gateway.voice.key("lead-ask-closed", ask_key)
            from_lead = False
        elif targets and len(targets) == 1 and isinstance(targets[0], dict):
            tname = str(targets[0].get("project_name") or "目标专项")
            line = TARGET_FAILED_LINE.format(target_name=tname, label=label,
                                             text=str(targets[0].get("failure_reason") or reason))
            voice_key = gateway.voice.key("butler-failed", ask_key)
            from_lead = is_lead_topic(state, topic, chat)
        else:
            line = FAILED_LINE.format(label=label, text=reason)
            voice_key = gateway.voice.key("butler-failed", ask_key)
            from_lead = is_lead_topic(state, topic, chat)
        changed = update_lifecycle(
            state, ask_key, topic, lifecycle="failed", job_key_str=terminal_job, now=now,
            receipt_line=line, detail={"opened_topics": detail.get("opened"), "failure_reason": reason,
                                       **({"target_projects": targets} if targets else {})},
            target=rec_target,
        )
        if changed:
            notify_web(gateway, topic)
            if rec.get("target") == TARGET_PEER and rec.get("back") and rec.get("owner_present") is False:
                continue  # The web receipt stays; the private chat gets none for an internal consultation.
            send_topic_receipt(gateway, state, None, ctx, topic, chat, line, voice_key, from_lead=from_lead)
            settled += 1
    return settled


def _aggregate_targets_lifecycle(state: Path, targets: list[dict], opened: list[dict], *,
                                 fallback_job: str = "", fallback_at: float = 0.0) -> tuple[str, dict]:
    """Derive combined lifecycle phase across all ``project_send`` target lead turns."""
    resolved = [_walk_target_job(state, tp)[0] for tp in targets if isinstance(tp, dict)]
    if not resolved:
        return "done", {"opened": opened, "closed_at": fallback_at, "terminal_job": fallback_job}
    phases = [_target_phase(tp) or "queued" for tp in resolved]
    if any(st in ("queued", "running") for st in phases):
        return "running", {"opened": opened, "targets": resolved}
    waiting = [tp for tp in resolved if _target_phase(tp) == "waiting_user"]
    if waiting:
        wq = waiting[0].get("waiting_question") if isinstance(waiting[0].get("waiting_question"), dict) else {}
        return "waiting_user", {
            "headers": list(wq.get("headers") or ()),
            "token": str(wq.get("token") or ""),
            "opened": opened,
            "targets": resolved,
        }
    times = []
    for tp in resolved:
        stamp_at = tp.get("updated_at")
        if not stamp_at:
            stamp_at = tp.get("replied_at")
        times.append(float(stamp_at or 0))
    latest_at = max(times, default=fallback_at)
    terminal_job = str(resolved[-1].get("job_key") or fallback_job)
    if any(st == "done" for st in phases):
        return "done", {"opened": opened, "targets": resolved, "closed_at": latest_at, "terminal_job": terminal_job}
    reasons = [f"「{tp.get('project_name') or '专项'}」{tp.get('failure_reason') or '未完成'}"
               for tp in resolved if _target_phase(tp) == "failed"]
    return "failed", {"reason": "；".join(reasons) or "对端负责人那边这件事没做完", "opened": opened,
                      "targets": resolved, "closed_at": latest_at, "terminal_job": terminal_job}


def peer_records(state_dir) -> list:
    """The ``butler-asks`` records of 负责人直连 (``target`` peer), as saved."""
    try:
        paths = state_router.json_paths(Path(state_dir) / FOLDER)
    except OSError:
        return []
    return [record for record in map(read_object, paths) if record.get("target") == TARGET_PEER]


def peer_sent(state_dir, path: Path, now: float | None = None) -> tuple[str, dict]:
    """A 负责人直连 record (app/project/project_peers.py) as its other lead's turn now stands: ``sent`` once that turn, the
    record's ``message_id``, is queued (a record still ``sending`` becomes ``sent`` here, its first receipt with it, once:
    by the call that queued it, or after a restart by reconcile_waiting), ``expired`` for one left ``sending`` with no
    such turn SENDING_SECONDS on (removed: nothing reached the other lead), '' while it may still be queued. With the
    record as it was read."""
    now = time.time() if now is None else now
    state = Path(state_dir)
    with resource_lock("butler-ask", str(path)):
        mine = read_for_write(path) if state_router.exists(path) else {}
        if mine.get("state") != "sending":
            return ("sent" if mine.get("state") == "sent" else ""), mine
        mid = str(mine.get("message_id") or "")
        if not mid or find_job_record(state, mid) is None:
            if now - float(mine.get("at") or 0) < SENDING_SECONDS:
                return "", mine
            state_router.unlink(path)
            return "expired", mine
        targets = [tp for tp in mine.get("target_projects") or () if isinstance(tp, dict)]
        names = "、".join(str(tp.get("project_name") or "专项") for tp in targets) or "目标专项"
        line = forwarded_line(mine, names, asker_label(state, str(mine.get("topic_id") or ""), str(mine.get("chat_id") or "")))
        sent = {**mine, "state": "sent", "sent_at": now, "lifecycle": "running", "lifecycle_at": now, "lifecycle_job": mid,
                "status_receipts": [{"at": now, "lifecycle": "queued", "job": mid, "line": line}]}
        write_json(path, sent, ensure_ascii=False, indent=2)
        return "sent", sent


def forwarded_line(record: dict, names: str, label: str, text: str = "") -> str:
    """The running line of ``record``'s ask forwarded to the lead(s) ``names``: straight from a lead (``TARGET_PEER``), or
    by the butler, with what its turn answered (``text``) when it said something."""
    if record.get("target") == TARGET_PEER:
        return (PEER_BACK_PLAIN if record.get("back") else PEER_PLAIN).format(targets=names, label=label)
    if text:
        return (FORWARDED_BACK_LINE if record.get("back") else FORWARDED_LINE).format(
            targets=names, label=label, text=receipt_text(text, 160))
    return (FORWARDED_BACK_PLAIN if record.get("back") else FORWARDED_PLAIN).format(targets=names, label=label)


def _format_targets_done_line(label: str, targets) -> str:
    """Format the closing receipt line once downstream ``project_send`` target lead turn(s) have settled."""
    rows = [tp for tp in targets or () if isinstance(tp, dict)]
    done_rows = [tp for tp in rows if _target_phase(tp) == "done"]
    if len(rows) == 1 and done_rows:
        tp = done_rows[0]
        tname = str(tp.get("project_name") or "专项")
        jid = int(tp.get("job_id") or 0)
        job_tag = f"，#{jid}" if jid > 0 else ""
        body = str(tp.get("reply_summary") or "").strip() or "已回复"
        return TARGET_ANSWERED_LINE.format(target_name=tname, label=label, job_tag=job_tag, text=receipt_text(body))
    parts = []
    for tp in rows:
        tname = str(tp.get("project_name") or "专项")
        if _target_phase(tp) == "done":
            jid = int(tp.get("job_id") or 0)
            tag = f" #{jid}" if jid > 0 else ""
            body = cut(" ".join(str(tp.get("reply_summary") or "已回复").split()), 100)
            parts.append(f"专项「{tname}」已回复{tag}：{body}")
        else:
            reason = str(tp.get("failure_reason") or "未完成")
            parts.append(f"专项「{tname}」未完成：{reason}")
    return ANSWERED_LINE.format(label=label, text=receipt_text("；".join(parts) or "已处理"))


def _authorized_reply_text(gateway, tjob: dict) -> str:
    """Authorized reply text for ``tjob`` (Rule 5): empty unless ``verified_reply_authorized`` is True."""
    if not isinstance(tjob, dict) or tjob.get("verified_reply_authorized") is not True:
        return ""
    text = saved_reply(gateway, tjob)
    if text:
        return text
    from covey.core.jobs import harness_of

    apps = getattr(getattr(gateway, "topics", None), "apps", None) or {}
    if apps.get(harness_of(tjob, "")) is not None:
        return ""
    return str(tjob.get("final_text") or "").strip()


def _deliver_cross_project_reply(gateway, state: Path, ask_path: Path, mine: dict, target: dict, *,
                                 full_reply: str = "", failure_text: str = "", opened_text: str = "") -> bool:
    """Write a ``cross_project_reply`` receipt into the source project's inbox and wake/reopen its lead once."""
    if not mine.get("back") or not mine.get("from_lead"):
        return False
    source_pid = str(mine.get("project_id") or "")
    target_pid = str(target.get("project_id") or "")
    ask_key = str(mine.get("job_key") or "")
    target_key = str(target.get("job_key") or "")
    if not source_pid or not ask_key or source_pid == target_pid:
        return False
    source_proj = projects.read_record(state, source_pid, readonly=True) or {}
    source_state = projects.state_of(source_proj) if source_proj else ""
    if not projects.is_managed(source_proj) or (source_state != projects.ACTIVE and not projects.folded(source_proj)):
        return False  # Gone, ended, or turned into a group: no lead to hand the answer back to.
    delivery_id = f"{target_pid or 'butler'}:{target_key or ask_key}"
    rid = "xproj-" + hashlib.sha256(f"{ask_key}:{delivery_id}".encode()).hexdigest()[:16]
    with resource_lock("butler-ask", str(ask_path)):
        current = read_for_write(ask_path) if state_router.exists(ask_path) else {}
        delivered = dict(current.get("back_delivered") or {}) if isinstance(current.get("back_delivered"), dict) else {}
        if delivery_id in delivered:
            return False
    result_path = str(target.get("result_file_path") or "")
    if not failure_text and full_reply and target_key and (not result_path or not Path(result_path).exists()):
        saved_path = write_result_file(state, target_key, full_reply)
        if saved_path is not None:
            result_path = str(saved_path)
    target_name = str(target.get("project_name") or "目标专项")
    ask_brief = cut(" ".join(str(mine.get("ask") or "").split()), 60)
    jid = int(target.get("job_id") or 0)
    tail = f"（全文 {result_path}）" if (result_path and not failure_text) else ""
    if failure_text:
        if target_pid:
            head_body = (f"跨专项征询未能带回结论：专项「{target_name}」（pid={target_pid}）负责人处理未完成（{failure_text}）；"
                         f"原问题：{ask_brief}。请按需改派或向用户说明。")
        else:
            head_body = (f"跨专项征询未能带回结论：管家处理未完成（{failure_text}）；"
                         f"原问题：{ask_brief}。请按需改派或向用户说明。")
    else:
        summary_body = receipt_text(full_reply or str(target.get("reply_summary") or "已回复"), 500)
        head_tag = f"#{jid}，" if jid > 0 else ""
        if target_pid:
            read_hint = (f"可用 topic_read(topic=\"{target_pid}\", job=\"{jid}\") 只读查看该轮次"
                         if jid > 0 else f"可用 topic_read(topic=\"{target_pid}\") 只读查看该轮次")
            head_body = (f"专项「{target_name}」（pid={target_pid}）负责人已回复跨专项征询（{head_tag}原问题：{ask_brief}）：\n"
                         f"{summary_body}\n（{read_hint}）")
        elif opened_text:
            head_body = (f"管家已为跨专项征询开出独立话题跟进（{opened_text}，原问题：{ask_brief}）：\n"
                         f"{summary_body}\n（该独立话题不会自动回流结论，请用 topic_read 按 T 号跟进）")
        else:
            head_body = f"管家已直接答复跨专项征询（原问题：{ask_brief}）：\n{summary_body}"
    cap = limits.PROJECT_RECEIPT_CHARS
    if tail and len(head_body) + len(tail) > cap and len(tail) < cap - 20:
        body = receipt_text(head_body, cap - len(tail)) + tail
    else:
        body = receipt_text(head_body + tail, cap)

    now = time.time()
    thread_tid = str(target.get("lead_topic_id") or "")
    receipt_path = projects.folder(state) / source_pid / "inbox" / f"{rid}.json"
    item = {
        "id": rid,
        "kind": CROSS_PROJECT_REPLY_KIND,
        "thread": thread_tid,
        "text": body,
        "at": now,
        "taken_by": "",
        "job": target_key or ask_key,
    }
    created = False
    with resource_lock("record", receipt_path):
        existing = read_for_write(receipt_path)
        if not existing.get("id"):
            write_json(receipt_path, item, ensure_ascii=False, indent=1)
            created = True
    if not created:
        with resource_lock("butler-ask", str(ask_path)):
            current = read_for_write(ask_path) if state_router.exists(ask_path) else {}
            if current:
                delivered = dict(current.get("back_delivered") or {}) if isinstance(current.get("back_delivered"), dict) else {}
                if delivery_id not in delivered:
                    delivered[delivery_id] = rid
                    write_json(ask_path, {**current, "back_delivered": delivered}, ensure_ascii=False, indent=2)
        return False

    def bump(data):
        data["owner_at"] = now
        # Not built by hand: one that lost ``count`` gave the lead's next wake-up the number of its first, whose job record
        # the new turn then wrote over.
        data["wakes"] = projects.stepped_in(data)
        if projects.folded(data):
            data.pop("stall", None)
            data.pop("stall_paused", None)
            data.pop("idle", None)
            data["idle_reopened_at"] = now
            data["state"], data["state_reason"] = projects.ACTIVE, ""

    try:
        projects.update(state, source_pid, bump)
    except (KeyError, ValueError, OSError) as exc:
        gateway.runtime.log(f"cross-project reply bump failed project={source_pid[:8]}: {type(exc).__name__}")

    with resource_lock("butler-ask", str(ask_path)):
        current = read_for_write(ask_path) if state_router.exists(ask_path) else {}
        if current:
            delivered = dict(current.get("back_delivered") or {}) if isinstance(current.get("back_delivered"), dict) else {}
            delivered[delivery_id] = rid
            write_json(ask_path, {**current, "back_delivered": delivered}, ensure_ascii=False, indent=2)
    notify_web(gateway, str(mine.get("topic_id") or ""))
    gateway.runtime.log(f"cross-project reply delivered ask={ask_key[:16]} from={target_pid[:8] or 'butler'} "
                        f"to={source_pid[:8]} receipt={rid}")
    return True


def _deliver_back(gateway, ctx, ask_path: Path, mine: dict, target: dict, *,
                  full_reply: str = "", failure_text: str = "", opened_text: str = "") -> bool:
    """交回 of what a target lead's turn (or the butler's own) came to, for an ask that wants it (``back``). A topic's ask, or
    a lead's peer ask made for a member topic's ``ask_lead(back=True)`` (``hand_back``), goes back into that topic's
    协作 continuation, linked when the ask went out (app/collab/collab_flow.py ``handover_settled``); a lead's own ask is
    a ``cross_project_reply`` receipt in its inbox, which wakes it (``_deliver_cross_project_reply``)."""
    if not mine.get("back"):
        return False
    state = Path(ctx.state_dir)
    feature = getattr(gateway, "collab", None)
    helper = str(target.get("lead_topic_id") or "")
    asking = mine.get("hand_back") if isinstance(mine.get("hand_back"), dict) else {}
    if asking.get("linked") is False:
        # A member topic's hand-back that was not linked (project_peers: an ended one refused it): the answer comes to the
        # asking lead, never through an ended hand-back of the same key, which handover_settled finds and takes as settled.
        asking = {}
    topic = str(asking.get("topic") or "") or ("" if mine.get("from_lead") else str(mine.get("topic_id") or ""))
    if topic and helper and feature is not None:
        # The line in the topic names the lead (the 协作's helper); the reason is what its turn came to.
        reason = failure_text
        text = "" if failure_text else (full_reply or str(target.get("reply_summary") or "")).strip()
        path = str(target.get("result_file_path") or "")
        if text and path:
            text += f"\n（全文 {path}）"
        job = find_job_record(state, str(target.get("job_key") or "")) or {}
        if feature.handover_settled(ctx, str(mine.get("chat_id") or ""), handover=str(mine.get("job_key") or ""),
                                    helper=helper, text=text, job=job, reason=reason or ("" if text else "对方没有给出结论")):
            return True
    if not mine.get("from_lead"):
        return False
    return _deliver_cross_project_reply(gateway, state, ask_path, mine, target, full_reply=full_reply,
                                        failure_text=failure_text, opened_text=opened_text)


def _butler_still_active(state: Path, mine: dict) -> bool:
    """Whether the originating butler handover turn (following retry / question-answer / typed continuations) is still active."""
    cur_key = str(mine.get("butler_job") or "")
    if not cur_key:
        return False
    seen: set[str] = set()
    for _ in range(HANDOVER_HOPS):
        if not cur_key or cur_key in seen:
            break
        seen.add(cur_key)
        rec = find_job_record(state, cur_key)
        if not rec:
            return False
        rec_key = str(rec.get("key") or cur_key)
        seen.add(rec_key)
        jstatus = str(rec.get("status") or "")
        if jstatus in ("queued", "running", "cancel_requested", "waiting_user"):
            return True
        if jstatus in FAILED_STATUSES:
            retried_by = str(rec.get("retried_by") or "")
            nxt = _followup_job(state, rec, retried_by, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or retried_by)
                continue
            return bool(retry_pending(rec, include_queued=True) or retry_queued(rec))
        if jstatus == "continued":
            resumed = str(rec.get("resumed_by") or "").strip()
            nxt = _followup_job(state, rec, resumed, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or resumed)
                continue
            if resumed.startswith(ANSWER) and resumed not in seen:
                qtok = resumed.removeprefix(ANSWER)
                qpath = (state / "questions" / f"{qtok}.json"
                         if qtok and "/" not in qtok and not qtok.startswith(".") else None)
                if qpath is not None and state_router.exists(qpath) and read_object(qpath).get("status") == "answered":
                    return True
            return False
        return False
    return False


def _hydrate_done_targets(gateway, state: Path, targets: list[dict]) -> list[dict]:
    """Ensure any already-finished authorized target lead entry carries reply_summary, reply_preview, and result_file_path."""
    hydrated = []
    for raw in targets:
        tp, _ = _walk_target_job(state, raw)
        if _target_phase(tp) == "done" and tp.get("job_key"):
            tjob = find_job_record(state, str(tp["job_key"])) or {}
            text = _authorized_reply_text(gateway, tjob)
            if text:
                if not tp.get("reply_summary"):
                    tp["reply_summary"] = receipt_text(text, TARGET_SUMMARY_CHARS)
                if not tp.get("reply_preview"):
                    tp["reply_preview"] = reply_preview(text)
                if not tp.get("result_file_path") or not Path(str(tp["result_file_path"])).exists():
                    saved_path = write_result_file(state, str(tp["job_key"]), text)
                    if saved_path is not None:
                        tp["result_file_path"] = str(saved_path)
        hydrated.append(tp)
    return hydrated


def _settle_targets(gateway, job, ctx, mine: dict, targets: list[dict], *,
                    opened=(), butler_reply: str = "", trigger_key: str = "") -> None:
    """Persist target progress and settle ``butler-asks`` once all downstream target lead turns finish."""
    state = Path(ctx.state_dir)
    now = time.time()
    ask_key = str(mine.get("job_key") or "")
    topic = str(mine.get("topic_id") or "")
    chat = str(mine.get("chat_id") or "")
    from_lead = bool(mine.get("from_lead")) or is_lead_topic(state, topic, chat)
    label = asker_label(state, topic, chat)
    internal = (mine.get("target") == TARGET_PEER and mine.get("back") and mine.get("owner_present") is False)
    phase, detail = _aggregate_targets_lifecycle(state, targets, list(opened), fallback_job=trigger_key, fallback_at=now)
    resolved = detail.get("targets") or targets
    effective_key = trigger_key
    if not effective_key:
        effective_key = str(detail.get("terminal_job") or "")
    if not effective_key:
        effective_key = str(mine.get("lifecycle_job") or "")
    if not effective_key:
        effective_key = str(mine.get("butler_job") or "")
    extra_detail = {
        "opened_topics": list(opened),
        "target_projects": resolved,
        **({"butler_reply": butler_reply} if butler_reply else {}),
    }

    if phase == "running" or (phase in ("done", "failed") and _butler_still_active(state, mine)):
        names = "、".join(str(tp.get("project_name") or "专项") for tp in resolved) or "目标专项"
        line = forwarded_line(mine, names, label, butler_reply or str(mine.get("butler_reply") or ""))
        fresh = update_lifecycle(state, ask_key, topic, lifecycle="running", job_key_str=effective_key, now=now,
                                 receipt_line=line, detail=extra_detail)
        notify_web(gateway, topic)
        if fresh:
            send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                               gateway.voice.key("butler-forwarded", ask_key),
                               from_lead=from_lead, internal=internal)
        return

    if phase == "waiting_user":
        waiting = next((tp for tp in resolved if _target_phase(tp) == "waiting_user"), {})
        tname = str(waiting.get("project_name") or "目标专项")
        wq = waiting.get("waiting_question") if isinstance(waiting.get("waiting_question"), dict) else {}
        heads = "；".join(wq.get("headers") or ())
        line = (TARGET_WAITING_LINE.format(target_name=tname, label=label, text=cut(heads, 120))
                if heads else TARGET_WAITING_PLAIN.format(target_name=tname, label=label))
        fresh = update_lifecycle(state, ask_key, topic, lifecycle="waiting_user", job_key_str=effective_key, now=now,
                                 receipt_line=line, detail={**extra_detail, "waiting_question": wq})
        notify_web(gateway, topic)
        if fresh:
            send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                               gateway.voice.key("butler-target-waiting", f"{ask_key[:16]}-{effective_key[:16]}"),
                               from_lead=from_lead, internal=internal)
        return

    if phase == "done":
        line = _format_targets_done_line(label, resolved)
        fresh = update_lifecycle(state, ask_key, topic, lifecycle="done", job_key_str=effective_key, now=now,
                                 receipt_line=line, detail=extra_detail, answer_line=line)
        notify_web(gateway, topic)
        if fresh:
            send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                               gateway.voice.key("butler-answered", ask_key),
                               from_lead=from_lead, internal=internal)
        return

    if phase == "failed":
        reason = str(detail.get("reason") or "对端负责人那边这件事没做完")
        if len(resolved) == 1:
            tname = str(resolved[0].get("project_name") or "目标专项")
            line = TARGET_FAILED_LINE.format(target_name=tname, label=label,
                                             text=str(resolved[0].get("failure_reason") or "未完成"))
        else:
            line = FAILED_LINE.format(label=label, text=reason)
        fresh = update_lifecycle(state, ask_key, topic, lifecycle="failed", job_key_str=effective_key, now=now,
                                 receipt_line=line, detail={**extra_detail, "failure_reason": reason})
        notify_web(gateway, topic)
        if fresh:
            send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                               gateway.voice.key("butler-failed", ask_key),
                               from_lead=from_lead, internal=internal)


def _matching_downstream_asks(state: Path, lead_topic: str, chain_keys: set[str], record: dict) -> list[tuple[Path, dict]]:
    """Find ``butler-asks`` records waiting on or linked to the target project lead turn ``record``."""
    candidates: list[Path] = []
    seen_paths: set[str] = set()
    cross = _handoff_cross_ask(record)
    if cross.get("ask_key"):
        p = record_path(state, str(cross["ask_key"]))
        if state_router.exists(p):
            candidates.append(p)
            seen_paths.add(str(p))
    now = time.time()
    cutoff = now - SAME_DAYS * 86400
    try:
        all_paths = state_router.json_paths(state / FOLDER)
    except OSError:
        all_paths = []
    for p in all_paths:
        if str(p) in seen_paths:
            continue
        try:
            if state_router.mtime(p) < cutoff:
                continue
        except OSError:
            continue
        candidates.append(p)
        seen_paths.add(str(p))
    requeued_tokens: set[str] = set()
    for k in chain_keys:
        if k.startswith("requeue-"):
            resolved = butler_opened.resolve_requeued(state, k, lead_topic)
            if resolved is not None:
                requeued_tokens.add(resolved[0])
    matched: list[tuple[Path, dict]] = []
    for p in candidates:
        mine = read_object(p)
        if not mine or str(mine.get("state") or "") != "sent" or str(mine.get("target") or TARGET_BUTLER) not in CROSS_TARGETS:
            continue
        if str(mine.get("lifecycle") or "") in ("done", "failed", "skipped") and mine.get("answered_line"):
            continue
        targets = [tp for tp in mine.get("target_projects") or () if isinstance(tp, dict)]
        if any(str(tp.get("lead_topic_id") or "") == lead_topic and (
                str(tp.get("job_key") or "") in chain_keys
                or (tp.get("request_token") and str(tp["request_token"]) in requeued_tokens))
               for tp in targets):
            matched.append((p, mine))
    return matched


def _downstream_answered(gateway, job, ctx, state: Path, record: dict) -> None:
    """When a target project lead turn finishes, enters waiting_user, or fails: update linked ``butler-asks`` records,
    deliver automatic ``cross_project_reply`` inbox receipts for ``back=True`` consultations, and settle lifecycle."""
    cur_topic = str(record.get("topic_id") or "")
    current_id = str(getattr(job, "message_id", "") or record.get("message_id") or "")
    current_key = str(record.get("key") or job_key(current_id, getattr(job, "job_id", 0)))
    chain = _lead_turn_chain(state, current_key)
    chain_keys = {k for k, _ in chain} or {current_key}
    matches = _matching_downstream_asks(state, cur_topic, chain_keys, record)
    if not matches:
        return
    status = str(record.get("status") or "")
    if status in FAILED_STATUSES and (
            retry_pending(record, include_queued=True) or retry_queued(record) or record.get("retried_by")):
        return
    now = time.time()
    jid = int(record.get("job_id") or 0)
    target_opened = opened_topics_for_chain(state, [k for k, _ in chain] or [current_key])
    full_reply = ""
    result_file = str(record.get("result_file_path") or "")
    if status == "done" and record.get("verified_reply_authorized") is True:
        full_reply = _authorized_reply_text(gateway, record)
        if full_reply and (not result_file or not Path(result_file).exists()):
            saved_path = write_result_file(state, current_key, full_reply)
            if saved_path is not None:
                result_file = str(saved_path)
    requeued_tokens: set[str] = set()
    for k in chain_keys:
        if k.startswith("requeue-"):
            res = butler_opened.resolve_requeued(state, k, cur_topic)
            if res is not None:
                requeued_tokens.add(res[0])

    for ask_path, mine in matches:
        targets = [dict(tp) for tp in mine.get("target_projects") or () if isinstance(tp, dict)]
        requeued_only = False
        matched_target = None
        for idx, tp in enumerate(targets):
            if str(tp.get("lead_topic_id") or "") != cur_topic:
                continue
            token = str(tp.get("request_token") or "")
            if str(tp.get("job_key") or "") not in chain_keys and token not in requeued_tokens:
                continue
            if tp.get("steered") and token:
                opened_row = butler_opened.by_token(state, token)
                requeued_mid = str(opened_row.get("requeued_message_id") or "")
                if requeued_mid and requeued_mid != current_key:
                    targets[idx] = {**tp, "job_key": job_key(requeued_mid, opened_row.get("requeued_job_id") or ""),
                                    "steered": False, "phase": "queued", "updated_at": now}
                    targets[idx].pop("status", None)
                    requeued_only = True
                    continue
            updated = {**tp, "job_key": current_key, "updated_at": now, **({"job_id": jid} if jid > 0 else {})}
            updated.pop("status", None)
            if status == "waiting_user":
                if _steered_held_for_question(state, tp):
                    # Busy turn paused on its own unrelated question before reading our steered ask: keep queued.
                    updated["phase"] = "queued"
                    updated.pop("waiting_question", None)
                    targets[idx] = updated
                    requeued_only = True
                    continue
                updated["phase"] = "waiting_user"
                updated["waiting_question"] = waiting_question_info(state, current_key)
            elif status == "done" and record.get("verified_reply_authorized") is True:
                body = full_reply or format_opened_topics(target_opened)
                updated["phase"] = "done"
                updated["replied_at"] = now
                updated["reply_summary"] = receipt_text(body, TARGET_SUMMARY_CHARS) if body else "已回复"
                updated["reply_preview"] = reply_preview(body) if body else "已回复"
                if result_file:
                    updated["result_file_path"] = result_file
                updated.pop("waiting_question", None)
                updated.pop("failure_reason", None)
            elif status == "done":
                if str(record.get("verified_reply_state") or "") not in ("invalidated", "revoked"):
                    continue
                updated["phase"] = "failed"
                updated["failure_reason"] = "对端回复未通过授权校验"
                updated.pop("waiting_question", None)
            elif status in FAILED_STATUSES:
                updated["phase"] = "failed"
                updated["failure_reason"] = failed_reason(record, TARGET_LEAD)
                updated.pop("waiting_question", None)
            else:
                continue
            targets[idx] = updated
            matched_target = updated

        if requeued_only and matched_target is None:
            update_lifecycle(state, str(mine.get("job_key") or ""), str(mine.get("topic_id") or ""),
                             lifecycle="running", job_key_str=current_key, now=now,
                             detail={"target_projects": targets})
            notify_web(gateway, str(mine.get("topic_id") or ""))
            continue
        if matched_target is None:
            continue
        if _target_phase(matched_target) == "done" and mine.get("back"):
            _deliver_back(gateway, ctx, ask_path, mine, matched_target, full_reply=full_reply)
        elif _target_phase(matched_target) == "failed" and mine.get("back"):
            _deliver_back(gateway, ctx, ask_path, mine, matched_target,
                          failure_text=str(matched_target.get("failure_reason") or "未完成"))
        _settle_targets(gateway, job, ctx, mine, targets, opened=target_opened, trigger_key=current_key)


def answered(gateway, job, ctx) -> None:
    """After a butler turn on a topic's or project lead's ask (direct ``handover`` OR its owner-answered ``answer-`` /
    typed / retry continuation, ``handover_chain``) OR a downstream target project lead turn started by
    ``project_send`` reaches ``waiting_user``, ``done`` (authorized), or terminal failure: sync lifecycle state onto
    the asking turn's ``butler-asks`` record, deliver ``cross_project_reply`` inbox receipts for ``back=True``
    consultations, and send one-line receipts to the asking topic's or lead's thread once."""
    if getattr(gateway.runtime, "in_runner", False) or not enabled():
        return
    should_reconcile = False
    try:
        state = Path(ctx.state_dir)
        current_id = str(getattr(job, "message_id", "") or "")
        record = find_job_record(state, current_id) or {}
        if not record:
            return
        cur_topic = str(record.get("topic_id") or "")
        cur_chat = str(record.get("chat_id") or "")
        if cur_topic and is_lead_topic(state, cur_topic, cur_chat):
            should_reconcile = True
            _downstream_answered(gateway, job, ctx, state, record)
            return
        should_reconcile = bool(cur_topic and butler.is_butler_topic(cur_topic, cur_chat)
                                and not is_lead_topic(state, cur_topic, cur_chat))
        current_key = str(record.get("key") or job_key(current_id, getattr(job, "job_id", 0)))
        kind, handover_rec, chain = handover_chain(state, current_key)
        if kind != turn_source.HANDOVER or handover_rec is None:
            return
        origin = turn_source.origin(handover_rec)
        topic, said = origin.get("topic", ""), origin.get("message_id", "")
        chat = str(handover_rec.get("chat_id") or "")
        if not chat:
            chat = str(record.get("chat_id") or "")
        root, same_chat = reply_root(state, topic, chat)
        if not same_chat:
            return
        from_lead = is_lead_topic(state, topic, chat)
        if not root and not from_lead:
            return
        asker = find_job_record(state, said) if topic and said else None
        ask_key = str((asker or {}).get("key") or "")
        ask_path = record_path(state, ask_key) if ask_key else None
        try:
            mine = read_for_write(ask_path) if ask_path is not None and state_router.exists(ask_path) else {}
        except Unreadable:
            return
        handover_key = str(handover_rec.get("key") or "")
        status = str(record.get("status") or "")
        if mine:
            if mine.get("butler_job") and mine.get("butler_job") != handover_key:
                return  # Unrelated/duplicate job record referencing the same origin.
            if mine.get("lifecycle") == "done" and status != "done":
                return  # Already settled as done.
        label = asker_label(state, topic, chat)
        now = time.time()
        chain_keys = [k for k, _ in chain]
        opened = opened_topics_for_chain(state, chain_keys)

        if status == "waiting_user":
            wq = waiting_question_info(state, current_key)
            heads = "；".join(wq.get("headers") or ())
            line = (WAITING_LINE.format(label=label, text=cut(heads, 120)) if heads
                    else WAITING_PLAIN.format(label=label))
            fresh = update_lifecycle(state, ask_key, topic, lifecycle="waiting_user", job_key_str=current_key, now=now,
                                     receipt_line=line, detail={"opened_topics": opened, "waiting_question": wq})
            notify_web(gateway, topic)
            if fresh or not mine:
                send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                                   gateway.voice.key("butler-waiting", current_key), from_lead=from_lead)
            return

        if status == "done" and record.get("verified_reply_authorized"):
            text = saved_reply(gateway, record)
            forwarded = _merge_targets(mine.get("target_projects") if mine else (),
                                       forwarded_projects_for_chain(state, chain_keys))
            if forwarded and mine and ask_path is not None:
                hydrated = _hydrate_done_targets(gateway, state, forwarded)
                for tp in hydrated:
                    if _target_phase(tp) == "done" and mine.get("back"):
                        tjob = find_job_record(state, str(tp.get("job_key") or "")) or {}
                        _deliver_back(gateway, ctx, ask_path, mine, tp, full_reply=_authorized_reply_text(gateway, tjob))
                    elif _target_phase(tp) == "failed" and mine.get("back"):
                        _deliver_back(gateway, ctx, ask_path, mine, tp, failure_text=str(tp.get("failure_reason") or "未完成"))
                _settle_targets(gateway, job, ctx, mine, hydrated, opened=opened,
                                butler_reply=receipt_text(text) if text else "", trigger_key=current_key)
                return
            if not text and opened:
                text = format_opened_topics(opened)
            if not text:
                return
            line = ANSWERED_LINE.format(label=label, text=receipt_text(text))
            fresh = update_lifecycle(state, ask_key, topic, lifecycle="done", job_key_str=current_key, now=now,
                                     receipt_line=line,
                                     detail={"opened_topics": opened, "butler_reply": receipt_text(text)},
                                     answer_line=line)
            if mine and ask_path is not None and mine.get("back") and mine.get("from_lead"):
                _deliver_cross_project_reply(
                    gateway, state, ask_path, mine,
                    {"project_id": "", "project_name": "管家", "lead_topic_id": cur_topic,
                     "job_key": current_key, "job_id": int(record.get("job_id") or 0),
                     "result_file_path": str(record.get("result_file_path") or "")},
                    full_reply=text, opened_text=format_opened_topics(opened) if opened else "",
                )
            notify_web(gateway, topic)
            if fresh or not mine:
                send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                                   gateway.voice.key("butler-answered", ask_key or current_key), from_lead=from_lead)
            return

        if status in FAILED_STATUSES:
            if retry_pending(record, include_queued=True) or retry_queued(record) or record.get("retried_by"):
                return
            forwarded = _merge_targets(mine.get("target_projects") if mine else (),
                                       forwarded_projects_for_chain(state, chain_keys))
            if forwarded and mine and ask_path is not None:
                hydrated = _hydrate_done_targets(gateway, state, forwarded)
                for tp in hydrated:
                    if _target_phase(tp) == "done" and mine.get("back"):
                        tjob = find_job_record(state, str(tp.get("job_key") or "")) or {}
                        _deliver_back(gateway, ctx, ask_path, mine, tp, full_reply=_authorized_reply_text(gateway, tjob))
                    elif _target_phase(tp) == "failed" and mine.get("back"):
                        _deliver_back(gateway, ctx, ask_path, mine, tp, failure_text=str(tp.get("failure_reason") or "未完成"))
                _settle_targets(gateway, job, ctx, mine, hydrated, opened=opened, trigger_key=current_key)
                return
            reason = failed_reason(record, TARGET_BUTLER)
            line = FAILED_LINE.format(label=label, text=reason)
            fresh = update_lifecycle(state, ask_key, topic, lifecycle="failed", job_key_str=current_key, now=now,
                                     receipt_line=line, detail={"opened_topics": opened, "failure_reason": reason})
            if mine and ask_path is not None and mine.get("back") and mine.get("from_lead"):
                _deliver_cross_project_reply(
                    gateway, state, ask_path, mine,
                    {"project_id": "", "project_name": "管家", "lead_topic_id": cur_topic, "job_key": current_key},
                    failure_text=reason,
                )
            notify_web(gateway, topic)
            if fresh or not mine:
                send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                                   gateway.voice.key("butler-failed", ask_key or current_key), from_lead=from_lead)
    except Exception as exc:  # noqa: BLE001 - the top level has the answer all the same
        gateway.runtime.log(f"butler ask answer not told job=#{getattr(job, 'job_id', '?')}: "
                            f"{type(exc).__name__}: {str(exc)[:160]}")
    finally:
        if should_reconcile:
            try:
                reconcile_waiting(gateway, ctx, kinds=CROSS_TARGETS)
            except Exception as exc:  # noqa: BLE001 - reconcile stays isolated from turn ending
                gateway.runtime.log(f"butler ask reconcile failed job=#{getattr(job, 'job_id', '?')}: "
                                    f"{type(exc).__name__}: {cut(str(exc), 160)}")


def receipt_text(text, limit: int = ANSWERED_CHARS) -> str:
    """A reply's words as its receipt says them (``ANSWERED_LINE``, ``LEAD_ANSWERED_LINE``): its lines kept (core/text.py kept_lines), cut to
    ``limit`` with "…" at the end. The page draws a receipt as Markdown and Feishu keeps its line breaks: a reply's list put on
    one line read "修复。 - 刚上线的… - 已把…"."""
    text = kept_lines(text)
    return text if len(text) <= limit else text[:max(1, limit - 1)].rstrip() + "…"


def saved_reply(gateway, record) -> str:
    """The saved, authorized reply of the job ``record`` (rule 5: core/saved_results.py), '' when there is none to use."""
    from covey.core.jobs import context_for_record, harness_of
    from covey.core.saved_results import load_authorized_reply

    app = gateway.topics.apps.get(harness_of(record, ""))
    if app is None:
        return ""
    try:
        target = context_for_record(app.harness.context, record, reply_to="")
        reply, _ = load_authorized_reply(target, record, app.harness.spec.name, str(record.get("chat_id") or ""))
    except (OSError, ValueError, KeyError):
        return ""
    return str(getattr(reply, "text", "") or "")
