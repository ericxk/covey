"""动作 (项目简报, docs/projects.md 负责人对照目标跟进, COVEY_COLLAB=1): the few things a project's goal is split into, each with
its items of the 目标检查表 and the topics that work on it, as plain functions of the project record. Standard library and core only.

- An action (``items``) is {id, title, note, items, topics, state, at, job, track, next_step, paused_reason, track_at} (the last
  four as ``核心主线`` below says; the record keeps them only when they say something, ``stored``): what is being done (``title``), the lead's line on
  how it stands (``note``), the items it is met by (``items``, ids of the checklist, core/project_checklist.py), the member topics
  that work on it (``topics``, topic ids; one topic may be on several actions), and its state (``STATES``): ``open``, or
  ``dropped`` (not done any more: it stays in the record, out of the way, and its id is never given again). Ids are ``a1``,
  ``a2`` … in the order written. At most MAX_OPEN actions are not done (``finished``: its items all met) and not dropped: one
  done needs no ``dropped`` to make room, so the 简报 keeps what was delivered apart from what the owner let go.
- The record keeps them in ``actions``: {items, next, at, job}. Only the lead's tools write it (app/project/project_tools.py:
  project_checklist's ``actions``, ``apply``; project_topic_start and project_topic_send's ``action`` and ``item``, ``attach``),
  under the record's lock (core/projects.py update). ``apply`` checks everything before it edits, so a refusal writes nothing.
- ``state`` is kept nowhere: it is read off the checklist's items and the topics' own states every time (``OWNER`` the owner's
  turn, ``DOING``, ``DONE``, ``CHECK``, ``NEXT``: see ``state``), the same rule as the web page's briefData.ts. So a topic that
  ends or asks changes it at once, and the lead writes the line and the items, not the state.
- ``unmapped``: the member topics no item names (``topics_of``), what the lead is asked to hang on an item.
- An item the checklist moved to its archive (core/project_checklist.py ``archived``) was done when it went: an action naming
  one reads it as met (``finished``) and as delivered (``done_at``).
- ``finished`` (its items all met: it leaves room under MAX_OPEN, and reads 做完 as the web page reads it) is not ``done_at``
  (something was delivered): an action whose items were all let go (``dropped``, the owner gave it up) is finished and has
  no ``done_at``, so the 简报 does not show what was given up as delivered.

- 核心主线 (docs/projects.md 核心主线): an action may be on the ``MAINLINE`` track (``track``; ``NORMAL``, the default, is
  what a record from before reads as), with the lead's ``next_step`` and, when it is held on purpose, ``paused_reason``: a
  pause the lead wrote down is not a stall. ``mainline`` reads each unfinished one off its topics (``TopicFact``) at a
  moment: how many of its topics run, when it last moved (``last_at``: its newest topic's turn, or when it was put on the
  track, taken out of a pause or given a new topic, ``track_at``), from when it counts as stalled (``stall_at``,
  STALL_SECONDS later; never while a topic of it runs or waits for its automatic retry, while it is paused or while it
  waits for the owner), and the topics it was left at (``leftovers``: the newest ended topic, and the ones whose turn left
  commits that no deploy took since, as the 合进待部署 of app/project/project_lead.py ``waiting_deploys`` counts them, each
  quiet LEFTOVER_SECONDS at least). The state pack, the loop's nudge, the web page and a dispatch's reminder read it from
  app/project/project_lead.py ``mainline_view``, the only place that turns the topics into facts.

Not a task tracker: no dates, no owners but the owner himself, no history but what the record keeps."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from covey.core import limits, project_checklist as checklist

FIELD = "actions"
OPEN, DROPPED = "open", "dropped"
STATES = (OPEN, DROPPED)
MAX_OPEN = limits.ACTION_OPEN_MAX  # Actions not done and not dropped.
TITLE = limits.ACTION_TITLE_CHARS  # Characters of an action's title.
NOTE = limits.ACTION_NOTE_CHARS  # Characters of the lead's line on how it stands.
TOPICS = limits.ACTION_TOPICS_MAX  # Topics one action may have.
BACKGROUND = limits.PROJECT_BACKGROUND_CHARS  # Characters of the project's background (the record's ``lead_background``, app/project/project_tools.py project_goal).
ACTION_ID = re.compile(r"a([1-9][0-9]{0,3})")
# What an action reads as (``state``) and the words for it; the topics' states ``state`` is given.
OWNER, DOING, DONE, CHECK, NEXT = "owner", "doing", "done", "check", "next"
STATE_WORDS = {OWNER: "等你", DOING: "在做", DONE: "做完", CHECK: "待核对", NEXT: "将要做"}
RUNNING, WAITING, ENDED = "running", "waiting", "ended"  # What a topic is: a turn runs or is queued, it waits for the owner, neither.
MAINLINE, NORMAL = "mainline", "normal"
TRACKS = (MAINLINE, NORMAL)
NEXT_STEP = limits.ACTION_NEXT_STEP_CHARS  # Characters of a mainline's next step.
PAUSED = limits.ACTION_PAUSED_CHARS  # Characters of why a mainline is held on purpose.
# A mainline with no topic running and nothing moving this long is 断档 (stalled): long enough for a turn or two to end and
# be read, short enough that a day of small fixes does not pass it by unseen.
STALL_SECONDS = 2 * 3600
LEFTOVER_SECONDS = 2 * 3600  # A topic of a stalled mainline quiet this long is named where the work was left.
UNDEPLOYED, LEFT = "undeployed", "ended"  # How a topic was left: its commits wait for a deploy, or its turn just ended.
# Keys an action has only when they say something (``stored``): a record from before stays as it was.
OPTIONAL = {"track": NORMAL, "next_step": "", "paused_reason": "", "track_at": 0}


def _field(record) -> dict:
    found = record.get(FIELD) if isinstance(record, dict) else None
    return found if isinstance(found, dict) else {}


def _action(row) -> dict | None:
    """``row`` as an action, None for one that is not (no id of ours, no title)."""
    if not isinstance(row, dict) or not ACTION_ID.fullmatch(str(row.get("id") or "")) or not checklist.clean(row.get("title"), TITLE):
        return None
    at, track_at = row.get("at"), row.get("track_at")
    return {"id": row["id"], "title": checklist.clean(row.get("title"), TITLE), "note": checklist.clean(row.get("note"), NOTE),
            "items": list(dict.fromkeys(each for each in row.get("items") or () if isinstance(each, str) and checklist.ITEM_ID.fullmatch(each))),
            "topics": list(dict.fromkeys(topic for topic in (checklist.clean(each, 64) for each in row.get("topics") or ()
                                                             if isinstance(each, str)) if topic))[:TOPICS],
            "state": row.get("state") if row.get("state") in STATES else OPEN,
            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0, "job": checklist.clean(row.get("job"), 120),
            "track": row.get("track") if row.get("track") in TRACKS else NORMAL,
            "next_step": checklist.clean(row.get("next_step"), NEXT_STEP),
            "paused_reason": checklist.clean(row.get("paused_reason"), PAUSED),
            "track_at": track_at if isinstance(track_at, (int, float)) and not isinstance(track_at, bool) else 0}


def stored(action) -> dict:
    """``action`` as the record keeps it: the OPTIONAL keys only when they say something."""
    return {key: value for key, value in action.items() if not (key in OPTIONAL and value == OPTIONAL[key])}


def items(record) -> list:
    """The record's actions, each well formed, in the order they were written (the dropped ones too); [] before the lead wrote any."""
    rows = _field(record).get("items")
    return [action for action in map(_action, rows if isinstance(rows, list) else ()) if action is not None]


