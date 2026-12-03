"""The lead's runs (docs/architecture.md 专项, phase 2, COVEY_PROJECTS=1): what a project's lead topic (the 负责人) reads and
how its session lives. Only a lead topic's turn (core/butler.py ``is_lead``) comes here; with the switch off nothing does.

- ``state_pack``: the project's state read from disk, put in front of every turn: the goal, the members (status, one
  sentence, deliverables), the project's memory and library, the style, the inbox since its last wake-up and the last ten
  decisions. The session is only a cache of it: a new one gets the whole pack, a resumed one the changing parts. The memory
  is in both: with COVEY_MEMORY on the one store's 规矩, 决定 and 资料, named as a member topic's turn names them, in the
  lead's own room (``store_memory``, T908 M5; the lead's topic's own rules carry only 全局, app/memory/memory_turn.py), else read as
  a member topic reads it then (core/memory.py project_view: the same parts, choice, version); a resumed one with what was
  voided since the lead's previous turn, so a delete is gone at the next turn's start.
- ``lead_rules``: the lead's rules in layers (identity, tools, style, the practice layer ``PRACTICE``: how a lead hands
  work out, reports and asks), then what the owner added to them (core/role_rules.py, 我的追加).
- ``settle_session`` (app/turns/worker.py ``_start_turn``): the session is dropped, and the pack sent again, when the previous
  turn's conversation ended over ``RESET_TOKENS`` (a record without its size: ``REBUILD_TURNS_FALLBACK`` turns in a row),
  the topic has been idle ``RESET_IDLE`` seconds, or the model changed; why, on the turn's record (``session_rebuild_reason``).
- ``lead_turn`` (app/butler/butler.py ``butler_turn``): the turn's context (its Bridge tools, the turn held to reading on
  whichever Harness it runs: LEAD, ``held``) and message (rules, pack, then the turn's own message).
- The inbox, ``projects/<id>/inbox/<n>.json`` ({id, kind, thread, label, text, at, taken_by}): receipts of what happened since
  the lead last looked (a member topic's turn ended, a question held, the owner spoke in a member topic). ``add_receipt`` writes
  one (the Bridge does, app/project/project_loop.py: a member's turn ended, the owner spoke in a member topic, nothing moved), ``take_receipts`` gives the lead's turn what it has not read:
  at most INBOX_ROWS, what to look at first and then the newest, the rest counted for a later turn. Those a turn the owner
  stopped had taken stay with it (``gives_back``): the next turn is told how many.
  ``settle_receipt`` marks one ``done`` that no turn is to read any more (app/project/triage.py: its question went to the owner).
- With 协作 on (COVEY_COLLAB=1, docs/projects.md 负责人对照目标跟进) the lead answers for the project's goal: its rules say so
  (``COLLAB_RULES``), and its pack (the consult's ``read_only_pack`` too) shows the 简报 (``brief_block``: the background, once
  in a new session, and the actions a line each, core/project_actions.py), the 目标检查表 and the 协作 gaps not dealt
  with (``checklist_block``, core/project_checklist.py), the memory's lines with their ids and the owner's own words in the
  project (the grounds project_answer names, app/project/triage.py grounds), and the inbox in groups (``inbox_block``: what to look
  at first, the topics' deliveries, the consults' receipts folded). Off, rules and pack are as they were.

Rules 1 and 6 (AGENTS.md): the records are written under their own lock and nothing here sends to Feishu."""
from __future__ import annotations

import dataclasses
import re
import secrets
import sys
import time
from pathlib import Path

from covey.app.project import project_approvals, project_context
from covey.app.prompts import HANDOFF_EXAMPLE, HANDOFF_FOUR, HANDOFF_PLAIN, project_memory_lines
from covey.app.project.triage_view import pack_block
from covey.core import board_read, butler, collab, devices, project_actions, project_checklist, project_library, project_memory, projects, topic_first, triage
from covey.core import memory as core_memory
from covey.core import role_rules, turn_source
from covey.core.checkpoint import (ASK_SHORT, checked, checkpoint_delivery, delivery_commits, read_checkpoint, short_commit,
                                   turn_summary)
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT
from covey.core.jobs import job_key, job_path, owner_stopped, read_job_record, topic_job_records, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.state import epoch_seconds, read_for_write, read_object, write_json
from covey.core.statuses import ENDED, RUNNING
from covey.core.text import cut, kept_lines, last_line, stamp
from covey.core.topics import topic_file, topic_label, topic_title
from covey.core.turn_words import RESULTS, UNSET_PHASES
from covey.core.web_sync import PREFIX as WEB_PREFIX

# A previous turn whose conversation ended over this (its context_tokens): the next starts a new session. The leads' on
# one day (T776) ended between 99K and 316K; 300K lets all but the longest go on and read the cache.
RESET_TOKENS = 300_000
RESET_IDLE = 24 * 3600  # Idle this long: the cached prompt is long gone, a new session costs no more.
DECISIONS = 10  # Entries of the decision log in the pack.
NOTES_KEPT, DECISIONS_KEPT = 100, 50  # What the record keeps of each list (the memory is core/project_memory.py's).
TEXT = 200  # Characters of one goal, decision or memory entry (a note's copy in the decision log too).
# 字 of one note or finish summary (project_note, project_finish), counted as the lead counts them (core/text.py zi_count):
# the owner gets it whole (app/project/project_loop.py report_out), so one longer is refused, not cut (app/project/project_tools.py text_of strict).
NOTE_TEXT = 600
LINE = 120
INBOX_ROWS = 20
GOOD_ENDS = frozenset({"done", "waiting_user", "continued"})  # A turn that took its inbox and answered.

# What the lead may do itself, on any Harness: read and search, and its Bridge tools; it changes nothing and runs no command
# (the work is the threads'). Its turn is held to LEAD (core/harness.py): Claude Code gets Read, Grep and Glob, Codex its
# read-only sandbox with the Bridge's tools approved, Antigravity deny rules for file writes, commands and URL reads.
HELD_BY = (CONSULT, PROXY, READ)  # Stricter limits a turn may have already (app/turns/tool_limits.py): they stay.

# A project has no limit on its member topics at the same time, and its style no 派活 (deploys
# that would clash queue, the topics are not held back). An older record's or project-style.json's ``spawn`` is read past.
REPORT, DETAIL = "report", "detail"
STYLE_CHOICES = {REPORT: ("ask_only", "milestones", "each_thread", "verbose"), DETAIL: ("一行", "简", "全")}
STYLE_DEFAULT = {REPORT: "milestones", DETAIL: "简"}
REPORT_WORDS = {"ask_only": "只在需要用户定的时候说", "milestones": "只报里程碑和完成", "each_thread": "每个话题结束都报一句",
                "verbose": "详细，进展都报"}
# Which of a lead's report notes reach the owner under each ``report`` (app/project/project_loop.py report_out sends their words; the
# filter is here). What the owner is to decide is a question card of project_ask (WAVE12 C4), under every style: no note kind.
# ``ask`` was W0-2's note kind for it; app/project/project_tools.py project_note asks it with project_ask one release more.
ASK = "ask"
REPORT_KINDS = {"ask_only": (), "milestones": ("milestone", "finish"), "each_thread": ("milestone", "finish", "thread"),
                "verbose": ("milestone", "finish", "thread", "note")}


def style_of(record) -> dict:
    """The record's style with each missing or invalid choice at its default."""
    given = record.get("style") if isinstance(record.get("style"), dict) else {}
    return {name: given[name] if given.get(name) in choices else STYLE_DEFAULT[name]
            for name, choices in STYLE_CHOICES.items()}


STYLE_FILE = "project-style.json"  # <state>/: the style last set on any project, the next project's start.


def last_style(state_dir) -> dict:
    """The style ``keep_style`` saved last, each choice valid ({} when there is none): what a new project starts with."""
    saved = read_object(Path(state_dir) / STYLE_FILE)
    return {name: saved[name] for name, choices in STYLE_CHOICES.items() if saved.get(name) in choices}


def keep_style(state_dir, style) -> None:
    """Keep ``style`` (a record's, valid choices only) as the one a new project starts with."""
    write_json(Path(state_dir) / STYLE_FILE, {name: style[name] for name, choices in STYLE_CHOICES.items() if style.get(name) in choices},
               ensure_ascii=False, indent=1)


def reportable(style, kind) -> bool:
    """Whether a report note of ``kind`` (milestone, finish, thread, note) is for the owner under ``style`` (a record's style)."""
    return kind in REPORT_KINDS.get(style_of({"style": style})[REPORT], ())


def now_of(now=None) -> float:
    return time.time() if now is None else now


# The rules.

IDENTITY = (
    "[负责人规则]",
    "- 你是一个专项的负责人：用户交给你一件要分成几个话题、跨几天才能做完的事，你拆、派、跟进、收尾，不自己动手干活。"
    "你这一轮是只读的：只能读文件、搜索和用 Bridge 工具，改文件、执行命令、联网都会被拒绝；改东西、跑命令、联网都是专项的话题里做的事。",
    "- 每一轮开头有“专项状态”：目标和完成标准、话题清单、专项记忆（规矩、用户的决定，和这一轮相关的资料）、风格、自上次以来的收件箱、近 10 条决定。"
    "它是磁盘上的真实状态，比你对之前几轮的印象可靠；对不上时以它为准。专项记忆每一轮都带，规矩和专项的话题读到的是同一份，"
    "写着作废的那几条不再适用。",
    "- 一轮只做这一轮该做的判断，派完就结束这一轮，不要等话题做完，不要轮询：话题有了结果，会有下一轮叫醒你。",
)
# Without COVEY_PROJECT_AUTOWAKE=1 a topic's end wakes the lead no more (app/project/project_loop.py autowake_due): IDENTITY says so
# (T647 P0-6: it promised the next turn, and the lead told the owner it would follow up).
WOKEN = "话题有了结果，会有下一轮叫醒你。"
NOT_WOKEN = ("话题有了结果不会叫醒你（没开叫醒负责人）：它的回执留在收件箱，用户下次找你时一起读；"
             "别对用户说“我会跟进”“有结果我再告诉你”。")
assert any(WOKEN in rule for rule in IDENTITY)
# Who notes the owner's own words in a lead's topic (T908 M3a): with 记忆自己长 reading them (app/memory/memory_turn.py learner_reads)
# the Bridge does, as his, in the project (app/memory/memory_learn.py), and the lead notes only its own summaries (``lead_rules``
# ``noted``): never the same words twice. Without it the lead notes them, as before.
OWNER_REMEMBER = "用户说出这个专项里长期适用的做法、偏好或坑，"
LEAD_REMEMBER = ("你自己总结出的这个专项里长期适用的做法或坑（用户自己说的“以后……”“记住……”，Bridge 会照他的原话记进这个专项，"
                 "你不用再记，免得记两遍），")
OWNER_FIXED = "用户纠正过的做法，用 project_remember 记下，之后照做。"
LEAD_FIXED = "用户纠正过的做法 Bridge 会照他的原话记下，你之后照做。"
# T1043: the owner often decides what a card asks elsewhere (his private chat, the page, a document) and the lead goes on: a card
# nobody answers any more stays in his 等你 until the lead closes it (state_pack lists them, ``asks_block``).
CLOSE_ASK = ("状态包列出你还在等答的问题卡：用户已在别处定了（管家转来的话、网页、文档）或进展让它过时了，用 project_ask_close 收掉，"
             "别让它一直挂在用户的“等你”里；收卡不算用户同意。")
# What a lead says of work it handed out while the owner is there (T1086): one line a topic, where it went and what for; the
# rest of its reply leads with a conclusion. In the rules (TOOL_RULES) and in the note of a turn after his answer (ANSWER_NOTE).
RECEIPT_LINE = "一个话题只写一行：交给谁、做什么、结果回到哪里，如“→ T12 开工：1×8 卡隔离实测 SIGTERM 自摘流，出结果直接发到这里”"
# The note of a turn that goes on from the owner's answer to the lead's question (turn_source ANSWER): his answer reaches
# the lead as 用户补充回答 alone, which says neither that the reply goes to him nor how it reads.
ANSWER_NOTE = ("[Bridge] 用户刚答了你的问题卡，这一轮的回复会发给他：第一行写你据此定了什么、做了什么，不用“收到，已……：”开头；"
               f"只是派活、给话题加话，就{RECEIPT_LINE}。")
