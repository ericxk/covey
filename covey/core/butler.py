"""The butler (管家) (docs/butler.md): the owner's private chat with the bot, at its top level, talks to one
long-lived Claude Code session. It answers by itself, or with the Bridge's tools it opens a topic, hands the message to
a topic, forks one, or answers a topic's choice question for the owner. Topics keep working as before; a reply in a
topic's thread still goes to that topic. With COVEY_BUTLER=0 the chat is as it was before the butler: each top-level
message opens a topic.

The deployment alone decides it (``enabled``): on unless COVEY_BUTLER=0. The private chat mode the owner once picked in
the settings (main-thread.json ``mode``, 私聊顶层的消息) is retired (docs/legacy.md): a file that has it loads, it
is not read.

The names every part shares: the switch, the butler's topic id, and its tool channel's entry and environment
(core/butler_requests.py carries the calls, core/butler_tool_specs.py names the tools). Standard library only (with
core/metrics.py, itself standard library only): the MCP server (bin/covey_butler_mcp.py) imports this module.
"""
from __future__ import annotations

import dataclasses
import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from covey.core.attachments import KEPT_NAME
from covey.core.roster import BUTLER_ORDER
from covey.core import env as cenv
from covey.core import butler_tracks, collab, metrics, projects, topic_first

ENV = "COVEY_BUTLER"
MCP_SERVER = "bridge"  # The MCP server's name in the butler's session: its tools are mcp__bridge__<tool> in Claude Code.
# The butler's Harness when its settings name none (core/butler_settings.py Settings.harness) and it can run it: the first
# of the roster's butler order (core/roster.py BUTLER_ORDER, ``butler_rank``); else the first enabled Harness of that order
# that takes the Bridge's tools (core/harness.py HarnessCapabilities.bridge_tools, app/butler_harness.py). Any of those may
# be chosen on the 设置 card. A model saved with no Harness named before ``model_harness`` (2026-12) is this one's.
HARNESS = BUTLER_ORDER[0]
MCP_ENTRY = "bin/covey_butler_mcp.py"  # Relative to the release the Bridge runs from.
STATE_ENV = "COVEY_BUTLER_STATE"  # Tells the MCP server the Bridge's state directory.
JOB_ENV = "COVEY_BUTLER_JOB"  # The key of the butler job whose session runs the server; the Bridge checks it.
LEAD_ENV = "COVEY_PROJECT_LEAD"  # The project's id, in the session of that project's lead only: it lists the lead's tools.


# The owner's settings (core/butler_settings.py).
SETTINGS_FILE = "main-thread.json"


def _switch() -> str:
    return cenv.get(ENV, "").strip()


def available() -> bool:
    """Whether this deployment lets the butler run: unless COVEY_BUTLER=0. Then the web page's 设置 has
    its 管家 section, the butler's workers run and the chat's top level talks to it (``enabled``)."""
    return _switch() != "0"


def enabled() -> bool:
    """Whether the butler is on: ``available``, the one switch since the private chat mode was retired. With it off
    nothing of the butler happens and the chat works as before it; its records stay."""
    return available()


def butler_topic_id(chat_id: str) -> str:
    """The id of the butler's topic in the owner's private chat ``chat_id``: hex like every topic id
    (app/topics.py Topics.target takes [0-9a-f]{16,128} only), and no message's alias, so no event routes to it.
    Slot 0 of the family (core/butler_tracks.py): the other slots' ids are ``track_topic_id``."""
    return butler_tracks.root_topic_id(chat_id)


# A butler message with no words of its own (a forward, a card, a file, a bare link) waits this long for the
# owner's words before its turn starts (app/butler/butler.py Butler.hold_for); the card says so.
HOLD_SECONDS = 30
HOLD_STATUS = f"收到，等你说要做什么（最多 {HOLD_SECONDS} 秒）"
# In the 话题区 layout a butler turn's task card goes out (in the owner's message's thread) only once it has run
# this long (core/placement.py Row.quiet): most turns end before, with no thread opened.
CARD_AFTER = 90