def kept(record) -> bool:
    """Whether the lead has written an action for ``record``'s project."""
    return bool(items(record))


def _number(action_id) -> int:
    found = ACTION_ID.fullmatch(str(action_id or ""))
    return int(found.group(1)) if found else 0


def _list(value) -> list:
    return value if isinstance(value, list) else [value] if value else []


def apply(record, rows=(), *, job="", now=None) -> list:
    """Edit ``record`` in place (core/projects.py update's ``change``, after core/project_checklist.py ``apply`` when the same
    call changed items): ``rows`` are actions to add (no ``id``: a ``title`` at least) or to change (an ``id`` of one there: the
    keys given replace those it has; ``items`` and ``topics`` as a whole). ``items`` are ids of the checklist; ``topics`` are topic
    ids of the project's members (the tool turns T numbers into them). Everything is checked first: ValueError says what does
    not fit and nothing is changed. The ids of the actions added or changed, in order."""
    stamp = time.time() if now is None else now
    current = items(record)
    by_id = {action["id"]: dict(action) for action in current}
    order = [action["id"] for action in current]
    entries, gone = checklist.items(record), checklist.archived(record)
    known = {item["id"] for item in entries} | gone
    members = {topic for topic in record.get("threads") or () if isinstance(topic, str)}
    field = _field(record)
    number = max(0, _number(field.get("next")) - 1, *(_number(action_id) for action_id in order))
    touched, problems = [], []
    for row in rows:
        if not isinstance(row, dict):
            problems.append("每一个动作要是一个对象")
            continue
        action_id = checklist.clean(row.get("id"), 8)
        if action_id:
            if action_id not in by_id:
                problems.append(f"没有动作 {action_id}（专项状态“简报”里每行开头的是 id）")
                continue
            action = by_id[action_id]
        else:
            if not checklist.clean(row.get("title"), TITLE):
                problems.append("新加的动作要写 title（动作名）")
                continue
            number += 1
            action_id = f"a{number}"
            action = by_id[action_id] = {"id": action_id, "title": "", "note": "", "items": [], "topics": [], "state": OPEN,
                                         "at": stamp, "job": checklist.clean(job, 120), **OPTIONAL}
            order.append(action_id)
        if "title" in row:
            action["title"] = checklist.clean(row.get("title"), TITLE)
        if "note" in row:
            action["note"] = checklist.clean(row.get("note"), NOTE)
        if "items" in row:
            given = list(dict.fromkeys(checklist.clean(each, 8) for each in _list(row.get("items")) if checklist.clean(each, 8)))
            for item_id in given:
                if item_id not in known:
                    problems.append(f"{action_id} 的条目 {item_id} 不在目标检查表里")
            action["items"] = given
        if "topics" in row:
            given = list(dict.fromkeys(checklist.clean(each, 64) for each in _list(row.get("topics")) if checklist.clean(each, 64)))
            for topic in given:
                if topic not in members:
                    problems.append(f"{action_id} 的话题 {topic[:8]} 不是这个专项的话题")
            if len(given) > TOPICS:
                problems.append(f"{action_id} 最多 {TOPICS} 个话题")
            action["topics"] = given
        if "state" in row:
            if row.get("state") not in STATES:
                problems.append(f"{action_id} 的 state 要是 " + "、".join(STATES) + " 之一")
                continue
            action["state"] = row["state"]
        if "track" in row:
            if row.get("track") not in TRACKS:
                problems.append(f"{action_id} 的 track 要是 " + "、".join(TRACKS) + " 之一")
                continue
            if row["track"] == MAINLINE and action["track"] != MAINLINE:
                action["track_at"] = stamp  # Put on the track now: its clock starts here, not at its oldest topic.
            if row["track"] == NORMAL:
                action["paused_reason"] = ""  # A pause left off the track would hold it back for good once it is put back.
            action["track"] = row["track"]
        for key, limit in (("next_step", NEXT_STEP), ("paused_reason", PAUSED)):
            if key not in row:
                continue
            text = " ".join(str(row.get(key) or "").split())
            if len(text) > limit:
                problems.append(f"{action_id} 的 {key} 超过 {limit} 字，缩短再写")
            if key == "paused_reason" and action["paused_reason"] and not text:
                action["track_at"] = stamp  # Taken out of a pause: the time it was held is no stall.
            action[key] = text[:limit]
        action["at"], action["job"] = stamp, checklist.clean(job, 120) or action.get("job", "")
        touched.append(action_id)
    for action_id in dict.fromkeys(touched):
        if not by_id[action_id]["title"]:
            problems.append(f"{action_id} 的 title 不能为空")
    going = sum(1 for action in by_id.values() if action["state"] != DROPPED and not finished(action, entries, gone))
    if going > MAX_OPEN:
        problems.append(f"没做完的动作最多 {MAX_OPEN} 个，这次会有 {going} 个：先核对做完的，把它的条目标 done（条目都满足就算做完，"
                        "不占名额，不用标 dropped）；用户说不做的才标 dropped")
    if problems:
        raise ValueError("；".join(dict.fromkeys(problems)))
    record[FIELD] = {"items": [stored(by_id[action_id]) for action_id in order], "next": f"a{number + 1}", "at": stamp,
                     "job": checklist.clean(job, 120)}
    return list(dict.fromkeys(touched))