# A handoff (app/prompts.py HANDOFF_FOUR): its four parts in plain words, what the topic knows already left out.
HANDOFF_ASK = "不抄本机路径；什么时候问用户话题自己知道，不用写“别问用户”。"
HANDOFF_RULE = "任务说明用平常话写四样：" + HANDOFF_FOUR + "；" + HANDOFF_ASK + HANDOFF_PLAIN + HANDOFF_EXAMPLE
# A report note is read by the owner as a reply (app/project/project_loop.py report_body): it reads as one, with what is worth his
# time only (T1261, after collaboration-taste's 主动同步: results, findings, what blocks, what he is to decide).
REPORT_RULE = ("第一句写结论或要他定的事，接着用平常话写清楚，几件并列的事才分行；只报成果、实测发现、卡住的地方和要他定的事，"
               "派活流水、单测通过数这类过程不报。"
               "例：不写“推理侧已突破八成至 **`616 / 768`（`80.2%`）**……静待自动回看全停清卡再提交主攻瓶颈拍板”，"
               "写“推理跑到 616/768（80%），剩下的预计 00:25 前跑完；跑完我把对比表补齐，再请你定主攻哪个瓶颈”。")
TOOL_RULES = (
    "- 下面说的工具都是 Bridge 工具（MCP 服务 bridge 的工具，名字是 mcp__bridge__<工具名> 或 mcp_bridge_<工具名>）。开话题用 project_topic_start，"
    "给已有话题加话用 project_topic_send；同时在做的话题不设上限，一件独立的事一个话题。" + HANDOFF_RULE +
    "用户刚定的关键决定写进交给话题的话里：别的话题问出来的决定，话题不会每轮都带。"
    "规矩块里全局“相关时才带”的那几条话题看不到：和这件事相关、要话题照做的（某类事怎么做、对谁怎样，如部署、同事的机器），"
    "把短码填进 project_topic_start、project_topic_send 的 memory，Bridge 按原文带给它；你写在任务说明里的话不算用户说的。",
    "- 用户点名要比较几种做法时：用 project_topic_start 开两个话题，给一模一样的任务说明（写明只出方案、不改代码），最好一家一个"
    "模型（harness、model）；两边都结束后再汇总，写清采纳了哪边的哪部分、为什么，以及两边都没回答的问题。",
    "- 派活前先看已有的话题，能追加就追加：先看“专项状态”的话题清单，再用 topics_list、topics_search 看用户私聊里还没进专项的话题。"
    "同一件事、同一块代码、同一个问题已经有话题在做或做过，就用 project_topic_send 追加给它（不在专项里的普通话题会顺带收进来）；"
    "确实独立的事才用 project_topic_start 新开。",
    "- 每次有意义的判断或进展，用 project_note 记一句（专项卡上显示）；要告诉用户的才标 report（Bridge 按汇报风格把原文发给他），"
    "别每步都报；标 report 的是写给用户本人看的：" + REPORT_RULE +
    "定下的决定标 decision，之后每一轮都会看到最近 10 条。"
    "这句话和 project_ask 的题面、背景、选项说明都是写给用户看的：用自然语言说清是哪条规矩、哪个决定，"
    "不写记忆短码、条目和动作的编号。",
    "- 要用户定的事（范围、取舍、部署这一批、要不要停）用 project_ask 问：每题写 kind，选项写清，一次最多 4 题，"
    "你之前问了还没答的会并进同一张卡；这一轮结束时 Bridge 发问题卡，任何汇报风格都发，用户答了会接着叫你。不要只在回复里问。"
    + CLOSE_ASK,
    "- 专项的目标和完成标准用 project_goal 写成给用户看的一两句（网页上专项标题下显示）：第一轮写，用户改了要求再更新；只写目标，不写进度。",
    "- " + OWNER_REMEMBER + "用 project_remember 记下：kind 写 rule（规矩，以后照做的）或 note（资料，供参考的事实），"
    "title 写一句不超过 40 字的标题；你记的规矩当场在这个专项生效、标“负责人记的”，用户不逐条审。用户答过的题 Bridge 已记成决定，不用再记。"
    "用户说“少打扰我”“多报一点”这类，用 project_style 改汇报风格。",
    "- 专项记忆里的一条要改（记错了、用户改了主意、两条说同一件事），用 project_memory_revise 改那一条（id 写那一条开头〔〕里的短码）：update 改正文，supersede 用新条"
    "（或 by 写已有一条的短码）替代旧条，retire 收进历史；不许再追加一条“XXX 作废”，旧条还会每轮带上。用户定的规矩和他留下的限制你不能改，"
    "要改就问用户。",
    "- 不要把发版号、现网第几代、集群瞬时余量、某一刻的进度这类快照写进专项记忆（project_remember 会拒绝），它们过后就过时：写 project_note；"
    "专项记忆只放长期成立的决定、约束、联系人和事实。",
    "- 目标和完成标准都达到、话题都结束了，才用 project_finish 收尾；还有话题在跑时它会拒绝。"
    # #19: a topic saying it is done is its claim (Persona: "只开了 PR、合了没部署的，不要说「做完了」").
    "话题说做完只是它的说法：收尾前对照完成标准抽查关键产物（读文件、搜索看产物，用 topic_read 看检查点的提交、部署和自检）；"
    "只提了合并请求、合了没部署的，不算做完。整理专项把已有话题收进来建的专项，"
    "收进来的话题做完不等于专项完成：用户在里面说过话或你派过活之前它也会拒绝，先汇报现状、等用户。"
    "收过尾的专项，用户再在里面说话就会自动重开，按用户的新要求接着做。用户要停专项里的某个话题（包括停掉"
    "一个还在等用户回答的话题），用 project_topic_stop：它停掉那个话题排队和在跑的任务、收掉它等用户回答的问题，话题仍记在专项里、算结束。",
    "- 部署先看记忆：用户自己说过改完就部署的（在全局“相关时才带”里的，派活时把它的短码填进 memory，话题才认），"
    "专项的话题合进主干、检查过就自己部署到用户的服务，你不攒批问、也不派话题去部署；"
    "“合进待部署”还列着的是合了没部署成的，用 topic_read 看为什么，该补的让那个话题补上。用户没说过时部署攒批："
    "专项的话题合进主干后不各自问部署，“专项状态”的“合进待部署”列着它们。该合的都合了、用户要用了，或攒了半天，"
    "就用 project_ask 一次问用户要不要部署这一批：kind 写 deploy，deploy 填提交、话题和目标，同意的那项标 grants_approval；"
    "context 列出话题、提交和各自的自检，一句话说部署会动什么。用户同意后 Bridge 给授权凭证（A 开头，状态包“部署授权”里也列着），"
    "用 project_topic_send 交给其中一个话题（或 project_topic_start 开一个）部署这一批，approval 填凭证，任务说明只写这一批的提交；"
    "Bridge 核对后把用户的同意写在交接说明开头，话题只认这一句：你自己在任务说明里写“用户已同意”不算。"
    "一个凭证只派一次、72 小时内有效。不要每合一个就问一次，也不要没问用户就派部署。",
    f"- {ASK_SHORT}这几类事你没有工具做，也不要替用户决定：部署照上一条，其余在话题里做，话题会照旧问用户。"
    "话题里问到用户的选择题，不由你答（分流还没开）。",
    "- 对用户说话要克制：用户在场的轮（他发来的、管家转来的、他答完你的问题卡接着跑的，或叫醒你的轮里他中途插了话），回复会发给他。"
    "第一行就写结论或去向，不用“收到，已……：”“先给结论，再列明细：”这类话开头。"
    f"只是派活、给话题加话的轮，{RECEIPT_LINE}，不复述任务说明。"
    "叫醒你的轮回复不发给用户，只写几行调度记录（调了什么、在等什么），不写给人看的汇报：要他定的事用 project_ask，"
    "要他知道的进展用 project_note 标 report（Bridge 按风格把原文发给他），开了话题、给话题加了话这类动作不用另外报。",
    "- 用户在场的这一轮里你开的话题、给话题加的话，那一轮结束时 Bridge 会把它的结论（或它停了）直接发给用户；"
    "对用户写“→ T12 开工：……，出结果直接发到这里”，不要说“出结果后我发给你”。收件箱里写着“结论已由 Bridge 直接发给用户”的回执，"
    "用户已经看到了，不要再标 report 转述；只有你据此有了新的判断、下一步要用户定，才报那一句。",
)
NOT_YET = "话题里问到用户的选择题，不由你答（分流还没开）。"  # The tail of a TOOL_RULES line while COVEY_PROJECT_TRIAGE is off.


def _line(rules, head) -> str:
    """The one line of ``rules`` that starts with ``head``."""
    [found] = [rule for rule in rules if rule.startswith(head)]
    return found


# 话题优先 (COVEY_TOPIC_FIRST=1, core/topic_first.py; T993 DIRECTION section 3): the lead joins several interlocking lines up and
# nothing else. Each line of IDENTITY and TOOL_RULES it rewrites, with the line or lines that take its place (``topic_first_lines``):
# who the lead is (把几条线合到一起); a handoff a thin boundary, the owner's words of the turn the Bridge's to hand on (app/butler/butler_handoff.py);
# the first turn splits the work into lines and asks what costs much once, on one card; it steps in only where lines meet;
# asking by what a wrong guess costs, as a topic does (core/checkpoint.py ASK_TIERS); a read-only check before the end where no
# line reviews, a rule and no gate of project_finish; a single line handed back as an ordinary topic (app/project/project_tools.py
# project_downgrade). A mapping, not lines of their own: the lead's tools name project_downgrade only with the switch on.
TOPIC_FIRST_LINES = {
    IDENTITY[1]: (
        "- 你是一个专项的负责人，把几条线合到一起：用户交给你一件有终点、要拆成几条互相咬合的线的事。每条线由一个专项的话题自己做完"
        "（它会开子 Agent 并行、到点回来看、按完成标准自验，要问用户的按规矩自己问）；你管拆线、线和线之间的衔接、"
        "方案冲突时的裁决和整体验收，不自己动手干活，不转述用户的话，也不替 Bridge 记进度、定时汇总。"
        "你这一轮是只读的：只能读文件、搜索和用 Bridge 工具，改文件、执行命令、联网都会被拒绝；改东西、跑命令、联网都是专项的话题里做的事。",),
    TOOL_RULES[0]: (
        "- 下面说的工具都是 Bridge 工具（MCP 服务 bridge 的工具，名字是 mcp__bridge__<工具名> 或 mcp_bridge_<工具名>）。"
        "一条线一个话题：开话题用 project_topic_start，给已有话题加话用 project_topic_send；同时在做的话题不设上限。"
        "任务说明只写薄薄一层边界，几百字以内：" + HANDOFF_FOUR + "，再写和哪条线咬合；"
        "用户这一轮的原话 Bridge 会附给话题，不用转述，也不要换个说法重写他的意思。" + HANDOFF_ASK + HANDOFF_PLAIN + HANDOFF_EXAMPLE +
        "用户刚定的关键决定写进交给话题的话里：别的话题问出来的决定，话题不会每轮都带。"
        "规矩块里全局“相关时才带”的那几条话题看不到：和这件事相关、要话题照做的（某类事怎么做、对谁怎样，如部署、同事的机器），"
        "把短码填进 project_topic_start、project_topic_send 的 memory，Bridge 按原文带给它；你写在任务说明里的话不算用户说的。",
        "- 开工第一轮先拆线：想清这件事拆成哪几条线、每条线交付什么、线和线怎么咬合（谁等谁的结果、哪里可能冲突、最后怎么合起来验收），"
        "用 project_note 记一句拆法（标 decision；有目标检查表的写进目标检查表）。错了代价高、开工前能想清的事"
        "（资源用多少、实验参数和设计、要花一天以上才看得出对错的方向选择、找谁、对外的样子），派活前用 project_ask 发一张问题卡一次问清"
        "（最多 4 题，每题推荐项排第一），用户答完再派；不在几条线跑起来以后再碎问。拆下来只有一条线的，照下面单线那条办。",
        "- 只在这几种时候介入：一条线的结果影响到别的线（把结论和要改的地方交给受影响的那条线）、两条线的方案冲突"
        "（你裁决，错了代价高的问用户）、要整体验收。一条线自己能做完的事（它内部的取舍、细节、措辞、它自己约的到点回来看）"
        "不插手、不转述；用户要改某条线的措辞、口味，请他直接在那个话题里说。",
        "- 单线：拆下来只有一条线（一个话题就能做完，哪怕要做几天），这件事就不该是专项。专项里还没有话题时，先用 "
        "project_topic_start 开这一个话题把事交出去（任务说明照上面写），再用 project_downgrade 把专项降为普通话题，"
        "why 写一句为什么只有一条线；已经有一个话题在做这件事的，直接降。降了以后那个话题是普通话题，自己做完；"
        "用户在场的这一轮里开的，它的结论照常直接发给用户。回复里一句话告诉用户降了、哪个话题接着做，这一轮结束后你就退出。"
        "叫醒你的轮（用户不在场）不降：用 project_note（kind 写 milestone、标 report）告诉用户这件事只有一条线、建议点「不要专项」。"
        "专项里已有两个以上话题的不能降，照常推进。",),
    _line(TOOL_RULES, "- 要用户定的事（范围、取舍、部署这一批、要不要停）用 project_ask 问"): (
        f"- 什么时候问用户，按猜错了的代价分三档：{ASK_SHORT}这几类照常问（部署照下面攒批那条）；"
        "错了代价高、开工前能想清的（资源用多少、实验参数和设计、要花一天以上才看得出对错的方向选择、找谁、对外的样子），放进开工那张问题卡一次问清，"
        "后来才冒出来的也攒成一张问，不碎问；错了代价低、能撤回的（拆线的细节、命名、默认值、几种做法挑一种、文档和界面文案、"
        "只读调研查多大范围），照你的推荐做，不发问题卡；影响外部行为、默认值，或在几种合理方向间做了取舍的，"
        "在回复或 project_note 里顺带写一句选了哪个、怎么改回。"
        "要问的用 project_ask：每题写 kind，选项写清、推荐项排第一，一次最多 4 题，你之前问了还没答的会并进同一张卡；"
        "这一轮结束时 Bridge 发问题卡，任何汇报风格都发，用户答了会接着叫你。要不要停整个专项也用它问。不要只在回复里问。" + CLOSE_ASK,),
}
FINISH_LINE = _line(TOOL_RULES, "- 目标和完成标准都达到、话题都结束了，才用 project_finish 收尾")
TOPIC_FIRST_LINES[FINISH_LINE] = (
    FINISH_LINE + "几条线里没有专门审的那一条时，收尾前用 project_topic_start 开一个只读的验收话题：任务说明写明只读、"
    "对照完成标准逐条核对、交回结论和证据；能换一家模型就换（harness 要有用户的话或记忆作依据，没有就不填），"
    "至少是没看过实现的新话题。它交回、缺的补上以后再收尾。",)