def is_butler_topic(topic_id, chat_id) -> bool:
    """The one predicate: whether ``topic_id`` is the butler's topic in ``chat_id`` (butler_topic_id), whether
    or not the switch is on now. Only app/butler/butler.py Butler.keep_topic writes that topic's topic.json, with
    ``main_thread: true``, so for every record the product writes this says the same as that flag.
    The family (core/butler_tracks.py): with COVEY_BUTLER_TRACKS=1 the topics of slots 1..4 count too, each a track of the
    butler; with it off only slot 0, as before. A project's lead topic (core/projects.py, COVEY_PROJECTS=1) is of
    the family too (``is_lead``). The call sites that mean the root alone ask ``is_butler_root``."""
    if not topic_id:
        return False
    return butler_tracks.track_of(topic_id, str(chat_id or "")) is not None or is_lead(topic_id, chat_id)


def is_lead(topic_id, chat_id) -> bool:
    """Whether ``topic_id`` is a project's lead topic in ``chat_id`` (core/projects.py is_lead_topic, read from the state
    directory ``configure_state`` set): False with COVEY_PROJECTS off, and in a process with no state directory."""
    return bool(topic_id) and _state is not None and projects.is_lead_topic(_state, topic_id, str(chat_id or "") or None)


def is_butler_root(topic_id, chat_id) -> bool:
    """Whether ``topic_id`` is slot 0, the butler's own topic (butler_topic_id), the switch of the tracks aside:
    the one whose session the tracks fork, whose snapshot and settings are the butler's."""
    return bool(topic_id) and topic_id == butler_topic_id(str(chat_id or ""))


def is_butler_root_or_track(topic_id, chat_id) -> bool:
    """Whether ``topic_id`` is the pure butler root or any of its parallel tracks (slots 0..SLOTS),
    strictly excluding project lead topics (unlike ``is_butler_topic``)."""
    if not topic_id:
        return False
    return butler_tracks.slot_of(topic_id, str(chat_id or "")) is not None


def page_family(topic_id, chat_id) -> tuple:
    """The topics a page's request on ``topic_id`` looks for its task in: the butler's page names the butler's own topic for
    every track (app/web/web_collect.py folds them into it), so a task on a parallel track is found there too; any other topic
    is itself alone."""
    return butler_tracks.family_ids(chat_id) if is_butler_root(topic_id, chat_id) else (topic_id,)


# What a row's ``role`` is (``Traits.role``): the butler's own topic (slot 0), one of its parallel tracks (slots 1..,
# core/butler_tracks.py), a project's lead, an ordinary topic (a project's member and a group's topic too) and a 咨询通道.
ROLE_BUTLER, ROLE_TRACK, ROLE_LEAD, ROLE_TOPIC, ROLE_CHANNEL = "butler", "butler_track", "lead", "topic", "channel"
# The roles that dispatch rather than work (the butler's family, ``is_butler_topic``): they run with the Bridge's tools on
# a Harness that takes them, ask no question of their own that the 托管 answers and keep no checkpoint of a topic's.
COORDINATORS = frozenset({ROLE_BUTLER, ROLE_TRACK, ROLE_LEAD})


