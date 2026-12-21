"""托管范围 (docs/usage.md 托管范围): which of 托管's levels a topic's cards go on at, from five layers, the first that says
one wins:

1. 系统排除: the butler's and a lead's topics, a 代答 topic, a retired one and a 直答话题 never go on (``excluded``).
2. 单张卡: 「先等我」 and a card sent again by 改选 wait for the owner (core/night_auto_advance.py ``refusal``).
3. 话题覆盖: topic.json's ``autonomy`` {mode, updated_at}.
4. 专项覆盖: the project record's ``autonomy``, for its member topics (not of a cancelled project: they are ordinary again).
5. 全局: main-thread.json's ``autonomy_v2.scope``: 全量托管 takes a topic at the default level, 只托勾选 does not.

A mode is ``inherit`` (no field: the next layer says), ``manual`` (停托, never goes on) or a level. A level set on a topic or
its project is its own (``Reach.explicit``): a window's level only ever lowers it (core/night_auto_advance.py
``temp_window``, ``schedule_window``), where a topic that follows the global default takes the temporary window's level as
before. 信任 is set only with ``confirm``. A field that is there and does not read is 停托: bad data stops, never goes on; so
does a topic.json, or the record of the project that reaches it, that is there and cannot be read now (a network disk's
passing error: UNREADABLE), until a look reads it again.

The fields are written by core/topics.py ``set_topic_autonomy`` (under the topic's lock, then LOCK and _LOCK: ``set_topic``)
and core/projects.py ``update`` without ``stamp`` (``set_project``: no move of the project). Each write is also noted in the
listing <state>/autonomy-scope.json (``note``): the page's list of what has its own setting (``overrides``) and whether
只托勾选 has anything picked read it, never every topic.json. The records hold what is set; the listing only says where to
look, so a stale line (a topic set back by hand) is left out when read, and each note writes what the record says by then:
two settings made at once leave the listing as the last of them left the record.

Standard library and core modules only."""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

from covey.core import butler, projects, state_router
from covey.core.butler_settings import ALL_EXCEPT, LEVEL_NAMES, LEVELS
from covey.core.locks import resource_lock, topic_lock
from covey.core.state import read_for_write, read_json, read_object, write_json

LOG = logging.getLogger(__name__)
FIELD = "autonomy"  # topic.json's and a project record's: {"mode", "updated_at"}; none while it follows the next layer.
INHERIT, EXEMPT = "inherit", "manual"
MODES = (INHERIT, EXEMPT, *LEVELS)
MODE_NAMES = {INHERIT: "跟随", EXEMPT: "停托", **LEVEL_NAMES}
TOPIC, PROJECT, GLOBAL, SYSTEM = "topic", "project", "global", "system"  # ``Reach.source``: which layer said it.
LISTING = "autonomy-scope.json"
TOPICS, PROJECTS = "topics", "projects"  # The listing's two parts.
SHOWN_MOST = 200  # Topics the page's list carries at most (``overrides``: ``topics_total`` says how many there are).
TRUST_CONFIRM = "单独设成信任档会连续替你推进多张卡，要再确认一次（confirm）才设"
BAD_MODE = "托管设置只能是跟随（inherit）、停托（manual）、轻度（light）、标准（standard）或信任（trust）"
# Why a topic's cards do not go on, by the layer that says so.
SYSTEM_WORDS = {"butler": "管家和负责人的话题不自动推进", "proxy": "代答话题不自动推进", "retired": "已停用的话题不自动推进",
                "answer_only": "直答话题不自动推进"}
TOPIC_EXEMPT = "本话题已停托，等你定"
PROJECT_EXEMPT = "所在专项已停托，等你定"
PROJECT_STOPPED = "专项已停托"  # A project set to 停托, on its own card and page.
NOT_PICKED = "范围是「只托勾选」，这个话题和它的专项都没勾选"
UNREADABLE = "话题或专项的记录暂时读不出，先等你定"
BAD_PROJECT = "话题记录里的专项归属读不出，先等你定"


@dataclasses.dataclass(frozen=True)
class Reach:
    """Where a topic stands in 托管's 范围: the ``level`` its cards go on at ('' for none), the layer that said so
    (``source``), whether that is a level of its own (``explicit``: the topic's or its project's), why its cards do not go on
    ('' when they may), its project ('' for none, or one whose setting does not reach it) and the topic's and the project's
    own modes (INHERIT for none)."""
    level: str
    source: str
    explicit: bool = False
    why: str = ""
    project_id: str = ""
    topic_mode: str = INHERIT
    project_mode: str = INHERIT