def check(record, action="", item="") -> None:
    """ValueError when ``action`` (an action id) or ``item`` (a checklist item id), either may be '', is not one of ``record``'s,
    or the action is dropped: what project_topic_start and project_topic_send look at before they open or feed a topic."""
    if action:
        found = next((each for each in items(record) if each["id"] == action), None)
        if found is None:
            raise ValueError(f"没有动作 {action}（专项状态“简报”里每行开头的是 id）；先用 project_checklist 的 actions 加上它")
        if found["state"] == DROPPED:
            raise ValueError(f"动作 {action} 已经不做了（dropped）")
    if item and all(each["id"] != item for each in checklist.items(record)):
        raise ValueError(f"没有条目 {item}（专项状态“目标检查表”里每行开头的是 id）")


def attach(record, topic, action="", item="", *, job="", now=None) -> tuple:
    """Hang ``topic`` (a member topic's id) on the action ``action`` and the item ``item`` (``check`` has seen them), in place
    (core/projects.py update's ``change``); with ``item`` and no ``action``, on every action not dropped that has the item. A
    place already there is left as it is. An action with TOPICS already keeps its first (where the work began) and the latest:
    the oldest after the first makes room, so a long-running action's line goes on. An item with checklist.TOPICS beside its
    main topic is not hung on. (The ids hung on, in order; the words of what could not be.)"""
    stamp = time.time() if now is None else now
    done, full = [], []
    rows = items(record)
    targets = [each for each in rows if each["id"] == action] if action else \
        [each for each in rows if item and item in each["items"] and each["state"] != DROPPED]
    changed = {}
    for each in targets:
        if topic in each["topics"]:
            continue
        topics = [*each["topics"], topic]
        if len(topics) > TOPICS:
            topics = [topics[0], *topics[len(topics) - TOPICS + 1:]]
        changed[each["id"]] = {**each, "topics": topics, "at": stamp, "job": checklist.clean(job, 120) or each["job"],
                               # A new topic on a mainline is the mainline moving: its stall is counted from here.
                               **({"track_at": stamp} if each["track"] == MAINLINE else {})}
        done.append(each["id"])
    if changed:
        record[FIELD] = {**_field(record), "items": [stored(changed.get(each["id"], each)) for each in rows], "at": stamp,
                         "job": checklist.clean(job, 120)}
    entries = checklist.items(record)
    mine = next((each for each in entries if each["id"] == item), None) if item else None
    if mine is not None and topic != mine["topic"] and topic not in mine["topics"]:
        if len(mine["topics"]) >= checklist.TOPICS:
            full.append(f"{item} 已有 {checklist.TOPICS} 个参与的话题")
        else:
            mine = {**mine, "topics": [*mine["topics"], topic], "at": stamp, "job": checklist.clean(job, 120) or mine["job"]}
            record[checklist.FIELD] = {**record[checklist.FIELD], "at": stamp, "job": checklist.clean(job, 120),
                                       "items": [checklist.stored(mine if each["id"] == item else each) for each in entries]}
            done.append(item)
    return done, full