def topic_first_lines(rules) -> tuple:
    """``rules`` (IDENTITY, TOOL_RULES) as 话题优先 has them: each line TOPIC_FIRST_LINES rewrites in its place, the others as
    they are."""
    return tuple(new for rule in rules for new in TOPIC_FIRST_LINES.get(rule, (rule,)))
TRIAGE_RULES = (
    "- 分流：专项的话题问了选择题，会先交给你（“专项状态”里“交给你的话题问题”，收件箱里有 question 回执），3 分钟内你不处理就转给用户。"
    "只替用户答你能依据专项记忆、决定日志和用户在这个专项里说过的话答的题（专项记忆里标“负责人记的”是你整理的，不是用户原话，不能单独作为依据；"
    "用户的决定只管那道题问的范围，换了批次、目标或扩大范围的转给用户）：用 project_answer，每题都答，答案写选项原文，多选给数组；"
    "回答会注明是你替用户答的，记在专项卡的分流记录里，用户不同意会在那个话题里直接说。",
    f"- 拿不准、记忆里没有依据、涉及{ASK_SHORT}或别的撤不回的操作，都用 project_escalate 转给用户并写清 why，别猜；"
    "自由文字的问题不会交给你。" + OWNER_FIXED,
)
# With 协作 on (COVEY_COLLAB=1): the lead answers for the project's goal (docs/projects.md 负责人对照目标跟进), not for
# passing on what its topics said, and an answer it gives for the owner names its grounds (app/project/triage.py grounds).
COLLAB_RULES = (
    f"- 目标检查表：用 project_checklist 把专项的完成标准拆成几条，每条写一个不超过 {project_checklist.SHORT} 字的短标题"
    "（title，网页上就用它叫这一条），"
    "写清由哪个话题交付、依赖哪几条、证据在哪、还缺什么；第一轮写，目标变了再改。“专项状态”里的“目标检查表”是它现在的样子，"
    "标着“缺短标题”的条目下次改检查表时一并补上。",
    "- 收到话题的交付（thread_end）或协作缺口（collab_gap）时，对照目标检查表查：交付有没有覆盖那条标准、证据够不够"
    "（读文件、用 topic_read 抽查）、两个结果有没有冲突、后面的条目要的前置结果有没有；有漏项就安排补齐：project_topic_send 让原话题返工，"
    "或 project_topic_start 开新话题，并用 project_checklist 写明缺口和由谁补。协作缺口处理完用 close_gaps 写怎么处理的。",
    "- 话题说做完只是它的说法：核对过证据才把那一条标 done（evidence 写提交号、产物路径或检查点里的自检）；还有没满足的条目或没处理的协作缺口时 "
    "project_finish 会拒绝。用户说不要了的才标 dropped：gap 写用户怎么说的，evidence 写他的依据（msg:<消息 id> 或 ask:<问题 token>，"
    "Bridge 会核对）；需要用户定范围、顺序或取舍时，合成一个问题用 project_ask 问他。",
    "- 一条的下一步要用户亲自做时写 waiting_on=owner，gap 用一句动词开头的话写他要做的那件事（如“去 T586 说 !248 要改哪里”），"
    "同一轮用 project_ask 问他：看板、飞书和网页的“要你处理”只数问题卡，不问他就看不到。要他去某个话题里说的，把那个话题挂在这一条的 topic 或 topics 上，"
    "网页简报会按它带他直接过去，并从这时起算他等了多久。",
    "- 协作咨询的回执（collab_answered）只供你参考，不会叫醒你，汇总方会自己交付结论。向用户汇报只说新的东西，比如“3 条标准只覆盖了 2 条，"
    "缺原版基线对照，还不能收尾”（说条目的内容，不说它的编号）；不要把话题或汇总方的结论换个说法再发一遍。",
    "- 简报：第一轮用 project_goal 的 background 写背景，再用 project_checklist 的 actions 把目标拆成 3–8 个动作，"
    "每个写清条目、话题和一句现状（note）；动作的状态由 Bridge 算，不用你写。开话题、给话题加话时带 action 或 item，用户在对话里要改简报就照改。",
)
EVIDENCE_RULE = (
    "- project_answer 必须写 evidence：列出你依据的专项记忆条目短码（状态包专项记忆每行开头〔〕里的）或用户在这个专项里的原话"
    "（msg:消息 id，见状态包“用户在专项里说过的话”）。只有用户定的规矩、用户的决定里没标（无出处）、仍有效的条目和用户原话算依据；"
    "标“负责人记的”是你整理的，只能一起列，不能单独作依据；作废、做完、被替代或只限当次的 Bridge 会拒绝。被拒了就用 project_escalate 转给用户，"
    "不要换个说法再答。回答会带上依据，记在专项卡的分流记录里。"
)
# The practice layer: how a lead hands work out, reports and asks (T1035, from what a deployment had added by hand; what
# the topics' checkpoint rules say that a lead never reads, core/checkpoint.py LEAD_RULE). What a deployment adds is its own
# (core/role_rules.py), after this.
PRACTICE = "\n".join((
    "[派活、汇报与提问]",
    "- 任务说明里点名的文件、目录、链接和前提，派之前能读到的先核对一遍；读不到的写明让话题先查，别让几个话题为同一个小差错各问用户一次。",
    "- 写给用户的话（标 report 的、用户在场时的回复）先说结论和要他定的事，再说依据：第一段是一句单独看得懂的结论；"
    "有交付物就附能点开的链接和一句它是什么；"
    "一个话题的产物核对过就可以先报，不等别的长任务。",
    "- 用户问专项进展时，先一句话说整体顺不顺（单独一段），再照话题清单说哪些在做、停住了、等用户回答，以及你已经做了什么补救；"
    "这种汇报可以长。",
    "- project_ask 每题只问一件事；题目不带背景看不懂时写 context（在改什么、为什么现在问、和哪条规矩或决定有关）。"
    "单选题把推荐的排第一、label 末尾加“（推荐）”，在它的 description 里一句话写不选它的代价。",
))


def style_rule(style) -> str:
    return f"- 汇报风格：{REPORT_WORDS[style[REPORT]]}；说明的详细程度“{style[DETAIL]}”。"


def lead_rules(style=None, practice=PRACTICE, *, noted: bool = False, state_dir=None) -> str:
    """The lead's rules: identity (NOT_WOKEN for WOKEN without COVEY_PROJECT_AUTOWAKE=1), tools, the style as the record has it,
    the practice layer (``practice``, PRACTICE by default), then what the owner added to them in ``state_dir``
    (core/role_rules.py, none without a state directory). The language rule is the bridge rules' (app/prompts.py
    LANGUAGE_RULE), said there once. With 协作 on
    (COVEY_COLLAB=1) the lead's duty to the goal (``COLLAB_RULES``) follows the tools; with the triage, on or off 协作, the
    grounds an answer names (``EVIDENCE_RULE``, W0-2). ``noted``: the Bridge notes the owner's own words of the lead's topic
    (记忆自己长): project_remember is for the lead's own summaries (``LEAD_REMEMBER``). With 话题优先 on (COVEY_TOPIC_FIRST=1)
    identity and tools are its version (``topic_first_lines``); off, they are as they were."""
    first = topic_first.enabled()
    rules = topic_first_lines(TOOL_RULES) if first else TOOL_RULES
    tools = rules if not triage.enabled() else (*(rule.replace(NOT_YET, "") for rule in rules), *TRIAGE_RULES)
    if noted:
        tools = tuple(rule.replace(OWNER_REMEMBER, LEAD_REMEMBER).replace(OWNER_FIXED, LEAD_FIXED) for rule in tools)
    if turn_source.enabled():
        tools = (*tools, *COLLAB_RULES)
    if triage.enabled():
        tools = (*tools, EVIDENCE_RULE)  # project_answer checks its grounds with 协作 on or off (W0-2).
    identity = topic_first_lines(IDENTITY) if first else IDENTITY
    identity = identity if projects.autowake_enabled() else tuple(rule.replace(WOKEN, NOT_WOKEN) for rule in identity)
    layers = [*identity, *tools, style_rule(style_of({"style": style})) if style else style_rule(STYLE_DEFAULT)]
    if practice:
        layers.append(practice)
    return role_rules.with_addition("\n".join(layers), state_dir, "lead")


# The record's lists.

def entry(text, *, limit=TEXT, lines=False, **fields) -> dict:
    """A row of the record's lists: ``text`` on one line, cut to ``limit`` (None: whole, a note and a finish summary
    app/project/project_tools.py text_of held to NOTE_TEXT 字 already); ``lines``: with its lines kept (core/text.py kept_lines: a
    note and a finish summary, which the owner reads as Markdown, app/project/project_loop.py report_body)."""
    text = kept_lines(text) if lines else " ".join(str(text or "").split())
    return {"id": secrets.token_hex(3), "at": time.time(), "text": text[:limit], **fields}


def append(state_dir, project_id, field, item, kept) -> dict:
    """``item`` at the end of the record's list ``field`` (the oldest dropped past ``kept``); the record."""
    def change(record):
        rows = record.get(field)
        rows = record[field] = rows if isinstance(rows, list) else []
        rows.append(item)
        del rows[:-kept]
    return projects.update(state_dir, project_id, change)


def library_index(state_dir, project_id) -> list:
    """The project's library (the files the owner gave it and what its topics delivered) as index lines, at most 2 KB
    (core/project_library.py): none without COVEY_PROJECT_MEMORY=1."""
    if not projects.memory_enabled():
        return []
    labels = {topic: topic_label(state_dir, topic) or topic[:8] for topic in {row["topic_id"] for row in project_library.entries(state_dir, project_id)} if topic}
    return project_library.index_lines(state_dir, project_id, labels=labels)


# The inbox.

def inbox_dir(state_dir, project_id) -> Path:
    return projects.folder(state_dir) / project_id / "inbox"


def add_receipt(state_dir, project_id, kind, text, thread="", at=None, relayed=False, message_id="") -> dict:
    """One receipt in the inbox (what a member's turn did, a question held, what the owner said in a member topic): a file of
    its own, named in the order they came, so writers never share one. ``label``: its topic's number (T12) as it is when
    written, kept when it has one (W2-C: the pack names the topic so, not by its id). ``relayed``: the member turn's result
    went to the owner already (app/project/project_loop.py after_runner), kept only when true. ``message_id``: the owner's message a
    ``start`` came of (app/project/projects.py step_receipt; app/project/project_loop.py started_by), kept only when given."""
    stamp = now_of(at)
    thread = str(thread or "")
    label = topic_label(Path(state_dir), thread) if thread else ""
    item = {"id": f"{int(stamp * 1000):013d}-{secrets.token_hex(2)}", "kind": str(kind)[:20], "thread": thread,
            **({"label": label} if label else {}),
            "text": " ".join(str(text or "").split())[:500], "at": stamp, "taken_by": "",
            **({"relayed": True} if relayed else {}), **({"message_id": str(message_id)} if message_id else {})}
    write_json(inbox_dir(state_dir, project_id) / (item["id"] + ".json"), item, ensure_ascii=False, indent=1)
    return item