@dataclass(frozen=True)
class Traits:
    """What the butler does differently from a topic (docs/butler.md 和话题的不同), one row each. A True
    field is a topic's way; a False one is ruled out here, whatever else (the Harness, a 代答 topic, a group) may
    rule out too. The call sites ask ``traits``/``traits_of``, never compare topic ids themselves.

    The fields after ``keeps_slot`` are the role's abilities on the web page and in its configuration, one source for
    the Bridge's checks and the page's menus (app/web/web_collect.py ``caps``): what the owner may do to it (pin, rename,
    move, 托管), where its Harness, model and budget are kept and how a change of them reaches a running turn, which
    backup takes over when its model fails, and whether its session is compacted by the Bridge."""

    name: str
    # Its topic: the butler's topic.json has no root message and no T number, whether the switch is on or not.
    switch_config: bool  # 🔁 换配置 on its task cards (app/launch/switch_handoff.py, cards/streaming.py).
    rewind: bool  # ↩️ 回退 on its finished task cards (app/launch/switch_handoff.py can_rewind).
    card_target: bool  # A card that names it can address it (app/topics.py Topics.target), as 换配置 does.
    numbered: bool  # Gets a T number (core/topics.py topic_number).
    top_level: bool  # Answers quoting each message at the chat's top level, not in a thread (core/topics.py).
    listed: bool  # Pinned on the board and listed on 手上的事 (core/board_read.py read, app/panels/overview.py view).
    # Its session: only with the butler on (``enabled``: COVEY_BUTLER not 0).
    own_turn: bool  # Its rules, snapshot and tools open each turn, compacted past compact_tokens (app/butler/butler.py).
    answers_in_place: bool  # The reply is the task card's body, no answer card (app/butler/butler_reply.py answers_in_place).
    lists_supplements: bool  # Its supplements have no receipt card: a stopped or refused card lists them
    # (app/butler/butler_reply.py show_dropped), one not taken gets a line under the owner's message (app/steer/steering.py).
    hold_seconds: int  # A message with no words of its own waits this long for them (app/butler/butler.py hold_for).
    # Its task card is the slim one (cards/streaming.py build_stream_card): no title bar, the body, one status line,
    # and the rest folded in 详情; a card sent before keeps its look (app/clicks/task_card.py StreamingReply.slim).
    slim_card: bool
    wording: tuple  # (topic's phrase, its own) pairs every Bridge text on its cards goes through (``worded``).
    # Where its turns' words go (core/placement.py adds the layout: the butler on or off).
    relays: bool  # A turn the butler started or handed on relays to the chat's top level (app/butler/butler_relay.py).
    has_thread: bool  # It has a thread of its own: its status card (app/panels/status_cards.py), 管家转来 lines in it.
    linkify_body: bool  # T numbers in its task card's body are links to those topics (app/turns/worker.py, topic_links).
    keeps_slot: bool = False  # May take the task slots kept for the butler's and the leads' turns (core/scheduler.py RESERVED).
    role: str = ROLE_TOPIC  # Which of the roles it is (ROLE_*), the butler off or on.
    # Runs only on a Harness that takes the Bridge's tools (core/harness.py bridge_tools): its 换配置 offers no other.
    requires_bridge_tools: bool = False
    # Where its Harness, model and budget are kept (core/model_config_scope.py): "global" main-thread.json, the butler's;
    # "project_override" the butler's unless the lead was given its own; "topic" its topic.json; "none" nothing to change.
    config_layer: str = "topic"
    # How a change of them reaches it while a turn runs (app/binding_switch.py): "global_sync" the setting changes and its
    # topics follow; "defer_or_force" a switch for its next turn or one that stops this turn first; "none" no switch.
    switch_mode: str = "defer_or_force"
    supports_work_mode: bool = True  # A 工作模式 (an extension's) may be chosen for it; the butler and the leads run without.
    bridge_compaction: bool = False  # The Bridge compacts its session past compact_tokens (app/butler/butler.py compact_butler).
    # Which backup takes over when its model fails: "scheduler" the 备用调度模型 (app/turns/scheduler_failover.py), "topic"
    # the 备用池 (core/worker_failover.py), "scheduler_or_topic" the first while it follows the butler's setting, the second
    # once given its own; "none" neither.
    failover_scope: str = "topic"
    allow_question_aside: bool = True  # 不处理 beside 提交回答 on its questions (docs/ui.md U4).
    question_blocks_input: bool = True  # A question waiting holds its queue and the page's input box (core/scheduler.py).
    pinnable: bool = True  # The page's 置顶 (core/topic_pins.py).
    renamable: str = "topic"  # The page's 改名: "topic" its own title, "project" the project's name, "none" none.
    movable: bool = True  # Moved into or out of a project from the page (app/web/web_ops.py topic_move).
    autonomy_target: str = "topic"  # Whose 托管 setting the page changes: "topic" its own, "project" the project's, "none".
    writes_checkpoint: bool = True  # Its turns keep a topic's checkpoint contract and gist (app/turns/runs.py).
    allow_plugin_steer: bool = True  # A plugin may steer words into it (app/plugins/plugin_topic_steer.py).
    can_collab: bool = True  # It may ask or be asked in a 协作 (app/collab/collab_checks.py).
    # Its role is in service: False for a lead its project no longer has (``LEAD_SEALED``), kept as it was: no turn starts in
    # it (app/turns/job_dispatch.py, app/topics.py route_or_refuse, the retries), the page, the board and the butler's lists
    # show none of it, and its notes are only looked at.
    live: bool = True

    @property
    def coordinator(self) -> bool:
        """Whether it is of the butler's family (``COORDINATORS``): the butler, a track or a project's lead."""
        return self.role in COORDINATORS