def finished(action, entries, archived=frozenset()) -> bool:
    """Whether ``action``'s items are all met: it names one at least that is among ``entries`` (``checklist.items``) or
    ``archived`` (``checklist.archived``: met when it went), and each of those among ``entries`` is met. An id that is neither
    is not counted. Read off the items alone (its topics may still run): what MAX_OPEN does not count."""
    by_id = {item["id"]: item for item in entries}
    named = [item_id for item_id in action["items"] if item_id in by_id or item_id in archived]
    return bool(named) and all(by_id[item_id]["state"] in checklist.MET for item_id in named if item_id in by_id)


def done_at(action, entries, archived=frozenset()) -> float:
    """When ``action`` was delivered: ``finished`` with one of its items done at least (``checklist.DONE``, or archived: only
    done ones are), the latest ``done_at`` of them, else (none says: done before it was kept, or archived) the action's own
    ``at``. 0 while it is not finished, and for one whose items were all dropped: the owner let it go, nothing was delivered.
    The web page's 简报 orders what was done by it, and the pack counts a dropped action without it as one let go."""
    if not finished(action, entries, archived):
        return 0
    done = [item for item in entries if item["id"] in action["items"] and item["state"] == checklist.DONE]
    if not done and not any(item_id in archived for item_id in action["items"]):
        return 0
    return max((item["done_at"] for item in done), default=0) or action["at"]