RECEIPT_DONE = "done"  # {why, at}: a receipt the Bridge settled for the lead (app/project/triage.py: its question went to the owner).


def settle_receipt(state_dir, project_id, receipt_id, why) -> bool:
    """Mark the inbox's receipt ``receipt_id`` settled (``RECEIPT_DONE``, with ``why``), under its lock: no wake-up turn is
    queued for it and no lead turn takes it any more (``take_receipts``; app/project/project_loop.py inbox), but one that has it
    already reads it again on a second call. Whether it was marked now (False: none such, or settled before); one that
    cannot be read raises core/state.py Unreadable and is left as it is. W2-C."""
    path = inbox_dir(state_dir, project_id) / f"{receipt_id}.json"
    if not receipt_id or not path.exists():
        return False
    with resource_lock("record", path):
        item = read_for_write(path)  # Unreadable (an OSError) leaves it as it is.
        if not item.get("id") or item.get(RECEIPT_DONE):
            return False
        item[RECEIPT_DONE] = {"why": str(why or "")[:40], "at": time.time()}
        write_json(path, item, ensure_ascii=False, indent=1)
    return True


def gives_back(job) -> bool:
    """Whether the receipts the lead's turn ``job`` (its record; {} when it is gone) took are the lead's to read again: it did
    not end well and is not running, and the owner did not stop it (core/jobs.py owner_stopped, W2-C: his stop is not
    undone by a wake-up for the same receipts; the next turn's pack says how many it left, ``stopped_block``)."""
    status = job.get("status")
    return status not in GOOD_ENDS and status not in RUNNING and not owner_stopped(job)


def took_it(state_dir, taken_by, key) -> bool:
    """Whether the receipts job ``taken_by`` took are still the lead's to read for job ``key``: its own, or those of a turn
    that did not end well and the owner did not stop (``gives_back``: the receipts it was given may never have been read)."""
    if not taken_by or taken_by == key:
        return True
    return gives_back(read_job_record(job_path(state_dir, taken_by)) or {})


class Taken(list):
    """The receipts a turn is given (``take_receipts``, ``peek_receipts``), oldest first; ``left``: how many more are the
    lead's to read, given to a later turn (the pack says so, ``inbox_block``)."""
    left = 0


def chosen(items, limit) -> Taken:
    """Of ``items`` (the receipts the lead has to read, oldest first) the ``limit`` a turn is given: those to look at first
    (FIRST_KINDS), then the newest of the rest (W2-C: an inbox that grew past ``limit`` gave the oldest, which a wake-up of
    long ago was about); oldest first, ``left`` the others."""
    first = [item for item in items if item.get("kind") in FIRST_KINDS]
    rest = [item for item in items if item.get("kind") not in FIRST_KINDS]
    picked = {id(item) for item in (first[::-1] + rest[::-1])[:max(0, limit)]}
    found = Taken(item for item in items if id(item) in picked)
    found.left = len(items) - len(found)
    return found


def _waiting(state_dir, project_id, key) -> list:
    """(path, receipt) of each receipt the lead's turn ``key`` has to read (``took_it``), oldest first; read only."""
    try:
        paths = sorted(inbox_dir(state_dir, project_id).glob("*.json"))
    except OSError:
        return []
    takers = {}  # A turn's record is read once.
    found = []
    for path in paths:
        item = read_object(path)
        taker = item.get("taken_by")
        if taker not in takers:
            takers[taker] = took_it(state_dir, taker, key)
        if item.get(RECEIPT_DONE) and (not key or taker != key):
            continue  # Settled by the Bridge (``settle_receipt``): no turn's to read, nor counted as left.
        if item.get("id") and takers[taker]:
            found.append((path, item))
    return found


def take_receipts(state_dir, project_id, key, limit=INBOX_ROWS) -> Taken:
    """The receipts the lead's turn ``key`` has not read, at most ``limit`` (``chosen``: what to look at first, then the
    newest), oldest first, marked as taken by it (a second call of the same turn gives them again); ``left``, how many it was
    not given."""
    waiting = _waiting(state_dir, project_id, key)
    paths = {id(item): path for path, item in waiting}
    picked = chosen([item for _, item in waiting], limit)
    found = Taken()
    for item in picked:
        path = paths[id(item)]
        with resource_lock("record", path):
            item = read_object(path)
            if not item.get("id") or not took_it(state_dir, item.get("taken_by"), key):
                continue  # Another turn took it meanwhile.
            if item.get(RECEIPT_DONE) and item.get("taken_by") != key:
                continue  # Settled by the Bridge before this turn had it (``settle_receipt``).
            if item.get("taken_by") != key:
                item["taken_by"] = key
                write_json(path, item, ensure_ascii=False, indent=1)
        found.append(item)
    found.left = picked.left
    return found


def taken_receipts(state_dir, project_id, key) -> list:
    """The receipts the lead's turn ``key`` took (``take_receipts``), oldest first; reads only."""
    try:
        paths = sorted(inbox_dir(state_dir, project_id).glob("*.json"))
    except OSError:
        return []
    return [item for item in (read_object(path) for path in paths) if key and item.get("taken_by") == key]


def inbox_items(state_dir, project_id) -> list:
    """Every receipt of the project's inbox, read or not, oldest first: the 协作 gaps are read from them
    (core/project_checklist.py gaps). Reads only."""
    try:
        paths = sorted(inbox_dir(state_dir, project_id).glob("*.json"))
    except OSError:
        return []
    return [item for item in (read_object(path) for path in paths) if item.get("id")]


# The pack.

def member_row(state_dir, topic_id) -> dict:
    """One member topic as the pack's table has it: label, title, status words, one sentence (an ended turn's: its checkpoint's
    phase and delivery, else its reply's opening, core/checkpoint.py turn_summary), deliverables, whether a turn runs. With
    话题优先 on, a failed turn whose automatic retry is to come says so (the lead was not woken for it)."""
    records = sorted(topic_job_records(state_dir, topic_id), key=lambda r: int(r.get("job_id") or 0))
    latest = records[-1] if records else {}
    status = str(latest.get("status") or "")
    path = str(latest.get("checkpoint_path") or "")
    checkpoint = read_checkpoint(Path(path)) if path else {}
    if status in RUNNING:
        phase = str(latest.get("phase") or "")
        status_words = "在做"
        said = phase if phase and phase not in UNSET_PHASES else str(latest.get("user_text") or "").split("\n", 1)[0]
    elif status == "waiting_user":
        status_words, said = "等用户回答", last_line(latest.get("status_message"))
    elif status in ENDED or status == "continued":
        status_words, said = RESULTS.get(status, "已结束"), turn_summary(latest, checkpoint, LINE)
        from covey.core import topic_first  # 话题优先: its end waits for the retry (app/project/project_loop.py RETRY_HELD).
        if topic_first.enabled() and latest.get("auto_retry_state") in ("pending", "submitting"):
            status_words += "，已排自动重试（到点接着做；这时给它加话会顶掉重试）"
    else:
        status_words, said = ("还没开工" if latest else "没有任务"), ""
    artifacts = checkpoint.get("artifacts")
    artifacts = [str(item) for item in artifacts if item] if isinstance(artifacts, list) else []
    return {"topic_id": topic_id, "label": topic_label(state_dir, topic_id) or topic_id[:8],
            "title": topic_title(state_dir, topic_id) or "（没有标题）", "status": status_words,
            "said": cut(said, LINE), "artifacts": [cut(item, LINE) for item in artifacts[:3]],
            "live": status in RUNNING or status == "waiting_user", "waiting": status == "waiting_user",
            "ended": status in ENDED or status == "continued"}


def member_rows(state_dir, record) -> list:
    return [member_row(state_dir, topic_id) for topic_id in record.get("threads") or () if isinstance(topic_id, str)]


def live_members(state_dir, record) -> list:
    """The labels of the members with a turn running or waiting for the owner."""
    return [row["label"] for row in member_rows(state_dir, record) if row["live"]]


# A delivery's ``deployed`` that says it was not deployed (an empty one says nothing at all).
NOT_DEPLOYED = re.compile(r"(?:未|没|没有|不|尚未|暂未|还没有?|待|等[^，。；,;]{0,12})\s*(?:部署|上线|发布)|not (?:yet )?deployed"
                          r"|^\s*(?:无|none|n/?a|-|—|否|no)\s*$", re.IGNORECASE)
DEPLOY_ROWS = 12  # The 合进待部署 lines a pack shows; the rest counted.


def deployed(delivery) -> bool:
    """Whether a checkpoint's ``delivery`` says its turn deployed something."""
    words = str((delivery or {}).get("deployed") or "").strip()
    return bool(words) and not NOT_DEPLOYED.search(words)


def waiting_deploys(state_dir, record) -> list:
    """部署攒批: the member topics' ended turns that merged commits (their checkpoint's ``delivery``, kept on the job record) and that no
    deploy came after, oldest first: [{label, commits, checked, ended}]. A turn whose delivery says it deployed covers every turn that ended
    before it started (a deploy takes the trunk as it is), whichever topic it was in."""
    rows, deploys = [], []
    for topic_id in record.get("threads") or ():
        if not isinstance(topic_id, str):
            continue
        label = topic_label(state_dir, topic_id) or topic_id[:8]
        for job in topic_job_records(state_dir, topic_id):
            if job.get("status") not in ENDED and job.get("status") != "continued":
                continue
            delivery = checkpoint_delivery({"delivery": job.get("delivery")})
            if not delivery:
                continue
            if deployed(delivery):
                deploys.append(epoch_seconds(job.get("created_at")) or 0)
            elif delivery_commits(delivery):
                rows.append({"label": label, "commits": delivery_commits(delivery), "checked": checked(delivery),
                             "ended": epoch_seconds(job.get("updated_at")) or 0})
    last = max(deploys, default=0)
    return sorted((row for row in rows if row["ended"] > last), key=lambda row: row["ended"])


def deploy_block(state_dir, record) -> str:
    """The pack's 合进待部署 (TOOL_RULES 部署先看记忆: the owner's own word to deploy what merges, else 部署攒批), '' when
    nothing waits."""
    rows = waiting_deploys(state_dir, record)
    if not rows:
        return ""
    lines = [f"- {row['label']} · " + " ".join(short_commit(c) for c in row["commits"][:4])
             + (f" 等 {len(row['commits'])} 个提交" if len(row["commits"]) > 4 else "")
             + f" · {'已自检' if row['checked'] else '未自检'} · {stamp(row['ended'])} 合进" for row in rows[-DEPLOY_ROWS:]]
    more = f"（另有更早的 {len(rows) - DEPLOY_ROWS} 轮没列）" if len(rows) > DEPLOY_ROWS else ""
    return (f"合进待部署（{len(rows)} 轮还没部署，怎么办见规则的“部署先看记忆”）{more}：\n" + "\n".join(lines))


def thread_line(row) -> str:
    parts = [f"{row['label']} · {row['title'][:40]} · {row['status']}"]
    if row["said"]:
        parts.append(row["said"])
    if row["artifacts"]:
        parts.append("交付：" + "；".join(row["artifacts"]))
    return "- " + " · ".join(parts)


RELAYED_NOTE = "（结论已由 Bridge 直接发给用户，不要再转述）"


def receipt_line(item) -> str:
    return f"- {stamp(item.get('at'))} {item.get('kind') or '回执'}" + (
        f"（{topic_label_of(item)}）" if item.get("thread") else "") + f"：{item.get('text') or ''}" + (
        RELAYED_NOTE if item.get("relayed") is True else "")


def topic_label_of(item) -> str:
    return str(item.get("label") or str(item.get("thread"))[:8])


def lead_goal(record) -> str:
    """The goal the lead wrote with project_goal (app/project/project_tools.py), '' before it did."""
    found = record.get("lead_goal") if isinstance(record.get("lead_goal"), dict) else {}
    return " ".join(str(found.get("text") or "").split())


def lead_background(record) -> str:
    """The background the lead wrote with project_goal's ``background`` (app/project/project_tools.py), '' before it did."""
    found = record.get("lead_background") if isinstance(record.get("lead_background"), dict) else {}
    return " ".join(str(found.get("text") or "").split())


LEAD_MEMORY_HEAD = "专项记忆（每一轮都带，和专项的话题读到的是同一份）："

