"""带上下文另开话题: opening a topic from another conversation of the owner's, with that conversation to read. One backend for every
entry: the page's ``launch`` (app/web/web_launch.py, ``from_topic``), the butler's topic_fork from its own conversation
(app/butler/butler_topics.py) and a lead's project_topic_fork from its own (app/project/project_tools.py).

- ``source`` checks what is branched from: a topic of the chat, the butler's conversation (its parallel tracks count as
  the one conversation they are to the owner) or the lead's of a project still on. The conversations nobody may go on from (代答,
  直答, a retired topic, a discarded branch, the lead of a group or of a project that ended or has none any more) are refused
  here alone; ``ended`` is what the way back asks too (app/web/web_branch.py).
- ``fields`` is what the opening keeps of it: ``branched_from`` and ``branch`` (to topic.json, app/butler/butler_topics.py
  bind_topic) and ``branch_spec``.
- ``write`` exports the conversation into the new topic once it is bound (app/launch/switch_handoff.py write_branch_handoff:
  ``handoff/from-*.md`` and ``branch-context.json``, which its first turn reads). Nothing is written to the source, and no
  native session is copied, so any Harness may take over from any other.

A finished ordinary topic forked by topic_fork keeps its native session instead (app/butler/forks.py): the butler's and a lead's
session cannot be handed on that way, their rules and tools are theirs."""
from __future__ import annotations

import dataclasses
import logging
import re
from pathlib import Path

from covey.core import butler_tracks, projects
from covey.core.jobs import as_shown
from covey.core.store import directory_store
from covey.core.text import cut
from covey.core.topics import load_topic, topic_number, topic_title

LOG = logging.getLogger(__name__)
TOPIC, BUTLER, LEAD = "topic", "butler", "lead"
KINDS = (TOPIC, BUTLER, LEAD)
TITLE_CHARS = 120
REPOS_MAX = 10
_ID = re.compile(r"[0-9a-f]{16,128}")


@dataclasses.dataclass(frozen=True)
class Source:
    """A conversation a topic may be opened from (``source``): ``key`` its topic id (the butler's own for a track of it),
    ``kind`` one of KINDS, ``project`` a lead's project id, ``declared`` the repositories a topic from it is told of (``repos``),
    ``running`` whether a turn of it runs now."""
    key: str
    kind: str
    number: int | None
    title: str
    project: str
    declared: tuple
    from_seq: int | None
    excerpt: str
    running: bool

    @property
    def name(self) -> str:
        return name_of(self.kind, self.number, self.key)


def name_of(kind, number=None, key="") -> str:
    """What people and models are told the conversation is: 管家对话, 负责人对话, T12, or the start of its id."""
    if kind in (BUTLER, LEAD):
        return "管家对话" if kind == BUTLER else "负责人对话"
    return f"T{number}" if type(number) is int and number > 0 else str(key or "")[:12] or "原话题"


def kind_of(state_dir, chat, topic_id, data) -> str:
    """Which of KINDS the topic ``topic_id`` (its topic.json ``data``) of ``chat`` is; '' for a lead kept only as it was (its
    project became a group, or 专项 is off), which nothing starts from or goes back to."""
    if butler_tracks.slot_of(topic_id, chat) is not None:
        return BUTLER
    standing = projects.lead_standing(state_dir, topic_id, chat)
    if standing == projects.LIVE_LEAD:
        return LEAD
    field = data.get("project") if isinstance(data.get("project"), dict) else {}
    if standing or field.get("role") == projects.LEAD or any(
            topic_id in (str(record.get("lead_topic_id") or ""), str(record.get("former_lead_topic_id") or ""))
            for record in projects.containers(state_dir, chat, readonly=True)):
        return ""
    return TOPIC


def ended(state_dir, chat, lead) -> str:
    """Why nothing is opened from the lead's conversation ``lead`` or goes back to it: its project ended, or its record is gone
    or cannot be read (nobody can tell it is on); '' while the project is on (core/projects.py BINDING)."""
    record = projects.lead_record(state_dir, lead, chat)
    if not record:
        return "原来的专项记录找不到或读不出"
    return "" if projects.state_of(record) in projects.BINDING else "原来的专项已经结束"