def action_topics(action, entries) -> list:
    """``action``'s topics, each once: those hung on it, then those of its items on the checklist (``entries``,
    ``checklist.topics_of``: the one delivering it, those that took part), as the web page's 在推 reads them
    (web/client/src/cv/briefLines.ts ``linesOf``). What ``state``, ``mainline`` and ``mainline_topics`` count."""
    by_id = {item["id"]: item for item in entries}
    named = (topic for item_id in action["items"] if item_id in by_id for topic in checklist.topics_of(by_id[item_id]))
    return list(dict.fromkeys([*action["topics"], *named]))


def state(action, entries, topic_states, archived=frozenset()) -> str:
    """What ``action`` reads as, from the checklist's items (``entries``: ``checklist.items``; ``archived``: the ids moved out
    to its archive, ``checklist.archived``) and its topics' states (``action_topics``; ``topic_states``: topic id -> RUNNING,
    WAITING or ENDED; a topic that is not in it is not counted), in this order: the owner's turn (``OWNER``: an item of it whose next step is the
    owner's, ``checklist.owners``, or a topic waiting for him), ``DOING`` (a topic runs), ``DONE`` (``finished``), ``CHECK``
    (not met, its topics all ended: what a topic says is its own claim, the lead checks and writes the item), ``NEXT`` (no
    topic yet). An action with no item is never ``DONE``."""
    by_id = {item["id"]: item for item in entries}
    mine = [by_id[item_id] for item_id in action["items"] if item_id in by_id]
    seen = [topic_states[topic] for topic in action_topics(action, entries) if topic in topic_states]
    if any(checklist.owners(item)[0] for item in mine) or WAITING in seen:
        return OWNER
    if RUNNING in seen:
        return DOING
    if finished(action, entries, archived):
        return DONE
    return CHECK if seen else NEXT


def unmapped(record) -> list:
    """The member topics (ids, in the order they came in) that no item of the checklist names, ``topic`` or ``topics``."""
    named = {topic for item in checklist.items(record) for topic in checklist.topics_of(item)}
    return [topic for topic in record.get("threads") or () if isinstance(topic, str) and topic and topic not in named]


@dataclass(frozen=True)
class TopicFact:
    """What ``mainline`` reads of a topic: ``state`` (RUNNING, WAITING or ENDED), when it last moved (``at``: now while a turn
    runs, else its latest turn's end) and whether that turn left commits without deploying them (``undeployed``)."""
    state: str
    at: float
    undeployed: bool = False


@dataclass(frozen=True)
class Leftover:
    """A topic a stalled mainline was left at: ``kind`` UNDEPLOYED (its commits wait for a deploy) or LEFT (it ended there),
    ``at`` when its turn ended."""
    topic: str
    kind: str
    at: float