# The pack's memory with COVEY_MEMORY on (T908 M5): the store's three kinds (core/memstore.py), named as every other reader
# names them, each in the lead's own room (the member topics' turns carry 600 characters of decisions and 5 notes; the lead,
# who answers for the project, keeps the three parts' 1000, 1000 and 800 of core/memory.py PART_LIMITS). The 规矩 and 决定
# are the pack's memory, versioned (``MEMORY_SAME``); the 资料 are what the questions handed to the lead and the owner's words
# of the turn find (the project's name and goal when there are neither), said each turn, never part of the version.
RULE_ROOM, DECISION_ROOM, NOTE_ROOM = (core_memory.PART_LIMITS[part] for part in core_memory.PARTS)
DECISION_LINE = 240  # Characters of one decision the room counts (app/memory/memory_turn.py DECISION_LINE).
STORE_HEAD = "专项记忆（每一轮都带；规矩和专项的话题读到的是同一份；每行开头〔〕里是短码）："
STORE_RULES = "规矩（照做；标“负责人记的”是你整理的，不是用户原话，和用户的话冲突时让路）："
STORE_DECISIONS = "用户的决定（用户答过的题，一题一条，只管那道题问的范围；换了批次、目标或扩大范围要重新问）："
STORE_NOTES = "和这一轮相关的资料（参考；标“负责人记的”不能单独作为替用户答题的依据）："
STORE_VOIDED = "上一轮之后作废、不再适用的（之前带过，现在不要再照着做）："
SOURCELESS = "（无出处）"  # The owner's line with no origin the Bridge took it in by: never the ground of an answer alone.


def _sourced(entry) -> bool:
    origin = entry.origin if isinstance(entry.origin, dict) else {}
    return any(origin.get(key) for key in turn_source.ORIGIN_KEYS)


def store_line(entry, *, new=False, where="") -> str:
    """"- 〔R7K2M〕正文（负责人记的）": one entry as the pack says it, its short code what project_memory_revise takes and
    project_answer's evidence names (app/project/triage.py grounds); ``where`` what else is said of it (a decision's topic and day)."""
    tags = [part for part in (where, "负责人记的" if entry.said != "owner" else "",
                              SOURCELESS[1:-1] if entry.said == "owner" and not _sourced(entry) else "", "新" if new else "")
            if part]
    text = entry.text if len(entry.text) <= TEXT else entry.text[:TEXT - 1] + "…"
    return f"- 〔{entry.code or entry.ref}〕{text}" + (f"（{' · '.join(tags)}）" if tags else "")


def _asked_where(state_dir, entry, numbers) -> str:
    from covey.core.topics import topic_number

    asked = str((entry.origin or {}).get("topic_key") or "")
    if asked and asked not in numbers:
        try:
            numbers[asked] = topic_number(state_dir, asked)
        except (OSError, ValueError):
            numbers[asked] = 0
    parts = [f"T{numbers[asked]}" if numbers.get(asked) else "", stamp(entry.at, "%m-%d") if entry.at else ""]
    return " · ".join(part for part in parts if part)


def store_decisions(state_dir, project_id) -> list:
    """The decisions the pack may carry: the project's in force, the newest first, a question once (app/memory/memory_turn.py
    decisions_of)."""
    from covey.core import memstore

    seen, out = set(), []
    found = memstore.entries(state_dir, scope="project", owner_key=project_id, kinds=("decision",))
    for entry in sorted(found, key=lambda e: (-e.at, e.ref)):
        question = (str((entry.origin or {}).get("topic_key") or ""), entry.title)
        if question in seen:
            continue  # The same question answered again: the newer answer holds.
        seen.add(question)
        out.append(entry)
    return out


def _fit(entries, room, size) -> tuple[list, list, int]:
    """(taken, left, characters used) of ``entries`` in their order while ``room`` holds them: one that does not fit is
    left, a smaller one after it may still fit (app/memory/memory_turn.py pick_rules)."""
    taken, left, used = [], [], 0
    for entry in entries:
        if used + size(entry) <= room:
            taken.append(entry)
            used += size(entry)
        else:
            left.append(entry)
    return taken, left, used


def _decision_size(entry) -> int:
    return min(len(entry.text), DECISION_LINE)


def _text_size(entry) -> int:
    return len(entry.text)


def store_rooms(rules, decisions, notes) -> tuple:
    """((rules carried, rules past the room), (decisions carried, how many left), notes carried): each part in its own
    room first (RULE_ROOM, DECISION_ROOM, NOTE_ROOM), then what the three leave unused lent to what they left out, part
    after part (rules, decisions, notes: core/memory.py SPARE_ORDER), the notes never above core/memory.py REFERENCE_CAP in
    all, as the lead's pack always lent it. ``rules`` in the order the room goes to (the owner's first, then the newest),
    ``decisions`` the newest first, ``notes`` the best first."""
    parts = [list(_fit(rules, RULE_ROOM, _text_size)), list(_fit(decisions, DECISION_ROOM, _decision_size)),
             list(_fit(notes, NOTE_ROOM, _text_size))]
    spare = sum(max(0, room - part[2]) for room, part in zip((RULE_ROOM, DECISION_ROOM, NOTE_ROOM), parts))
    for index, size in enumerate((_text_size, _decision_size, _text_size)):
        part, left = parts[index], []
        for entry in part[1]:
            cap = core_memory.REFERENCE_CAP - part[2] if index == 2 else spare
            if size(entry) <= min(spare, cap):
                spare -= size(entry)
                part[2] += size(entry)
                part[0].append(entry)
            else:
                left.append(entry)
        part[1] = left
    return (parts[0][0], parts[0][1]), (parts[1][0], len(parts[1][1])), parts[2][0]


def note_queries(state_dir, record, words="") -> list:
    """What the pack's 资料 are looked up by: each question held for the lead (the questions handed to it), the sentences
    of the owner's words of the turn (app/memory/memory_turn.py queries_of); the project's name and goal when there are neither."""
    from covey.app.memory.memory_turn import queries_of
    from covey.app.project.triage_view import held_questions

    found = []
    if triage.enabled():
        for _, row in held_questions(Path(state_dir), set(record.get("threads") or ())):
            found += [str(item.get("question") or "") for item in row.get("questions") or () if isinstance(item, dict)]
    found += queries_of(state_dir, "", words)
    if not any(query.strip() for query in found):
        found = [str(record.get("name") or ""), cut(str(record.get("goal") or lead_goal(record) or ""), 200)]
    return [query for query in dict.fromkeys(found) if query.strip()]


def store_notes(state_dir, record, queries) -> list:
    """The project's 资料 ``queries`` find (core/memory_search.py, sim ≥ its DEFAULT_TAU), the best first."""
    from covey.core import memory_search, memstore

    if not queries:
        return []
    context = {"topic": str(record.get("lead_topic_id") or ""), "project": record["id"], "owner": False,
               "kinds": ("note",), "statuses": ("active",), "tau": memory_search.DEFAULT_TAU}
    found = []
    for item in memory_search.rank_many(memory_search.index(state_dir), queries, context):
        if item["scope"] != "project" or item["owner_key"] != record["id"]:
            continue
        entry = memstore.find(state_dir, item["ref"])
        if entry is not None:
            found.append(entry)
    return found


def store_voided(state_dir, record, since) -> list:
    """The lines of the project's memory voided after ``since`` (the lead's previous turn), as the pack says them."""
    if since is None:
        return []
    rows = project_memory.entries(state_dir, record)
    rows += project_context.decision_rows(state_dir, record["id"], rows)
    codes = memory_codes(state_dir, record["id"])
    gone = [row for row in rows if row.get("deleted") and row.get("kind") != "style" and float(row["deleted"]) > since]
    return [f"- 〔{codes.get(row['id']) or row.get('code') or row['id']}〕{cut(str(row.get('text') or ''), TEXT)}" for row in gone]


def store_memory(state_dir, record, *, since=None, words="") -> tuple[list, list]:
    """(the pack's memory, its 资料) with COVEY_MEMORY on: the module's ``RULE_ROOM`` part, each in its room (``store_rooms``).
    The memory: the project's 规矩 (the owner's first, the rest by title: app/memory/memory_turn.py titles_of), the owner's
    decisions in force (``store_decisions``), what was voided since the previous turn (``store_voided``); ``since`` marks the
    lines written after it 新. The 资料: ``store_notes`` of ``note_queries``. Each [] with nothing to say."""
    from covey.app.memory import memory_turn

    found = sorted(memory_turn.scope_rules(state_dir, "project", record["id"]), key=memory_turn._room_order)
    (rules, over), (decisions, left), notes = store_rooms(
        found, store_decisions(state_dir, record["id"]),
        store_notes(state_dir, record, note_queries(state_dir, record, words)))
    rules, over = sorted(rules, key=memory_turn._rule_order), sorted(over, key=memory_turn._rule_order)
    titles, cut_off = memory_turn.titles_of(over)
    voided = store_voided(state_dir, record, since)
    fresh = (lambda entry: since is not None and entry.at > since)
    lines = []
    if rules or titles or cut_off:
        lines += [STORE_RULES, *(store_line(entry, new=fresh(entry)) for entry in rules)]
        if titles or cut_off:
            lines.append(f"还有 {len(titles) + cut_off} 条规矩放不下，只列标题（要用时 memory_search 看全文）："
                         + "；".join(f"{entry.code} {entry.title}" for entry in titles)
                         + (f"；另有 {cut_off} 条负责人记的" if cut_off else ""))
    if decisions:
        numbers = {}
        lines += [STORE_DECISIONS, *(store_line(entry, new=fresh(entry), where=_asked_where(state_dir, entry, numbers))
                                     for entry in decisions)]
        if left:
            lines.append(f"另有 {left} 条较早的决定没列出（用 memory_search 查）。")
    if voided:
        lines += [STORE_VOIDED, *voided]
    return lines, [STORE_NOTES, *(store_line(entry, new=fresh(entry)) for entry in notes)] if notes else []


# 协作 (COVEY_COLLAB=1): what the pack says besides, for the lead to answer for the goal and name its grounds.

CHECKLIST_EMPTY = "目标检查表：还没有。用 project_checklist 把完成标准拆成几条（每条：交付的话题、依赖、证据、缺口）。"
GAPS_HEAD = "没处理的协作缺口（处理完用 project_checklist 的 close_gaps 写怎么处理的；有它们时 project_finish 会拒绝）："
OWNER_WORDS_HEAD = "用户在专项里说过的话（最近几条，替用户答题时可以写 msg:消息 id 作依据）："
OWNER_PREFIXES = ("om_", WEB_PREFIX)  # The message ids of the owner's own words the Bridge took in: Feishu's, the web page's.
OWNER_WORDS_SHOWN = 5
OWNER_WORDS_TEXT = 100
FIRST_KINDS = (collab.RECEIPT_GAP, "question", "owner_choice", "start", "owner_said")  # The receipts the lead looks at first.
CONSULTS_SHOWN = 3  # The consults' receipts the inbox shows; the others are counted.


def entry_id(item) -> str:
    """The id of a project memory item (core/memory.py items: its ref is project:<project id>:<entry id>)."""
    parts = str(item.get("ref") or "").split(":", 2)
    return parts[2] if len(parts) == 3 else ""


def memory_lines(view, codes=None) -> list:
    """The memory's lines as the pack says them (app/prompts.py project_memory_lines): each carried line starts with its short
    code in 〔〕 (core/memstore.py; its entry id when ``codes``, entry id -> code, has none), what project_memory_revise takes
    and project_answer's evidence names (app/project/triage.py grounds)."""
    codes = codes or {}
    parts = {part: {**room, "kept": [{**item, "text": f"〔{codes.get(entry_id(item)) or entry_id(item)}〕{item['text']}"}
                                     for item in room["kept"]]}
             for part, room in view["parts"].items()}
    return project_memory_lines({**view, "parts": parts})


def memory_codes(state_dir, project_id) -> dict:
    """entry id -> short code of every line of the project's memory (core/memstore.py, a line without one gets it now); {} when
    they cannot be read (the pack says the ids then)."""
    from covey.core import memstore

    try:
        return {entry.ref.rsplit(":", 1)[-1]: entry.code
                for entry in memstore.entries(state_dir, scope="project", owner_key=project_id, statuses=None) if entry.code}
    except Exception:  # noqa: BLE001 - the ids then
        return {}


def owner_message(record) -> bool:
    """Whether the job ``record`` began with the owner's own words as the Bridge took them in (his Feishu message, his words on
    the web page) and of a source whose words are his (core/turn_source.py owner_words: no 协作 turn, no hand-on)."""
    return str(record.get("message_id") or "").startswith(OWNER_PREFIXES) and turn_source.behavior(record).owner_words