TOPIC = Traits("topic", switch_config=True, rewind=True, card_target=True, numbered=True,
               top_level=False, listed=True, own_turn=False, answers_in_place=False, lists_supplements=False,
               hold_seconds=0, wording=(), slim_card=False, relays=True, has_thread=True, linkify_body=False)
# What a text written for a topic says on the butler, which is no topic: the private chat's top level. In
# order, the longer phrase first.
WORDING = (("本话题前方", "管家前方"), ("本话题的", "管家的"), ("本话题", "私聊里"))
BUTLER = Traits("butler", keeps_slot=True, switch_config=False, rewind=False, card_target=False, numbered=False,
              top_level=True, listed=False, own_turn=True, answers_in_place=True, lists_supplements=True,
              hold_seconds=HOLD_SECONDS, wording=WORDING, slim_card=True, relays=False, has_thread=False,
              linkify_body=True, role=ROLE_BUTLER, requires_bridge_tools=True, config_layer="global",
              switch_mode="global_sync", supports_work_mode=False, bridge_compaction=True, failover_scope="scheduler",
              allow_question_aside=False, question_blocks_input=False, pinnable=False, renamable="none", movable=False,
              autonomy_target="none", writes_checkpoint=False, allow_plugin_steer=False, can_collab=True)
# A parallel track of the butler (core/butler_tracks.py slots 1..): the butler's ways, but the butler's own topic compacts and
# switches for the family, and a 协作 is the butler's own, never a track's.
BUTLER_TRACK = dataclasses.replace(BUTLER, name="butler_track", role=ROLE_TRACK, switch_mode="none",
                                   bridge_compaction=False, can_collab=False)
# The butler's topic with the butler off now (COVEY_BUTLER=0; its records stay): its topic is still no topic's, but its
# session's ways are gone, so its texts read as a topic's again. The two old predicates, topic.json's flag and the
# switch-gated id check, parted here; this row keeps what each call site did. Nothing runs it: no setting reaches it, no
# backup takes it and no 协作 asks it.
BUTLER_OFF = dataclasses.replace(BUTLER, name="butler_off", own_turn=False, answers_in_place=False, lists_supplements=False,
                               hold_seconds=0, wording=(), slim_card=False, linkify_body=False, bridge_compaction=False,
                               failover_scope="none", switch_mode="none", can_collab=False)
BUTLER_TRACK_OFF = dataclasses.replace(BUTLER_OFF, name="butler_track_off", role=ROLE_TRACK)
# What a text written for a topic says on a project's lead (which lives on its cards, not at the butler's top level):
# "在私聊里再说一下" would send the owner to the butler instead of the lead.
LEAD_WORDING = (("本话题前方", "负责人前方"), ("本话题的", "负责人的"), ("本话题", "这张卡或专项卡里"))
# A project's lead topic (core/projects.py; COVEY_PROJECTS): the butler's ways, as its family member, except that no
# owner's message waits for words (its wake-up turns have none) and its messages point back to its cards rather than
# the private chat's top level. Its configuration follows the butler's setting unless the owner gave it its own, and a
# change of it waits for its turn (or stops it); its session is rebuilt by its Harness, not compacted by the Bridge.
LEAD = dataclasses.replace(BUTLER, name="lead", hold_seconds=0, wording=LEAD_WORDING, role=ROLE_LEAD,
                           config_layer="project_override", switch_mode="defer_or_force", bridge_compaction=False,
                           failover_scope="scheduler_or_topic", renamable="project", autonomy_target="project")
# A lead with the butler off: its own 换配置 still reaches it (no setting of the butler's is in it), no backup or 协作 does.
LEAD_OFF = dataclasses.replace(LEAD, name="lead_off", own_turn=False, answers_in_place=False, lists_supplements=False,
                               wording=(), slim_card=False, linkify_body=False, failover_scope="none", can_collab=False)