def source(state_dir, chat, topic_id, *, from_seq=None, excerpt="") -> Source:
    """The conversation ``topic_id`` of ``chat`` as one a topic may be opened from; ValueError says why not. ``from_seq``: the
    round of it the owner pointed at, ``excerpt``: the words of it the new topic starts from."""
    state = Path(state_dir)
    if not isinstance(topic_id, str) or not _ID.fullmatch(topic_id):
        raise ValueError("原话题编号格式不对")
    if butler_tracks.slot_of(topic_id, chat) is not None:
        # Each track is numbered on its own and the owner sees one conversation: a round's number says nothing in it.
        topic_id, from_seq = butler_tracks.root_topic_id(chat), None
    try:
        data = load_topic(state, topic_id)
    except (OSError, ValueError):
        raise ValueError("原话题不存在或无法读取") from None
    if not isinstance(data, dict) or data.get("chat_id") != chat:
        raise ValueError("原话题不认识，或不在你的私聊里")
    kind = kind_of(state, chat, topic_id, data)
    if not kind:
        raise ValueError("这个负责人对话已经封存，不能再从它另开话题")
    if kind == LEAD and (why := ended(state, chat, topic_id)):
        raise ValueError(f"{why}，不能再从负责人对话另开话题")
    if data.get("proxy"):
        raise ValueError("代答话题不支持带上下文另开")
    if data.get("answer_only"):
        raise ValueError("直答话题不支持带上下文另开话题")
    if str(data.get("retired") or "").strip() or (data.get("main_thread") and kind != BUTLER):
        raise ValueError("已退役的话题不支持带上下文另开话题")
    branch = data.get("branch") if isinstance(data.get("branch"), dict) else {}
    if branch.get("state") == "discarded":
        raise ValueError("已舍弃的支线不支持再带上下文另开话题")
    number, title, project = None, "", ""
    if kind == TOPIC:
        found = topic_number(state, topic_id)
        number = found if isinstance(found, int) and found > 0 else None
        origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
        title = topic_title(state, topic_id) or str(origin.get("title") or "")
    elif kind == LEAD:
        project = projects.topic_project(state, topic_id).id
        title = str((projects.read_record(state, project, readonly=True) or {}).get("name") or "")
    members = butler_tracks.family_ids(chat) if kind == BUTLER else (topic_id,)
    store = directory_store(state / "jobs")
    running = any(as_shown(job).get("status") in {"running", "cancel_requested"}
                  for member in members for _, job in store.query(topic_id=member))
    # Of the butler and a lead only those declared: the ones it merely looked into over the weeks are not this conversation's.
    declared = tuple(repo for repo in data.get("repos") or () if isinstance(repo, dict)
                     and (kind == TOPIC or repo.get("source") == "declared"))
    return Source(topic_id, kind, number, cut(title, TITLE_CHARS), project, declared, from_seq, excerpt, running)


def fields(found: Source, now) -> dict:
    """What the record of an opening keeps of ``found``; ``branched_from`` and ``branch`` (what became of it: app/web/web_branch.py)
    go to the new topic's topic.json. An ordinary topic's says no ``kind``: what every reader of an older record takes it for."""
    return {"branched_from": {"key": found.key, "number": found.number, "title": found.title, "at": now,
                              **({"kind": found.kind} if found.kind != TOPIC else {}),
                              **({"project_key": found.project} if found.project else {}),
                              **({"from_seq": found.from_seq} if found.from_seq else {})},
            "branch": {"state": "exploring", "updated_at": now},
            "branch_spec": {"from_seq": found.from_seq, "excerpt": found.excerpt, "source_running": found.running}}


def repos(found: Source, requested) -> list[dict]:
    """The repositories the new topic is told of: those of ``found`` and those the opening asked for (``requested``), all to
    read, with none of the source's worktrees or what its runs left on them."""
    out: list[dict] = []
    seen: set[str] = set()
    overflow = 0
    for rows, asked in ((found.declared, False), (requested if isinstance(requested, list) else (), True)):
        for repo in rows:
            name = str(repo.get("name") or "").strip() if isinstance(repo, dict) else ""
            if not name or name in seen:
                continue
            seen.add(name)
            if len(out) >= REPOS_MAX:
                overflow += 1
                continue
            if asked and repo.get("mode") == "write":
                LOG.info("branch launch downgraded requested write repo %s to read-only", name)
            path = str(repo.get("path") or "").strip()
            out.append({"name": name, "mode": "read", "source": "declared", **({"path": path} if path else {})})
    if overflow:
        LOG.warning("branch launch exceeded REPOS_MAX=%d; omitted %d extra repository(ies)", REPOS_MAX, overflow)
    return out


def write(state_dir, record) -> None:
    """The conversation the opening ``record`` (``fields``, its ``topic_id`` bound) came from, exported into the new topic."""
    from covey.app.launch.switch_handoff import BranchHandoffSpec, write_branch_handoff

    state, branched, spec = Path(state_dir), record["branched_from"], record.get("branch_spec") or {}
    try:
        data = load_topic(state, branched["key"])
    except (OSError, ValueError) as exc:
        LOG.warning("branch launch could not reload source topic %s: %s", str(branched["key"])[:12], exc)
        data = {}
    kind = branched.get("kind") or TOPIC
    members = butler_tracks.family_ids(record["chat_id"]) if kind == BUTLER else (branched["key"],)
    listed = record["plan"].get("repos")
    write_branch_handoff(
        state, state / "topics" / str(record["topic_id"]), data if isinstance(data, dict) else {},
        BranchHandoffSpec(source_topic_id=branched["key"], source_number=branched.get("number"),
                          source_title=str(branched.get("title") or ""), from_seq=spec.get("from_seq"),
                          excerpt=str(spec.get("excerpt") or ""), source_running=bool(spec.get("source_running")),
                          source_kind=kind, source_name=name_of(kind, branched.get("number"), branched["key"]),
                          members=tuple(members)),
        readonly_repos=listed if isinstance(listed, list) else None)