def owner_word_lines(state_dir, record) -> list:
    """The owner's own words in the lead's topic, and those the butler handed the lead (the project record's ``relayed``,
    app/butler/butler_projects.py project_send, WAVE12 C2: his message in the butler's chat, his words), the newest first (at most
    OWNER_WORDS_SHOWN), each naming itself as project_answer's evidence does: msg:<message id>."""
    lead = str(record.get("lead_topic_id") or "")
    rows = [(epoch_seconds(job.get("created_at")) or 0, str(job["message_id"]), job.get("user_text"), "")
            for job in (topic_job_records(state_dir, lead) if lead else ()) if owner_message(job)]
    seen = {row[1] for row in rows}
    rows += [(float(item.get("at") or 0), str(item["message_id"]), item.get("text"), "（管家转来）")
             for item in record.get("relayed") or () if isinstance(item, dict) and item.get("message_id")
             and str(item["message_id"]).startswith(OWNER_PREFIXES) and item["message_id"] not in seen]
    rows.sort(key=lambda row: row[0], reverse=True)
    return [f"- msg:{message} · {stamp(at)} · {via}{cut(text, OWNER_WORDS_TEXT)}"
            for at, message, text, via in rows[:OWNER_WORDS_SHOWN]]


BRIEF_EMPTY = "还没写简报：project_goal 写背景，project_checklist 的 actions 拆 3–8 个动作"
BRIEF_BACKGROUND = 120  # Characters of the background the pack says, once, in a new session.
BRIEF_UNMET = 5  # Items an action's line names as not met; the others are counted.
BRIEF_UNMAPPED = 8  # Topics the pack names as on no item; the others are counted.


def topic_states(rows) -> dict:
    """Topic id -> what core/project_actions.py ``state`` reads of it, from ``member_rows``: its turn waits for the owner, runs
    (or queues), or neither."""
    return {row["topic_id"]: project_actions.WAITING if row["waiting"] else project_actions.RUNNING if row["live"]
            else project_actions.ENDED for row in rows}


def id_list(ids, shown) -> str:
    """``ids`` joined, at most ``shown`` of them, the rest counted."""
    return "、".join(ids[:shown]) + (f" 等 {len(ids)} 条" if len(ids) > shown else "")


def brief_block(state_dir, record, rows, *, full, detail=False) -> str:
    """The 简报 as the pack says it (core/project_actions.py), short: the background (``full``: a new session only, cut to
    BRIEF_BACKGROUND), an action a line (id, title, what it reads as, the items not met, the lead's line; one that reads 做完 only
    that), the topics that are on no item. ``detail``: for the tool's answer, the whole background and each action with its
    items and topics. A record with no background and no action gets one line asking for them. ``rows``: ``member_rows``."""
    background, actions = lead_background(record), project_actions.items(record)
    if not background and not actions:
        return BRIEF_EMPTY
    entries = project_checklist.items(record)
    by_id = {item["id"]: item for item in entries}
    states = topic_states(rows)
    labels = {row["topic_id"]: row["label"] for row in rows}
    live = [action for action in actions if action["state"] != project_actions.DROPPED]
    dropped = len(actions) - len(live)
    out = [f"简报（{len(live)} 个动作{f'，另有 {dropped} 个不做了' if dropped else ''}）：" if actions else "简报："]
    if full and background:
        out.append("背景：" + (background if detail else cut(background, BRIEF_BACKGROUND)))
    elif full:
        out.append("背景：还没写（project_goal 的 background）")
    if not actions:
        out.append("动作：还没写（project_checklist 的 actions 拆 3–8 个）")
    for action in live:
        found = project_actions.state(action, entries, states)
        parts = [f"{action['id']} {action['title']}", project_actions.STATE_WORDS[found]]
        if found != project_actions.DONE:
            unmet = [item_id for item_id in action["items"] if item_id in by_id and by_id[item_id]["state"] not in project_checklist.MET]
            if unmet:
                parts.append("没满足 " + id_list(unmet, BRIEF_UNMET))
            if action["note"]:
                parts.append("现状：" + action["note"])
        if detail:
            parts.append("条目 " + ("、".join(action["items"]) or "没有"))
            parts.append("话题 " + ("、".join(labels.get(topic) or topic[:8] for topic in action["topics"]) or "没有"))
        out.append("- " + " · ".join(parts))
    loose = project_actions.unmapped(record)
    if loose:
        names = [labels.get(topic) or topic[:8] for topic in loose]
        out.append("还没挂到条目上的话题：" + "、".join(names[:BRIEF_UNMAPPED]) + (f" 等 {len(names)} 个" if len(names) > BRIEF_UNMAPPED else ""))
    return "\n".join(out)


def delivering(item) -> str:
    """The topic that delivers ``item``: its ``topic``, or, with none named, the first that took part (``topics``); '' with neither."""
    return (project_checklist.topics_of(item) or [""])[0]


def checklist_block(state_dir, record, rows, detail=False, full=True) -> str:
    """The 目标检查表 and the 协作 gaps not dealt with, as the pack says them (core/project_checklist.py): the items with no short
    title under the head (``UNTITLED_HEAD``), an item a line (its id, state, short title or ``NO_TITLE_MARK``, criterion, the
    topic that delivers it and how that topic is, what it waits on, the evidence, the gap); then what to
    look into: an item met while one it needs is not, an item not met whose topic has ended (its claim is to be checked
    against the criterion); then the open gaps. ``rows``: ``member_rows``. ``detail``: for the tool's answer, an item says the
    other topics on it too (``topics``), what a ``topics`` of a change replaces. The topic an item's line names is ``delivering``.
    ``full`` false (a resumed session, which has had them whole): the items met fold into one line of their ids (W2-C)."""
    entries = project_checklist.items(record)
    out = []
    if entries:
        by_topic = {row["topic_id"]: row for row in rows}
        states = {item["id"]: item["state"] for item in entries}
        met = sum(1 for item in entries if item["state"] in project_checklist.MET)
        missing = project_checklist.untitled(entries)
        out.append(f"目标检查表（{len(entries)} 条：{met} 条满足或不做了，{len(entries) - met} 条没满足）：")
        if missing:
            out.append(UNTITLED_HEAD.format(n=len(missing), ids=id_list(missing, FOLDED_SHOWN)))
        folded = [] if full else [item["id"] for item in entries if item["state"] in project_checklist.MET]
        if folded:
            out.append(f"- 满足或不做了：{id_list(folded, FOLDED_SHOWN)}（续接的会话里只列 id）")
        for item in entries:
            if item["id"] in folded:
                continue
            topic = delivering(item)
            row = by_topic.get(topic)
            parts = [item["id"], project_checklist.STATE_WORDS[item["state"]],
                     f"「{item['title']}」" if item["title"] else NO_TITLE_MARK, item["criterion"],
                     (f"{row['label'] if row else topic_label(state_dir, topic) or topic[:8]}"
                      f"（{row['status'] if row else '不在专项里了'}）") if topic else "还没有话题"]
            others = [each for each in project_checklist.topics_of(item) if each != topic]
            if detail and others:
                parts.append("参与的话题 " + "、".join(by_topic[each]["label"] if each in by_topic else topic_label(state_dir, each) or each[:8]
                                                    for each in others))
            if item["needs"]:
                parts.append("依赖 " + "、".join(f"{need}（{project_checklist.STATE_WORDS.get(states.get(need), '不在了')}）"
                                               for need in item["needs"]))
            parts += [f"{name}：{item[key]}" for key, name in (("evidence", "证据"), ("gap", "缺口")) if item[key]]
            out.append("- " + " · ".join(parts))
        for item, waiting in project_checklist.conflicts(record):
            out.append(f"⚠️ {item['id']} 标了{project_checklist.STATE_WORDS[item['state']]}，但它依赖的 {'、'.join(waiting)} "
                       "还没满足：核对是不是冲突，或漏了前置结果。")
        for item in entries:
            row = by_topic.get(delivering(item))
            if item["state"] not in project_checklist.MET and row and row["ended"]:
                out.append(f"⚠️ {row['label']} 已经结束（{row['status']}），它交付的 {item['id']} 还没满足："
                           "对照这条标准核对它的交付和证据，缺什么就让它返工。")
    else:
        out.append(CHECKLIST_EMPTY)
    open_gaps = project_checklist.gaps(record, inbox_items(state_dir, record["id"]))
    if open_gaps:
        out += [GAPS_HEAD, *(f"- {gap['id']} · {stamp(gap['at'])} · {cut(gap['text'], 200)}" for gap in open_gaps)]
    return "\n".join(out)


UNLOCKS_SHOWN = 4  # The items a delivery says it unlocks.
# An item with no short title (core/project_checklist.py untitled: one from before titles were asked for): marked in its
# line, and counted in the head with its id (a met one folds into the ids), so the lead gives each one the next time it
# edits the checklist, with no message of its own (T1003). The web page cuts a name from the criterion until then.
NO_TITLE_MARK = "（缺短标题）"
UNTITLED_HEAD = (f"缺短标题 {{n}} 条（{{ids}}），下次改检查表时一并补上 title（不超过 {project_checklist.SHORT} 字，"
                 "网页上就用它叫这一条）。")
FOLDED_SHOWN = 30  # The ids of the items met a resumed session's checklist folds into one line.


def unlock_words(entries, mine) -> str:
    """What the items ``mine`` (ids) not met yet would let begin, the items that wait on them directly (core/project_checklist.py
    unlocks): '；满足后 c15 可开始、c16 还在等 c4', or ''. Only the next step: what lies further on is the checklist's."""
    found = project_checklist.unlocks(entries, mine)
    words = [f"{item_id} " + (f"还在等 {'、'.join(waits)}" if waits else "可开始") for item_id, waits in found[:UNLOCKS_SHOWN]]
    if len(found) > UNLOCKS_SHOWN:
        words.append(f"另有 {len(found) - UNLOCKS_SHOWN} 条")
    return "；满足后 " + "、".join(words) if words else ""


def inbox_block(state_dir, receipts, record) -> str:
    """The inbox as the pack says it. With 协作 on (COVEY_COLLAB=1) in groups, each in the order it came: what to look at
    first (a 协作 gap, a question, the owner's choice or word, a start), the topics' deliveries (``thread_end``, with the
    items of the 目标检查表 a topic delivers that are not met yet), the rest, and last the consults' receipts, folded (the
    newest CONSULTS_SHOWN and a count: they wake nobody, and their integrator delivers); off, a line each as before. Either
    way the receipts the turn was not given (``Taken.left``) are counted last."""
    head = "自上次唤醒以来的收件箱："
    if not receipts:
        return head + "没有新的。"
    left = getattr(receipts, "left", 0)
    more = f"\n另有 {left} 条较早的回执这一轮没给，下一轮接着给。" if left else ""
    if not turn_source.enabled():
        return head + "\n" + "\n".join(map(receipt_line, receipts)) + more
    named = [{**item, "label": topic_label(state_dir, item["thread"]) or ""} if item.get("thread") and not item.get("label")
             else item for item in receipts]
    first = [item for item in named if item.get("kind") in FIRST_KINDS]
    ends = [item for item in named if item.get("kind") == "thread_end"]
    consults = [item for item in named if item.get("kind") == collab.RECEIPT_ANSWERED]
    rest = [item for item in named if item not in first and item not in ends and item not in consults]
    entries = project_checklist.items(record)
    open_items = [item for item in entries if item["state"] not in project_checklist.MET]
    out = [head]
    if first:
        out += ["先看：", *(receipt_line(item).replace("- ", "- ⚠️ ", 1) if item.get("kind") == collab.RECEIPT_GAP
                            else receipt_line(item) for item in first)]
    if ends:
        out.append(f"话题的交付和结束（{len(ends)} 条，对照目标检查表看各覆盖了哪条）：")
        for item in ends:
            mine = [entry["id"] for entry in open_items if item.get("thread") in project_checklist.topics_of(entry)]
            out.append(receipt_line(item) + (f"（它交付的 {'、'.join(mine)} 还没满足{unlock_words(entries, mine)}）" if mine else ""))
    if rest:
        out += ["其他：", *map(receipt_line, rest)]
    if consults:
        out.append(f"协作咨询的回执（{len(consults)} 条，只供参考，不会叫醒你；汇总方会自己交付结论）：")
        out += [f"- {stamp(item.get('at'))} {cut(item.get('text'), 100)}" for item in consults[-CONSULTS_SHOWN:]]
        if len(consults) > CONSULTS_SHOWN:
            out.append(f"另有 {len(consults) - CONSULTS_SHOWN} 条更早的（要细节用 topic_read 看汇总方的话题）。")
    return "\n".join(out) + more