@dataclass(frozen=True)
class Mainline:
    """An unfinished mainline action as ``mainline`` read it: its ``state`` (``state``), how many of its topics run, when it
    last moved, from when it counts as stalled (0: it cannot be now) and the topics it was left at."""
    id: str
    title: str
    note: str
    next_step: str
    paused_reason: str
    state: str
    running: int
    last_at: float
    stall_at: float
    leftovers: tuple = ()

    def stalled(self, now) -> float:
        """How long it has been stalled at ``now`` (counted from when it last moved), 0 while it is not."""
        return now - self.last_at if self.stall_at and now >= self.stall_at else 0.0


def open_mainline(record, entries=None, archived=None) -> list:
    """``record``'s mainline actions not dropped and not ``finished``, in the order written."""
    entries = checklist.items(record) if entries is None else entries
    archived = checklist.archived(record) if archived is None else archived
    return [action for action in items(record) if action["track"] == MAINLINE and action["state"] != DROPPED
            and not finished(action, entries, archived)]


def mainline_topics(record) -> list:
    """The topics (ids, each once, ``action_topics``) of ``record``'s unfinished mainline actions: those ``mainline`` needs
    facts of."""
    entries = checklist.items(record)
    return list(dict.fromkeys(topic for action in open_mainline(record, entries) for topic in action_topics(action, entries)))


def _leftovers(topics, facts, now, deployed_at) -> tuple:
    """Where a quiet mainline's work was left: those of its topics whose turn left commits that no deploy took since (one that
    started after the turn ended: ``deployed_at``, the project's last, any topic's; a deploy takes the trunk as it is), and
    else its newest ended topic, each quiet LEFTOVER_SECONDS at least; newest first."""
    ended = sorted(((topic, facts[topic]) for topic in topics if topic in facts and facts[topic].state == ENDED),
                   key=lambda pair: pair[1].at, reverse=True)
    if not ended:
        return ()
    found = [Leftover(topic, UNDEPLOYED, fact.at) for topic, fact in ended
             if fact.undeployed and fact.at > deployed_at and now - fact.at >= LEFTOVER_SECONDS]
    newest, fact = ended[0]
    if newest not in {left.topic for left in found} and now - fact.at >= LEFTOVER_SECONDS:
        found.insert(0, Leftover(newest, LEFT, fact.at))
    return tuple(found)


def mainline(record, facts, now, deployed_at=0.0) -> list:
    """``record``'s unfinished mainline actions (``open_mainline``) as their topics stand at ``now`` (``facts``: topic id ->
    TopicFact; a topic not in it is not counted), each a Mainline. One that has a topic running, is paused (its
    ``paused_reason``) or waits for the owner (``state`` OWNER) cannot stall; the others stall STALL_SECONDS after they last
    moved and name where they were left (``deployed_at``: when the project's last deploy began, ``_leftovers``)."""
    entries, gone = checklist.items(record), checklist.archived(record)
    states = {topic: fact.state for topic, fact in facts.items()}
    out = []
    for action in open_mainline(record, entries, gone):
        topics = action_topics(action, entries)
        mine = [facts[topic] for topic in topics if topic in facts]
        found = state(action, entries, states, gone)
        running = sum(1 for fact in mine if fact.state == RUNNING)
        last = max([action["track_at"] or action["at"], *(fact.at for fact in mine)])
        quiet = not running and not action["paused_reason"] and found != OWNER
        out.append(Mainline(id=action["id"], title=action["title"], note=action["note"], next_step=action["next_step"],
                            paused_reason=action["paused_reason"], state=found, running=running, last_at=last,
                            stall_at=last + STALL_SECONDS if quiet else 0.0,
                            leftovers=_leftovers(topics, facts, now, deployed_at) if quiet else ()))
    return out


def since_words(seconds) -> str:
    """How long, as the 核心主线 lines say it: "2 天 3 小时", "3 小时 20 分", "45 分", "不到 1 分"."""
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} 天" + (f" {hours} 小时" if hours else "")
    if hours:
        return f"{hours} 小时" + (f" {minutes} 分" if minutes else "")
    return f"{minutes} 分" if minutes else "不到 1 分"