# A lead its project no longer has (core/projects.py lead_standing SEALED_LEAD): the lead a group had as a project, kept for the
# group's next lead, and every lead with COVEY_PROJECTS off. Still of the butler's family (no ordinary topic: it is listed
# nowhere, no card names it), but nothing runs in it, nothing reaches it and nothing of it is changed: no setting, no backup,
# no 协作, no 改名 or 托管 of the project's (the group's are the group's own).
LEAD_SEALED = dataclasses.replace(LEAD_OFF, name="lead_sealed", config_layer="none", switch_mode="none", renamable="none",
                                  autonomy_target="none", live=False)
# A 咨询通道 (core/collab.py channel_id, app/collab/collab_channel.py): an ask of a collaboration runs there, in a fork of its
# helper's session, an ordinary topic's turn otherwise; nothing of it is in the chat: no thread, no T number, not on the
# board, no relay, no card names it (its turn has no task card either: core/turn_source.py own_delivery). The page shows
# no item of it and no switch, backup or 协作 of its own reaches it: its helper's do.
CHANNEL = dataclasses.replace(TOPIC, name="channel", switch_config=False, rewind=False, card_target=False, numbered=False,
                              listed=False, relays=False, has_thread=False, role=ROLE_CHANNEL, config_layer="none",
                              switch_mode="none", supports_work_mode=False, failover_scope="none",
                              allow_question_aside=False, question_blocks_input=False, pinnable=False, renamable="none",
                              movable=False, autonomy_target="none", writes_checkpoint=False, allow_plugin_steer=False,
                              can_collab=False)


_state = None  # The process's state directory (``configure_state``): whose records ``is_lead`` reads; None: none.
_real_state = None  # ``_state`` with its links resolved (``traits_at``): a data root reached through a link is the same one.


def configure_state(state_dir):
    """Set the state directory whose records ``is_lead`` reads, in this process (the Bridge and every task runner:
    app/butler/butler.py Butler.configure); None, none. The previous one, to restore."""
    global _state, _real_state
    previous, _state = _state, (Path(state_dir) if state_dir else None)
    _real_state = _state.resolve() if _state is not None else None
    return previous


def run_seconds(job):
    """How long ``job``'s run took, by its timings: its 用时 as every card says it (core/metrics.py run_seconds); None
    when no start is known."""
    return metrics.run_seconds(getattr(job, "timings", None))


def traits(topic_id, chat_id) -> Traits:
    """The row of ``topic_id`` in ``chat_id``: BUTLER, BUTLER_OFF with the butler off (``enabled``: COVEY_BUTLER=0),
    TOPIC for every other (an old front-desk topic too: retired, core/topics.py retired_topic; a
    project's thread too). A track of the butler's (slots 1.. with COVEY_BUTLER_TRACKS on) is BUTLER_TRACK, BUTLER_TRACK_OFF
    with the butler off; a project's lead topic is LEAD, LEAD_OFF with the butler off, LEAD_SEALED once its project has none
    (core/projects.py lead_standing: a group's former lead, every lead with COVEY_PROJECTS off); a 咨询通道 is CHANNEL. A lead
    is found in the state directory ``configure_state`` set (``traits_at`` names one)."""
    if not topic_id:
        return TOPIC
    if collab.is_channel(topic_id):
        return CHANNEL
    row = _lead_row(_state, topic_id, chat_id) if _state is not None else None
    if row is not None:
        return row
    slot = butler_tracks.track_of(topic_id, str(chat_id or ""))  # Not ``is_butler_topic``: it is no lead, and that asks the disk again.
    if slot is None:
        return TOPIC
    if slot:
        return BUTLER_TRACK if enabled() else BUTLER_TRACK_OFF
    return BUTLER if enabled() else BUTLER_OFF