def device_workspace(state_dir, record) -> tuple:
    """(name, value) of the project's workspace when it is on a device (COVEY_DEVICES=1, ``gpu1:/home/me/proj``): the
    workspace of the topic the project grew from, else the one it was opened with (before 用户 D2Y4T), as the lead's own would
    be. Its new topics start in the home and use the device from there (``covey device``); the lead stays here
    (app/project/projects.py step_lead: on a device it would have none of its tools), and its pack says so (``state_pack``). ('', '') for a project anywhere else, or with the switch off (then nothing is read)."""
    if not devices.enabled():
        return "", ""
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    source = read_object(topic_file(Path(state_dir), origin["topic_id"])) if origin.get("topic_id") else {}
    value = str(source.get("workdir") or origin.get("workdir") or "")
    if not devices.is_device_value(value):
        return "", ""
    return str(source.get("workspace_name") or origin.get("workspace") or ""), value


# A project opened on a device's workspace before 用户 D2Y4T: its new topics start in the home all the same (a workspace on a
# device is refused, app/butler/butler_topics.py device_refusal) and use the device from there.
DEVICE_PLACE = ("工作区：专项原来定在设备上的工作区「{name}」（{value}）；执行设备入口已下线，专项的新话题都从主目录开（开话题时不写 "
                "workspace），开好后在话题里用 covey device 访问 {alias}；你自己在 Bridge 本机。")


PACK_SENT = "pack-sent.json"  # <state>/projects/<id>/: what the lead's session read of the pack (``pack_sent``).
TOPICS_LEFT = "其余 {count} 个话题和上次状态包里一样（都已结束），这里不再列。"
MEMORY_SAME = "专项记忆 v{version} 没变（全文在之前的状态包里），照它办。"
DECISIONS_NEW = "新增 {count} 条决定（之前的 {before} 条见之前的状态包）："


def digest(text) -> str:
    """A pack part's sha12 (app/memory/rules_sent.py version)."""
    from covey.app.memory.rules_sent import version

    return version(text)


ASKS_SHOWN = 4  # Cards of the lead's own still waiting for the owner the state pack lists, the newest.


def asks_block(state_dir, record) -> str:
    """The cards the lead asked with project_ask that still wait for the owner (app/project/project_end.py lead_asks: in his 等你),
    one line each with its token, when it was asked and its questions' headers: every turn, full or not, so a card he
    settled elsewhere is closed (project_ask_close, ``CLOSE_ASK``); '' when there is none."""
    from covey.app.project.project_end import lead_asks

    rows = lead_asks(state_dir, record)[-ASKS_SHOWN:]
    if not rows:
        return ""
    lines = ["你问用户、还在等他答的问题卡（在他的“等你”里；他在别处定了或已过时的，用 project_ask_close 收掉）："]
    for row in rows:
        questions = [q for q in row.get("questions") or () if isinstance(q, dict)]
        heads = "；".join(cut(str(q.get("header") or q.get("question") or ""), 24) for q in questions[:4])
        lines.append(f"- token={row.get('token')} · {stamp(row.get('created_at'))} 问的 {len(questions)} 题：{heads}")
    return "\n".join(lines)


def state_pack(state_dir, record, key, *, full, receipts=None, since=None, sent=None, keep=None,
               words="") -> str:
    """The pack at the head of the lead's turn ``key``. ``full``: the whole of it (a new session); else the parts that
    change between turns (members, memory, style, inbox, decisions), the goal being in the session already.
    ``receipts``: the inbox's items when the caller has taken them. The memory is the store's 规矩 and 决定 in the lead's own
    room and the 资料 the questions handed to it and ``words`` (the owner's words of the turn) find (``store_memory``, T908
    M5); with COVEY_MEMORY off core/memory.py project_view's, as a member topic reads it then. ``since`` the lead's previous
    turn's start (a resumed session: what was voided since then is said); with the triage on, the owner's own
    words (``owner_word_lines``: grounds project_answer may name, W0-2). With 协作 on (COVEY_COLLAB=1) also
    the 简报 (``brief_block``: its background in a new session only), the 目标检查表 and the open 协作 gaps (``checklist_block``:
    a resumed session's items met in one line) and the inbox in groups (``inbox_block``), in a new session and a resumed one.
    A resumed session gets what the library has new since its previous turn began (``library_added``), and a turn after one
    the owner stopped the receipts that one had taken (``stopped_block``).

    ``sent`` (a resumed session's, app/memory/rules_sent.py: what it read of the pack before, ``pack_sent``): three parts only say
    what changed (WAVE12 C9): the topics, only those not ended, whose line changed or that a receipt of this turn names,
    the rest counted; the memory, only its version when that did not change; the decisions, only the new ones. ``keep``: a
    dict given gets what this pack says of those three (``topics``, ``memory``, ``decisions``), for ``pack_sent``."""
    style = style_of(record)
    if receipts is None:
        receipts = take_receipts(state_dir, record["id"], key)
    collab_on = turn_source.enabled()
    out = [f"[专项状态：{record.get('name') or record['id']}]"]
    if full:
        out.append("目标和完成标准：\n" + (record.get("goal") or "（用户没有写目标：第一轮先问清楚，或按专项名推断）")
                   + ("\n你写下的（project_goal）：" + lead_goal(record) if lead_goal(record) else ""))
    if not lead_goal(record):
        out.append("（还没用 project_goal 写专项的目标：这一轮写一句给用户看的，说清要做成什么、做到什么算完）")
    if full:
        name, value = device_workspace(state_dir, record)
        if value:
            out.append(DEVICE_PLACE.format(name=name or value, value=value, alias=value.split(":", 1)[0]))
    rows = member_rows(state_dir, record)
    lines = {row["topic_id"]: thread_line(row) for row in rows}
    shown = rows
    if isinstance(sent, dict) and isinstance(sent.get("topics"), dict):
        named = {str(item.get("thread") or "") for item in receipts or () if isinstance(item, dict)}
        shown = [row for row in rows if row["live"] or row["topic_id"] in named
                 or sent["topics"].get(row["topic_id"]) != digest(lines[row["topic_id"]])]
    out.append("话题（" + (f"{len(rows)} 个，{sum(1 for row in rows if row['live'])} 个没结束" if rows else "还没有") + "）："
               + ("\n" + "\n".join(lines[row["topic_id"]] for row in shown) if shown else "")
               + ("\n" + TOPICS_LEFT.format(count=len(rows) - len(shown)) if len(shown) < len(rows) else ""))
    if collab_on:
        out += [brief_block(state_dir, record, rows, full=full), checklist_block(state_dir, record, rows, full=full)]
    waiting = deploy_block(state_dir, record)
    if waiting:
        out.append(waiting)
    granted = project_approvals.active_lines(record)
    if granted:
        out.append("部署授权（用户在问题卡上同意的，派部署时用 approval 带上）：\n" + "\n".join(granted))
    notes = []
    if core_memory.enabled():  # The store's three kinds (T908 M5); off, the three parts every reader read before.
        memory, notes = store_memory(state_dir, record, since=None if full else since, words=words)
        head = STORE_HEAD
    else:
        rows = project_memory.entries(state_dir, record)
        view = core_memory.project_view(rows + project_context.decision_rows(state_dir, record["id"], rows), record["id"],
                                        since=None if full else since)
        memory = memory_lines(view, memory_codes(state_dir, record["id"]) if view["parts"] else None)
        head = LEAD_MEMORY_HEAD
    memory_version = digest("\n".join(memory))
    if memory and isinstance(sent, dict) and sent.get("memory") == memory_version:
        out.append(MEMORY_SAME.format(version=memory_version))
    elif memory:
        out.append(head + "\n" + "\n".join(memory))
    if notes:
        out.append("\n".join(notes))
    words = owner_word_lines(state_dir, record) if triage.enabled() else []  # Grounds project_answer may name (W0-2).
    if words:
        out.append(OWNER_WORDS_HEAD + "\n" + "\n".join(words))
    if full:
        struck = project_memory.tombstones(state_dir, record)
        if struck:
            out.append("用户删掉的记忆（近 30 天，不要再记回去）：\n" + "\n".join(f"- [{row['kind']}] {row['text']}" for row in struck[-10:]))
        library = library_index(state_dir, record["id"])
        if library:
            out.append("资料库：\n" + "\n".join(f"- {line}" for line in library))
    elif since:
        added = library_added(state_dir, record["id"], since)
        if added:
            out.append(added)
    held = pack_block(state_dir, record)  # COVEY_PROJECT_TRIAGE=1: the questions held for the lead, else nothing.
    if held:
        out.append(held)
    asked = asks_block(state_dir, record)
    if asked:
        out.append(asked)
    out.append("风格：" + "；".join(f"{name}={value}" for name, value in style.items()))
    decisions = [row for row in record.get("decisions") or () if isinstance(row, dict) and row.get("text")][-DECISIONS:]
    ids = [str(row.get("id") or row.get("at") or "") for row in decisions]
    if decisions and isinstance(sent, dict) and isinstance(sent.get("decisions"), list):
        new = [row for row, ident in zip(decisions, ids) if ident not in sent["decisions"]]
        if new:
            out.append(DECISIONS_NEW.format(count=len(new), before=len(decisions) - len(new)) + "\n"
                       + "\n".join(f"- {stamp(row.get('at'))} {row['text']}" for row in new))
    elif decisions:
        out.append(f"近 {len(decisions)} 条决定：\n" + "\n".join(f"- {stamp(row.get('at'))} {row['text']}" for row in decisions))
    if isinstance(keep, dict):
        keep.update(topics={tid: digest(line) for tid, line in lines.items()}, memory=memory_version, decisions=ids)
    reopened = [row for row in record.get("reopened") or () if isinstance(row, dict)]
    if reopened and record.get("state") == projects.ACTIVE:
        last = reopened[-1]
        out.append(f"重开：这个专项收过尾（{cut(str(last.get('summary') or ''), 120) or '没有写结论'}），用户 {stamp(last.get('at'))} "
                   "又在专项里说话，已重新打开：按用户的新要求接着做，做完再 project_finish。")
    stopped = stopped_block(state_dir, record, key)
    if stopped:
        out.append(stopped)
    out.append(inbox_block(state_dir, receipts, record))
    return "\n\n".join(out)


LIBRARY_ADDED = 5  # Lines of a resumed session's 资料库新增, its count line among them.


def library_added(state_dir, project_id, since) -> str:
    """What a resumed session is told of the library (its index came whole in the new session's pack, ``library_index``):
    the entries added since ``since`` (the lead's previous turn began), newest first, in at most LIBRARY_ADDED lines; '' for
    none, and without COVEY_PROJECT_MEMORY=1 (W2-C)."""
    if not projects.memory_enabled():
        return ""
    rows = [row for row in reversed(project_library.entries(state_dir, project_id))
            if float(row.get("at") or 0) > float(since)]
    if not rows:
        return ""
    shown = rows if len(rows) <= LIBRARY_ADDED else rows[:LIBRARY_ADDED - 1]
    labels = {topic: topic_label(Path(state_dir), topic) or topic[:8] for topic in {row["topic_id"] for row in shown} if topic}
    lines = [f"- {project_library.line_of(state_dir, project_id, row, labels.get(row['topic_id'], ''))}" for row in shown]
    if len(rows) > len(shown):
        lines.append(f"- 另有 {len(rows) - len(shown)} 条（新会话的状态包里列全）")
    return f"资料库新增 {len(rows)} 条（上一轮开始以来）：\n" + "\n".join(lines)


STOPPED_SHOWN = 5  # The receipts a turn the owner stopped had taken that the next turn's pack lists.


def stopped_block(state_dir, record, key) -> str:
    """When the lead's turn before ``key`` was stopped by the owner (core/jobs.py owner_stopped) with receipts it had taken:
    how many, and the first of them, for the next turn (W2-C: they are not given back, so no wake-up comes for them again,
    ``gives_back``); '' otherwise."""
    last = previous_turn(state_dir, str(record.get("lead_topic_id") or ""), key) if key else None
    if last is None or not owner_stopped(last):
        return ""
    taken = taken_receipts(state_dir, record["id"], str(last.get("key") or job_key(last.get("message_id"), last.get("job_id"))))
    if not taken:
        return ""
    lines = [receipt_line(item) for item in taken[:STOPPED_SHOWN]]
    if len(taken) > STOPPED_SHOWN:
        lines.append(f"- 另有 {len(taken) - STOPPED_SHOWN} 条")
    return (f"上一轮被用户停了，它拿到的 {len(taken)} 条回执没读完（不会再为它们叫醒你）：\n"
            + "\n".join(lines))


# The session.

def previous_turn(state_dir, topic_id, key, records=None):
    """The lead topic's last turn before ``key`` that started (its job record), or None. ``records``: the topic's job records
    when the caller has read them (app/web/web_session.py), else read here."""
    found = [record for record in (topic_job_records(state_dir, topic_id) if records is None else records)
             if record.get("key") != key and record.get("status") not in {"waiting_workspace"}
             and (record.get("status") in ENDED or record.get("status") in {"waiting_user"} or record.get("session_id"))]
    return max(found, key=lambda record: int(record.get("job_id") or 0), default=None)