def mode_of(data) -> str:
    """The mode ``data`` (topic.json, a project record) sets: INHERIT without the field, EXEMPT for one that does not read."""
    if not isinstance(data, Mapping) or FIELD not in data:
        return INHERIT
    field = data[FIELD]
    mode = field.get("mode") if isinstance(field, Mapping) else None
    if mode in MODES:
        return mode
    LOG.warning("autonomy field unreadable, read as manual: %r", field)
    return EXEMPT


def resolve(autonomy, topic_mode=INHERIT, project_mode=INHERIT, excluded="", project_id="") -> Reach:
    """The ``Reach`` of a topic whose own mode is ``topic_mode`` and whose project's is ``project_mode`` under ``autonomy``
    (core/butler_settings.py Autonomy): ``excluded`` (why the system never lets it go on, '' for none) first, then the topic's,
    the project's and the global scope. With no argument: a topic that follows the global default."""
    kept = {"project_id": project_id, "topic_mode": topic_mode, "project_mode": project_mode}
    if excluded:
        return Reach("", SYSTEM, why=excluded, **kept)
    if topic_mode != INHERIT or project_mode != INHERIT:
        mode, source = (topic_mode, TOPIC) if topic_mode != INHERIT else (project_mode, PROJECT)
        if mode == EXEMPT:
            return Reach("", source, True, TOPIC_EXEMPT if source == TOPIC else PROJECT_EXEMPT, **kept)
        return Reach(mode, source, True, **kept)
    if autonomy.scope_mode == ALL_EXCEPT:
        return Reach(autonomy.default_level, GLOBAL, **kept)
    return Reach("", GLOBAL, why=NOT_PICKED, **kept)


def excluded(topic_id, data) -> str:
    """Why the topic ``topic_id`` (``data``: its topic.json, as read) is one 托管 never takes (SYSTEM_WORDS), '' when it is not:
    the butler's family and a project's lead (core/butler.py ``is_butler_topic``, or its ``project`` field says lead), 代答,
    retired, 直答话题 (core/agent_command.py ``answer_only``)."""
    found = projects.project_in(data)
    if (found is not None and found.role == projects.LEAD) or butler.is_butler_topic(topic_id, data.get("chat_id")):
        return SYSTEM_WORDS["butler"]
    for key in ("proxy", "retired", "answer_only"):
        if data.get(key):
            return SYSTEM_WORDS[key]
    return ""


def project_mode(state_dir, found) -> tuple:
    """(project id, its mode) of the project whose setting reaches a topic whose topic.json names ``found``
    (core/projects.py ``project_in`` of what was read): the one it is a member of, while 专项 is on and that project is not
    cancelled; ('', INHERIT) for none; (its id, None) when its record is there and cannot be read now."""
    if found is None or found.role != projects.MEMBER or not projects.enabled():
        return "", INHERIT
    record = projects.read_record(state_dir, found.id, readonly=True)
    if not record:
        try:
            there = state_router.exists(projects.record_path(state_dir, found.id))
        except OSError:
            there = True
        return (found.id, None) if there else ("", INHERIT)
    if projects.state_of(record) == projects.CANCELLED or not projects.is_managed(record):
        return "", INHERIT  # A group's topic follows the global setting: a group has no 托管 of its own.
    return found.id, mode_of(record)


def topic_record(path) -> dict | None:
    """topic.json at ``path``: {} when there is none, None when it is there and cannot be read now (or holds no object)."""
    try:
        found = read_json(path, default={})
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


@dataclasses.dataclass(frozen=True)
class Placed:
    """Where a topic stands in 托管's 范围 whatever the global settings say (``placed``: what ``reach`` reads from the disk):
    the modes, why the system never lets it go on and its project, as ``resolve`` takes them; ``held``: the Reach its cards
    wait at whatever they say (UNREADABLE, BAD_PROJECT), None when they may go on."""
    topic_mode: str = INHERIT
    project_mode: str = INHERIT
    excluded: str = ""
    project_id: str = ""
    held: Reach | None = None

    def under(self, autonomy) -> Reach:
        """The topic's ``Reach`` under ``autonomy`` (core/butler_settings.py Autonomy, as it holds at the time decided at)."""
        if self.held is not None:
            return self.held
        return resolve(autonomy, self.topic_mode, self.project_mode, self.excluded, self.project_id)