def top_level_topics(chat_id) -> tuple:
    """The topic ids ``traits`` gives a ``top_level`` row in ``chat_id``: the butler's family and the lead each project of the chat
    has, or had before it became a group (LEAD_SEALED); not one whose project's record is gone. Told from the projects' records,
    for a reader that would else ask ``traits``, a stat of topic.json each, of every topic there is."""
    chat = str(chat_id or "")
    records = projects.containers(_state, chat, readonly=True, read=True) if _state is not None else ()
    return (*butler_tracks.family_ids(chat), *(projects.lead_topic_id(chat, record["id"]) for record in records))


def traits_at(state_dir, topic_id, chat_id) -> Traits:
    """``traits`` with the leads read from ``state_dir`` (None: none is a lead), for a caller that has its state directory at
    hand whatever this process configured (app/target_resolver.py); the process's own is ``traits`` itself, reached by
    another path to it too (a link to the data root)."""
    if state_dir is not None and _state is not None and (Path(state_dir) == _state
                                                         or Path(state_dir).resolve() == _real_state):
        return traits(topic_id, chat_id)
    found = (_lead_row(Path(state_dir), topic_id, chat_id) if state_dir is not None and topic_id
             and not collab.is_channel(topic_id) else None)
    if found is not None:
        return found
    row = traits(topic_id, chat_id)
    return TOPIC if row.role == ROLE_LEAD else row  # A lead of the process's state, not of ``state_dir``.


def _lead_row(state_dir, topic_id, chat_id):
    """The row of ``topic_id`` as a project's lead in ``state_dir`` (core/projects.py lead_standing): LEAD (LEAD_OFF with the
    butler off) while its project has one, LEAD_SEALED once it has none; None for a topic that is no lead."""
    standing = projects.lead_standing(state_dir, topic_id, str(chat_id or "") or None)
    if standing == projects.LIVE_LEAD:
        return LEAD if enabled() else LEAD_OFF
    return LEAD_SEALED if standing == projects.SEALED_LEAD else None


def kept_role(state_dir, topic_id, chat_id) -> str:
    """The role ``topic_id`` has by its records whichever switch is off now: the butler's own or one of its tracks by its
    slot (core/butler_tracks.py), a project's lead by its topic.json (core/projects.py topic_project), else its row's
    (``traits_at``). An op refused on the butler's line or on a lead stays refused on one kept from when its switch was on,
    as it did before the rows (``traits`` reads such a topic as an ordinary one)."""
    if is_butler_root(topic_id, chat_id):
        return ROLE_BUTLER
    if is_butler_root_or_track(topic_id, chat_id):
        return ROLE_TRACK
    found = projects.topic_project(Path(state_dir), topic_id) if state_dir is not None and topic_id else None
    if found is not None and found.role == projects.LEAD:
        return ROLE_LEAD
    return traits_at(state_dir, topic_id, chat_id).role


def traits_of(of) -> Traits:
    """``traits`` of a job (its ``topic_id`` and ``chat_id``), a job record or topic.json (a mapping with those
    keys), or a row already looked up. A context has no chat: core/topics.py topic_traits reads its topic.json."""
    if isinstance(of, Traits):
        return of
    if isinstance(of, Mapping):
        return traits(of.get("topic_id"), of.get("chat_id"))
    return traits(getattr(of, "topic_id", ""), getattr(of, "chat_id", ""))


def worded(text: str, of) -> str:
    """``text`` as the butler says it when ``of`` (as ``traits_of`` takes) is the butler's; unchanged
    otherwise. Every text that can reach a butler card or line goes through here."""
    wording = traits_of(of).wording
    if not wording or not isinstance(text, str):
        return text
    for topic, here in wording:
        text = text.replace(topic, here)
    return text