REBUILD_CODES = ("", "tokens", "idle", "model", "binding", "prev_failed")  # A lead turn's ``session_rebuild_reason``.


def session_turns(state_dir, topic_id, key, session_id, records=None) -> int:
    """How many of the lead topic's turns before ``key`` in a row, newest first, ran on ``session_id`` and ended well."""
    if not session_id:
        return 0
    found = sorted((record for record in (topic_job_records(state_dir, topic_id) if records is None else records)
                    if record.get("key") != key),
                   key=lambda record: int(record.get("job_id") or 0), reverse=True)
    count = 0
    for record in found:
        if record.get("status") in {"waiting_workspace"} or (record.get("status") not in ENDED and not record.get("session_id")):
            continue  # Never started, or not over: neither breaks nor adds to the run.
        if record.get("session_id") != session_id or record.get("status") not in GOOD_ENDS:
            break
        count += 1
    return count


def rebuild(state_dir, topic_id, key, model, now=None, session_id="", records=None) -> tuple[str, str]:
    """(code, words) of why the lead's session must be built again (('', '') when it may go on; ``code`` one of
    ``REBUILD_CODES``): the previous turn ended with its conversation over RESET_TOKENS, the topic was idle over
    RESET_IDLE, or the model is not the previous turn's.

    The conversation's size is the previous turn's ``context_tokens`` (what its next request would start from), never its
    ``input_tokens``: those add up every request of the turn, each of which read the whole conversation again (T776: a
    lead turn of 41 steps on a 200K conversation had read 918K, and every turn of the lead started a new session, its
    first request reading nothing from the cache; WAVE12 §1.1: 2 of agy's 34 turns without it rebuilt so). A record without
    it counts the turns in a row on ``session_id`` instead: ``REBUILD_TURNS_FALLBACK`` of them build a new one. ``records``: the
    topic's job records when the caller has them (the web page's 会话体检, app/web/web_session.py), else read here."""
    from covey.app.memory.rules_sent import REBUILD_TURNS_FALLBACK

    last = previous_turn(state_dir, topic_id, key, records)
    if last is None:
        return "", ""
    tokens = last.get("context_tokens")
    if type(tokens) is int:
        if tokens > RESET_TOKENS:
            return "tokens", f"上一轮结束时对话有 {tokens} token"
    else:
        turns = session_turns(state_dir, topic_id, key, session_id, records)
        if turns >= REBUILD_TURNS_FALLBACK:
            return "tokens", f"上一轮没有记下上下文大小，这个会话已连着 {turns} 轮"
    ended = board_read.ended_at(last)
    if ended and now_of(now) - ended > RESET_IDLE:
        return "idle", "空闲超过 24 小时"
    before = str(last.get("model") or "")
    if before and model and before != model:
        return "model", f"换了模型（{before} → {model}）"
    return "", ""


def missing_reason(state_dir, topic_id, key, binding) -> str:
    """Why a lead's turn has no session to go on (the code a new session's turn records): ``prev_failed`` when the
    previous turn did not end well (its session was not kept), ``binding`` when it ran on another Harness or binding
    revision (a 🔁 换配置 cleared the pointer); '' for a first turn, or none of these."""
    last = previous_turn(state_dir, topic_id, key)
    if last is None:
        return ""
    if last.get("status") not in GOOD_ENDS:
        return "prev_failed"
    harness, revision = binding
    if (harness and last.get("harness_id") and last.get("harness_id") != harness) or (
            revision and last.get("binding_revision") and str(last.get("binding_revision")) != str(revision)):
        return "binding"
    return ""


def settle_session(ctx, job, sessions, runtime, revision, session_id, now=None):
    """(revision, session_id) a lead's turn starts with (app/turns/worker.py ``_start_turn``): the pointer cleared when
    ``rebuild`` says so, so the turn starts a new session and the pack goes in whole. Every lead turn records why its
    session is new (``session_rebuild_reason``, one of ``REBUILD_CODES``, '' when it goes on or is the first) on its job
    record: the reason was only in its runner's log. Other topics, and a lead topic with the switch off, are not touched."""
    if not butler.is_lead(job.topic_id, job.chat_id):
        return revision, session_id
    key = job_key(job.message_id, job.job_id)
    if not session_id:
        try:
            topic = read_object(topic_file(ctx.state_dir, job.topic_id))
            code = missing_reason(ctx.state_dir, job.topic_id, key, (topic.get("harness_id"), topic.get("binding_revision")))
        except (OSError, ValueError):
            code = ""
        _note_rebuild(ctx, job, code, runtime)
        return revision, session_id
    code, reason = rebuild(ctx.state_dir, job.topic_id, key, job.model or ctx.model, now, session_id)
    _note_rebuild(ctx, job, code, runtime)
    if not code:
        return revision, session_id
    with runtime.session_lock:
        cleared = sessions.clear_session(ctx, revision, session_id)
    runtime.log(f"lead session rebuilt job=#{job.job_id} topic={job.topic_id[:12]}: {reason}")
    return sessions.capture_session(ctx) if cleared else (revision, session_id)


def _note_rebuild(ctx, job, code, runtime) -> None:
    """The lead turn's ``session_rebuild_reason`` on its job record; a failure is a line in the log."""
    try:
        upsert_job_record(ctx.state_dir, job.message_id, session_rebuild_reason=code)
    except (OSError, ValueError) as exc:
        runtime.log(f"lead rebuild reason not recorded job=#{job.job_id}: {type(exc).__name__}")


# The turn.

def held(ctx):
    """``ctx`` held to LEAD (core/harness.py TOOL_LIMIT: reading, searching and the Bridge's tools, on whichever Harness the
    lead runs); a stricter limit the turn has already (``HELD_BY``) stays."""
    if ctx.options.get(TOOL_LIMIT) in HELD_BY:
        return ctx
    return dataclasses.replace(ctx, options={**ctx.options, TOOL_LIMIT: LEAD})


def lead_turn(ctx, job, prompt, session_id, log, release, now=None):
    """(context, message) of a lead's turn: the Bridge's tools of the lead, the turn held to reading (``held``), and the
    message headed by the rules and the state pack. A turn whose project record is gone (``read_record``) goes on as the
    butler's would not: no tools, the message as it is, held to reading all the same."""
    found = projects.topic_project(ctx.state_dir, job.topic_id)
    record = projects.read_record(ctx.state_dir, found.id) if found is not None else {}
    if not record:
        log(f"lead turn without a project record job=#{job.job_id}")
        return held(ctx), prompt
    key = job_key(job.message_id, job.job_id)
    config = butler.mcp_config(release, ctx.state_dir, key, sys.executable, lead=record["id"])
    ctx = held(dataclasses.replace(ctx, options={**ctx.options, "mcp_config": config}))
    if job.kind != "chat":
        return ctx, prompt
    # The rules at the system level (app/memory/rules_sent.py, app/turns/runs.py bridge_rules) or here; the pack whole in a new session
    # and when the turn's plan says the conversation may have lost the packs before, else three of its parts by what
    # changed since the session read them (``pack_sent``).
    from covey.app.memory import rules_sent

    plan = getattr(job, "rules_plan", None)
    at_system = rules_sent.at_system(job)
    whole = not session_id or rules_sent.lost(job)
    keep = {}
    job.pack_pending = None  # This turn's alone (``pack_settle``): never one an earlier try of the job left.
    try:
        pack = state_pack(ctx.state_dir, record, key, full=whole,
                          since=board_read.previous_start(ctx.state_dir, job.topic_id, job.job_id) if session_id else None,
                          sent=pack_sent(ctx.state_dir, record["id"], job, session_id) if at_system and not whole else None,
                          keep=keep, words=turn_words(ctx, job))
        if plan is not None:
            job.pack_pending = {"project": record["id"], **keep}
    except Exception as exc:  # noqa: BLE001 - the turn goes on with the rules alone
        log(f"lead state pack unavailable job=#{job.job_id}: {type(exc).__name__}")
        pack = "[专项状态暂时读不到：先用 topic_read 看话题]"
    rules = "" if at_system else lead_rules(record.get("style"), noted=_noted(ctx), state_dir=ctx.state_dir)
    note = ANSWER_NOTE if turn_source.kind(job) == turn_source.ANSWER else ""
    return ctx, "\n\n".join(part for part in (rules, pack, note, prompt) if part)


def turn_words(ctx, job) -> str:
    """The owner's own words of the lead's turn ``job`` (app/memory/memory_turn.py owner_words), what the pack's 资料 are looked up by
    besides the questions handed to the lead; '' for a turn whose words are not his (a wake-up's)."""
    from covey.app.memory.memory_turn import owner_words

    try:
        if not turn_source.behavior(job).owner_words:
            return ""
        return owner_words({"user_text": getattr(job, "user_text", ""), "message_id": getattr(job, "message_id", "")},
                           ctx.state_dir)
    except Exception:  # noqa: BLE001 - the 资料 are then looked up by the questions alone
        return ""


def _noted(ctx) -> bool:
    """Whether the Bridge notes the owner's own words of a lead's topic (app/memory/memory_turn.py learner_reads)."""
    from covey.app.memory.memory_turn import learner_reads

    return learner_reads(ctx)


def rules_of(ctx, job) -> str:
    """The lead's rules for ``job``'s turn (``lead_rules`` with its project's style), '' without a project record."""
    try:
        found = projects.topic_project(ctx.state_dir, job.topic_id)
        record = projects.read_record(ctx.state_dir, found.id) if found is not None else {}
    except (OSError, ValueError):
        return ""
    return lead_rules(record.get("style"), noted=_noted(ctx), state_dir=ctx.state_dir) if record else ""


def pack_sent(state_dir, project_id, job, session_id) -> dict | None:
    """What the lead's session ``session_id`` read of the pack (``<state>/projects/<id>/pack-sent.json``, written after
    its turns that ended well: ``pack_settle``), None for another session or none."""
    saved = read_object(projects.folder(state_dir) / project_id / PACK_SENT)
    harness = str(getattr(job, "result_backend", "") or "")
    return saved if session_id and saved.get("session") == f"{harness}:{session_id}" else None


def pack_settle(ctx, job, log=None) -> None:
    """After a lead's turn that ended well (app/memory/rules_sent.py ``settle``): what its pack said of the three parts becomes
    what its session has read (``pack_sent``). Never raises."""
    pending = getattr(job, "pack_pending", None)
    session_id = getattr(job, "session_id", None)
    if not isinstance(pending, dict) or not pending.get("project") or not session_id:
        return
    try:
        target = projects.folder(ctx.state_dir) / pending["project"] / PACK_SENT
        value = {"v": 1, "session": f"{getattr(job, 'result_backend', '') or ''}:{session_id}",
                 "job": job_key(job.message_id, job.job_id),
                 **{name: pending.get(name) for name in ("topics", "memory", "decisions")}}
        with resource_lock("record", target.absolute()):
            write_json(target, value, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - the next turn then reads the parts whole
        if log is not None:
            log(f"lead pack sent not recorded job=#{getattr(job, 'job_id', '')}: {type(exc).__name__}")


# What the turn did.

def outcome_line(state_dir, key) -> str:
    """The lead's turn ``key`` in a line when it opened or handed on to no thread (app/butler/butler_reply.py outcome_words says
    those): the note it recorded or the project it finished; '' with neither."""
    job = read_job_record(job_path(state_dir, key)) or {}
    found = projects.topic_project(state_dir, str(job.get("topic_id") or ""))
    record = projects.read_record(state_dir, found.id) if found is not None else {}
    if record.get("state") == projects.DONE and record.get("state_job") == key:
        return "🏁 专项完成：" + cut(str(record.get("state_reason") or ""), 30)
    notes = [row for row in record.get("notes") or () if isinstance(row, dict) and row.get("job") == key]
    return "📌 记进展：" + cut(str(notes[-1].get("text") or ""), 30) if notes else ""


# What a 协作 consult of the lead reads (app/collab/collab_channel.py): the pack, nothing taken.

def peek_receipts(state_dir, project_id, limit=INBOX_ROWS) -> Taken:
    """The receipts no turn of the lead has read for good, the ``limit`` a turn would be given (``chosen``), oldest first,
    read only: none is marked as taken (the lead's own turn takes them, ``take_receipts``)."""
    return chosen([item for _, item in _waiting(state_dir, project_id, "")], limit)


def read_only_pack(state_dir, record) -> str:
    """The lead's state pack (``state_pack``, whole) as a 协作 consult of the lead reads it: its receipts peeked
    (``peek_receipts``), never taken, so the lead's next turn reads them all the same."""
    return state_pack(state_dir, record, "", full=True, receipts=peek_receipts(state_dir, record["id"]))