def placed(state_dir, topic_id, data=None) -> Placed:
    """``Placed`` of the topic ``topic_id`` as its topic.json (``data`` when the caller has read it) and its project's record
    say now (read without a lock: rule 2), every read done here: a caller that decides at a time (app/questions/questions.py
    ``_last_word``) reads this first and takes the time after, so a slow disk does not carry its decision past a window's
    end. Either record there and not readable now, its cards wait (UNREADABLE): 停托 never lapses into going on for a passing
    read error (the project's only when the topic follows it). A ``project`` field there that names no project (null, a role
    or id that is not one, not an object) is not taken for no project: its cards wait (BAD_PROJECT) and it is logged, as a
    project set to 停托 may be the one it was; a topic taken out of its project has no such field at all (core/topics.py
    ``clear_topic_project``). Whether it is a lead and which project reaches it are read from that same ``data``, never
    from a second read of the file that may fail where the first did not (a topic.json missing is a topic of no project; one
    that cannot be read, UNREADABLE)."""
    if not isinstance(topic_id, str) or not projects.TOPIC_RE.fullmatch(topic_id):
        return Placed(excluded=SYSTEM_WORDS["butler"] if topic_id else "")
    if data is None:
        data = topic_record(projects.topic_file(state_dir, topic_id))
        if data is None:
            LOG.warning("topic.json of %s unreadable now: its cards wait", topic_id)
            return Placed(held=Reach("", TOPIC, True, UNREADABLE))
    never = excluded(topic_id, data)
    found, own = projects.project_in(data), mode_of(data)
    follows = not never and own == INHERIT
    if found is None and "project" in data and follows:
        LOG.warning("project field of %s names no project: its cards wait (%r)", topic_id, data.get("project"))
        return Placed(held=Reach("", PROJECT, True, BAD_PROJECT))
    pid, mode = project_mode(state_dir, found)
    if mode is None and follows:
        LOG.warning("project record %s of %s unreadable now: its cards wait", pid, topic_id)
        return Placed(held=Reach("", PROJECT, True, UNREADABLE, project_id=pid))
    return Placed(own, mode or INHERIT, never, pid)


def reach(state_dir, topic_id, autonomy, data=None) -> Reach:
    """``placed`` under ``autonomy``: where the topic ``topic_id`` stands in 托管's 范围 now."""
    return placed(state_dir, topic_id, data).under(autonomy)


def parse_mode(raw, confirm=False) -> str:
    """A mode the page or a card sets (MODES); 信任 only with ``confirm`` true. ValueError else."""
    if raw not in MODES:
        raise ValueError(BAD_MODE)
    if raw == "trust" and confirm is not True:
        raise ValueError(TRUST_CONFIRM)
    return raw


def field(mode, now) -> dict | None:
    """The field that sets ``mode`` at ``now``; None for INHERIT (the field is taken out)."""
    return None if mode == INHERIT else {"mode": mode, "updated_at": now}


def listing_path(state_dir) -> Path:
    return Path(state_dir) / LISTING


def recorded(state_dir, part, key, mode) -> str:
    """The mode ``key``'s record (topic.json for TOPICS, the project's for PROJECTS) holds now, read under the listing's lock
    by ``note``; ``mode`` (what the caller just wrote) when it cannot be read now."""
    data = (topic_record(projects.topic_file(state_dir, key)) if part == TOPICS
            else projects.read_record(state_dir, key, readonly=True) or None)
    return mode if data is None else mode_of(data)


def note(state_dir, part, key, mode, now) -> None:
    """The listing (``part``: TOPICS or PROJECTS) with ``key`` as its record says now (``recorded``; ``mode``, set at ``now``,
    when it cannot be read), or without it for INHERIT: two settings made at once leave the listing as the record. The record
    it follows is written by then, so an OSError here (the listing cannot be read or written now) is logged, never raised: a
    listing that cannot be read is left as it is (core/state.py: no write over what cannot be read; the page's list misses
    this line), and a part of another shape is read as empty, logged too."""
    path = listing_path(state_dir)
    try:
        with resource_lock("record", path):
            mode = recorded(state_dir, part, key, mode)
            data = read_for_write(path)
            before = {name: data.get(name) or {} for name in (TOPICS, PROJECTS)}
            odd = [name for name, found in before.items() if not isinstance(found, Mapping)]
            if odd:
                LOG.warning("autonomy listing part of another shape read as empty: %s", odd)
            kept = {name: {} if name in odd else dict(found) for name, found in before.items()}
            if mode == INHERIT:
                kept[part].pop(key, None)
            else:
                kept[part][key] = {"mode": mode, "updated_at": now}
            if kept != before:
                write_json(path, kept, ensure_ascii=False, indent=2)
    except OSError as exc:  # core/state.py Unreadable included: the setting holds, only the page's list lags.
        LOG.warning("autonomy listing not noted (%s %s): %s", part, key, exc)