def mcp_config(release: Path, state_dir: Path, job_key: str, python: str, lead: str = "") -> dict:
    """The --mcp-config of a butler job's Claude Code: the Bridge's tools and nothing else. The variables that
    switch on the history tool, the 周期任务 tools and the butler's wording of topic_start (core/butler_tool_specs.py listed) are
    handed on when the Bridge has them. ``lead``: the id of the project whose lead's job it is (COVEY_PROJECTS on): the
    server then lists the lead's tools (project_*) instead (app/project/project_lead.py), with COVEY_COLLAB handed on too (its
    project_checklist and project_answer's evidence, core/butler_tool_specs.py lead_tools) and COVEY_PROJECT_AUTOWAKE
    (whether project_topic_start says a topic's end wakes it). COVEY_TOPIC_FIRST goes to both while it is on (core/topic_first.py:
    the butler's project descriptions, the lead's project_downgrade) and project triage (always on with projects, core/triage.py)
    reads it ("0" unset with 话题优先 on: ``handed_value``), so the server lists what the Bridge runs."""
    env = {}
    handed = {STATE_ENV: str(state_dir), JOB_ENV: job_key,
              "COVEY_HISTORY_CMD": cenv.get("COVEY_HISTORY_CMD", "").strip(),  # HISTORY_ENV
              "COVEY_BUTLER_RULES": cenv.get("COVEY_BUTLER_RULES", "").strip(),  # BUTLER_RULES_ENV
              "COVEY_PROJECTS": cenv.get("COVEY_PROJECTS", "").strip(),  # PROJECTS_ENV: the butler's project tools
              # 话题优先 (core/topic_first.py): handed on whenever set (including 0/off) so the server matches the Bridge.
              "COVEY_TOPIC_FIRST": topic_first.handed_value(),
              "COVEY_PROJECT_TIDY": cenv.get("COVEY_PROJECT_TIDY", "").strip(),  # TIDY_ENV: the butler's projects_tidy
              "COVEY_SCHEDULES": cenv.get("COVEY_SCHEDULES", "").strip()}  # SCHEDULES_ENV: the butler's 周期任务 tools
    if lead:
        handed["COVEY_COLLAB"] = cenv.get("COVEY_COLLAB", "").strip()  # COLLAB_ENV: the lead's project_checklist, evidence
        # AUTOWAKE_ENV: whether project_topic_start may say a topic's end wakes the lead (core/butler_tool_specs.py lead_tools).
        handed["COVEY_PROJECT_AUTOWAKE"] = cenv.get("COVEY_PROJECT_AUTOWAKE", "").strip()
    if lead and projects.enabled():
        handed[LEAD_ENV] = lead
    for name, value in handed.items():
        if value:
            cenv.put(env, name, value)  # Both spellings: the server may be an older release's.
    return {"mcpServers": {MCP_SERVER: {"command": python, "args": ["-B", str(Path(release) / MCP_ENTRY)], "env": env}}}


# A topic's hand-on to the butler (app/butler/butler_asks.py ``message_text``, ``butler_prompt``): its first line, the line
# of what the owner said, and the head of his words whole. Kept beside ``handover_words``, their only reader, so the two
# cannot drift apart.
HANDOVER_HEAD = "↪ {label} 转给管家"
HANDOVER_SAID = "你在 {label} 说："
HANDOVER_WHOLE = "用户在 {label} 的原话全文"
_HANDOVER_FIRST = re.compile(r"↪ (.+) 转给管家")


def handover_words(text) -> str:
    """The owner's words of a hand-on message, as it is worded: his message whole when it is there, else what follows
    ``HANDOVER_SAID``; ``text`` as it is for any other message.

    Read by place, never by searching: only the first line, the owner's line right after it and the whole text right after
    the topic's one-line note are the Bridge's. Everything lower (the background, the notes) and the note itself are a
    model's, which may write lines that look the same. What proves a quote does not read this text at all but the turn's
    ``spoken`` (core/spoken.py)."""
    lines = str(text or "").split("\n")
    first = _HANDOVER_FIRST.fullmatch(lines[0].rstrip())
    if first is None:
        return text
    label = first[1]
    said_head = HANDOVER_SAID.format(label=label)
    said = lines[1].removeprefix(said_head) if len(lines) > 1 and lines[1].startswith(said_head) else ""
    rest = lines[3 if said else 2:]  # After the topic's note.
    if rest and not rest[0]:
        rest = rest[1:]
    if rest and rest[0].startswith(KEPT_NAME):  # His words are in a file that is gone: what the message has of them.
        rest = rest[1:]
    if rest and rest[0].startswith(HANDOVER_WHOLE.format(label=label)):
        quoted = itertools.takewhile(lambda line: line.startswith(">"), rest[1:])
        return "\n".join(line[1:].removeprefix(" ") for line in quoted).strip()
    return said.strip()