def set_topic(state_dir, topic_id, mode, now, only_from=None) -> bool:
    """``topic_id``'s own mode set to ``mode`` at ``now`` (INHERIT takes it off), under the topic's lock and then the
    workspace's (core/topics.py ``set_topic_autonomy``), and noted in the listing; whether it changed. ``only_from``: a mode the
    topic must still have, read under its lock, else nothing changes (a step that moves a setting never writes over one the
    owner made meanwhile). A missing topic.json raises."""
    from covey.core import topics

    path = projects.topic_file(state_dir, topic_id)
    with topic_lock(SimpleNamespace(history_path=path.parent / "history.jsonl")):
        if only_from is not None and mode_of(read_object(path)) != only_from:
            return False
        changed = topics.set_topic_autonomy(Path(state_dir), topic_id, field(mode, now))
    note(state_dir, TOPICS, topic_id, mode, now)
    return changed


def set_project(state_dir, project_id, mode, now) -> bool:
    """Project ``project_id``'s own mode set to ``mode`` at ``now`` (INHERIT takes it off), without moving the project
    (core/projects.py ``update`` with ``stamp`` False: its order on the page stays), and noted in the listing; whether it
    changed. KeyError for a project that does not exist."""
    changed = []

    def change(record):
        if mode_of(record) == mode and (FIELD in record) == (mode != INHERIT):
            return
        changed.append(True)
        if mode == INHERIT:
            record.pop(FIELD, None)
        else:
            record[FIELD] = field(mode, now)
    projects.update(state_dir, project_id, change, stamp=False)
    note(state_dir, PROJECTS, project_id, mode, now)
    return bool(changed)


def updated_of(data) -> float | None:
    """When ``data``'s own setting was made (its field's ``updated_at``); None when that is not a number (a hand edit)."""
    found = data[FIELD].get("updated_at") if isinstance(data[FIELD], Mapping) else None
    return found if isinstance(found, (int, float)) and not isinstance(found, bool) else None


def overrides(state_dir) -> dict:
    """What has its own 托管 setting, as the page's 托管 lists it (``config.autonomy_v2.overrides``, data contract v102):
    ``projects`` [{id, name, mode, updated_at}] that reach their topics (not cancelled, 专项 on), ``topics`` [{id, mode,
    updated_at, project_id}] that are not retired (the newest first, SHOWN_MOST at most; ``topics_total`` all of them), and how
    many of them take a topic (``picked``: a level, what 只托勾选 goes on for) and stop one (``exempt``). Each read from its
    record: the listing only says which (``note``); a part of it of another shape is read as empty."""
    listed = read_object(listing_path(state_dir))
    parts = {name: listed.get(name) if isinstance(listed.get(name), Mapping) else {} for name in (TOPICS, PROJECTS)}
    shown_projects, shown_topics = [], []
    for pid in sorted(parts[PROJECTS]) if projects.enabled() else ():
        if not projects.valid_id(pid):
            continue
        record = projects.read_record(state_dir, pid, readonly=True)
        mode = mode_of(record)
        if mode == INHERIT or projects.state_of(record) == projects.CANCELLED or not projects.is_managed(record):
            continue
        shown_projects.append({"id": pid, "name": str(record.get("name") or ""), "mode": mode, "updated_at": updated_of(record)})
    for topic in parts[TOPICS]:
        if not isinstance(topic, str) or not projects.TOPIC_RE.fullmatch(topic):
            continue
        data = read_object(projects.topic_file(state_dir, topic))
        mode = mode_of(data)
        if mode == INHERIT or data.get("retired"):
            continue
        pid, _ = project_mode(state_dir, projects.project_in(data))
        shown_topics.append({"id": topic, "mode": mode, "project_id": pid, "updated_at": updated_of(data)})
    shown_topics.sort(key=lambda row: -(row["updated_at"] or 0))
    every = shown_projects + shown_topics
    return {"projects": shown_projects, "topics": shown_topics[:SHOWN_MOST], "topics_total": len(shown_topics),
            "picked": sum(1 for row in every if row["mode"] in LEVELS),
            "exempt": sum(1 for row in every if row["mode"] == EXEMPT)}


def words(found: Reach) -> str:
    """What a topic's 托管 is, in a few words: the level and where it comes from (标准托管 · 跟随全局, 轻度托管 · 专项单设,
    信任托管 · 本话题单设), or why it does not go on."""
    if not found.level:
        return found.why
    where = {TOPIC: "本话题单设", PROJECT: "专项单设", GLOBAL: "跟随全局"}[found.source]
    return f"{LEVEL_NAMES[found.level]}托管 · {where}"


def view(found: Reach) -> dict:
    """``effective_autonomy`` of a topic item (data contract v102, docs/web.md): its level ('' for none), which layer said so
    (``from``: topic, project, global, system), whether that is its own setting or its project's (``explicit``), why not
    (``why``), its project whose setting reaches it, and the words (``words``)."""
    return {"level": found.level, "from": found.source, "explicit": found.explicit, "why": found.why,
            "project_id": found.project_id, "words": words(found)}
