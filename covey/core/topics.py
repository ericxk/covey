"""Durable, chat-scoped Feishu topic -> Harness session bindings, and the readers and writers of a
topic's topic.json."""
from __future__ import annotations

import collections
from collections.abc import Mapping
import dataclasses
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from types import MappingProxyType
from typing import Any

from covey.core import devices, butler, file_cache, limits, projects, state_adapter
from covey.core.text import feishu_reply_id, normalize_reply_target
from covey.core.history_storage import history_lines
from covey.core.jobs import topic_job_records
from covey.core.locks import LOCK, resource_lock
from covey.core.state import Unreadable, read_for_write, read_json, read_object, write_json, write_private_text
from covey.core.turn_words import request_line

# Held only to write: a new topic (its number from counter.json), the Harness of an old one pinned. Never to read:
# topic.json and the aliases are replaced whole (core/state.py atomic_write_bytes), so a read sees one version. A read
# under it that hung on the network disk held up every click and message of the Bridge for 8 minutes (T680).
_LOCK = threading.RLock()
# (state dir, topic id) -> its T number: given once and never changed, so kept from its first read.
_numbers: dict[tuple[str, str], int] = {}


def resolve_reply_target(state_dir: Path | None, topic_id: str, *candidates: Any) -> str:
    """Return the best reply target among ``candidates`` (unwrapping ``edit-om_...`` and clearing synthetic IDs),
    preferring a real Feishu ``om_...`` ID (including ``topic_id``'s ``root_id``) before falling back to any other
    non-synthetic target or '' (chat top level)."""
    pool = list(candidates)
    if state_dir and topic_id:
        try:
            pool.append(load_topic(Path(state_dir), str(topic_id)).get("root_id"))
        except (OSError, ValueError):
            pass
    for candidate in pool:
        target = feishu_reply_id(candidate)
        if target:
            return target
    for candidate in pool:
        target = normalize_reply_target(candidate)
        if target:
            return target
    return ""


def _key(chat_id: str, identifier: str) -> str:
    return hashlib.sha256(f"{chat_id}\0{identifier}".encode()).hexdigest()


def _alias_path(base: Path, chat_id: str, identifier: str) -> Path:
    """The alias file of the message or thread ``identifier`` of ``chat_id`` under ``base``, <state>/topics."""
    return base / "aliases" / f"{_key(chat_id, identifier)}.json"


def _alias_lock(path: Path):
    """The lock of one alias file: each of its writers looks at it and writes it under this, and takes no other lock
    inside (the innermost lock, after LOCK and _LOCK). A write hung on the network disk holds up that alias alone."""
    return resource_lock("topic-alias", str(path))


def topic_key(chat_id: str, root_id: str) -> str:
    """The id of the topic a message ``root_id`` of ``chat_id`` opens (context_for_topic), before it exists."""
    return _key(chat_id, root_id)


def _next_topic_number(state_dir: Path) -> int:
    """Caller holds _LOCK. The counter is written first, so a crash leaves a gap, never a repeat."""
    if state_adapter.is_db_mode(state_dir):
        return state_adapter.next_topic_number(state_dir)
    counter = state_dir / "topics" / "counter.json"
    try:
        number = int(json.loads(counter.read_text())["next"])
    except (OSError, ValueError, KeyError, TypeError):
        number = 1
    write_private_text(counter, json.dumps({"next": number + 1}) + "\n")
    return number


def latest_number(state_dir) -> int:
    """The last number given (counter.json says the next), read without the lock: a number given meanwhile is the next
    reader's. 0 before any."""
    if state_adapter.recent_mode_of(state_dir) == "db":
        raw = state_adapter.meta_get(state_dir, ["next_topic_number"]).get("next_topic_number")
        return max(0, int(raw) - 1) if raw and raw.isdigit() else 0
    try:
        return max(0, int(json.loads((Path(state_dir) / "topics" / "counter.json").read_text())["next"]) - 1)
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def topic_file(state_dir: Path, topic_id: str) -> Path:
    """<state>/topics/<topic_id>/topic.json, the topic's binding."""
    return state_dir / "topics" / topic_id / "topic.json"


def topic_exists(state_dir: Path | str, topic_id: str) -> bool:
    """Whether ``topic_id`` has a persisted topic record in file or DB mode."""
    if not topic_id or not isinstance(topic_id, str):
        return False
    root = Path(state_dir)
    if state_adapter.is_db_mode(root):
        return state_adapter.topic_exists(root, topic_id)
    return topic_file(root, topic_id).is_file()


def topic_number_map(state_dir: Path | str) -> dict[int, str]:
    """Mapping ``topic_number -> topic_id`` across all numbered topics (uses SQLite index in DB mode)."""
    root = Path(state_dir)
    if state_adapter.recent_mode_of(root) == "db":
        return state_adapter.topic_number_map(root)
    mapping: dict[int, str] = {}
    for path in topic_files(root):
        data = read_object(path)
        num = data.get("topic_number")
        if type(num) is int and num > 0:
            mapping[num] = path.parent.name
    return mapping


def topic_files(state_dir, read: bool = False) -> list[Path]:
    """The topic.json path of each topic folder under <state>/topics, in name order, from one listing of topics/ (a folder
    with none yet gives a path that is not there: its readers take that as an empty record). Not a listing of aliases/,
    which holds a record for every message and card of every topic (26,395 on a live deployment, 2026-12-01), nor of each
    topic's folder: ``Path.glob("*/topic.json")`` lists every one of them on Python 3.12 (T1138).

    ``read=True`` is only the read-only web hot path inside file_cache.reading(); write/worktree callers keep the default
    disk answer so a mode switch is seen at once."""
    root = Path(state_dir)
    folder = root / "topics"
    mode_is_db = state_adapter.recent_mode_of(root) == "db" if read else state_adapter.is_db_mode(root)
    if mode_is_db:
        rows = state_adapter.list_topics(root, columns="summary")
        names = sorted(str(row["topic_id"]) for row in rows if row.get("topic_id"))
        return [folder / name / "topic.json" for name in names]
    try:
        with os.scandir(folder) as entries:
            names = sorted(entry.name for entry in entries if entry.name != "aliases" and entry.is_dir())
    except OSError:
        return []
    return [folder / name / "topic.json" for name in names]


def load_topic(state_dir: Path, topic_id: str) -> dict:
    """The topic's topic.json; read_json's errors reach the caller."""
    return read_json(topic_file(state_dir, topic_id))


def format_owner_topic(state_dir: Path | str | None, topic_id: str) -> str:
    """Human-readable topic ownership tag: ``T<number>`` when numbered, else ``topic_id``."""
    tid = str(topic_id or "").strip()
    if not tid:
        return ""
    if state_dir:
        try:
            num = load_topic(Path(state_dir), tid).get("topic_number")
            if type(num) is int and num > 0:
                return f"T{num}"
        except (OSError, ValueError):
            pass
    return tid


def topic_origin(state_dir: Path, topic_id: str) -> dict:
    """The ``origin`` of the topic's topic.json (where it came from: the butler's request for it, ``kind`` "main", or the
    web page's, "web"; app/butler/butler_topics.py bind_topic, app/web/web_launch.py), {} for a topic without one or one whose
    topic.json cannot be read. Reads without a lock (rule 2): the file is replaced whole. The relay of a turn reads it
    before the request ledger (app/butler/relay_targets.py), which daily maintenance clears after 7 days."""
    try:
        data = load_topic(Path(state_dir), str(topic_id or ""))
    except (OSError, ValueError):
        return {}
    origin = data.get("origin") if isinstance(data, dict) else None
    return origin if isinstance(origin, dict) else {}


def read_topic(ctx) -> dict:
    return read_json(ctx.history_path.parent / "topic.json")


def proxy_topic(ctx) -> bool:
    """Whether ctx's topic is a 代答 topic (its topic.json names the contact it answers)."""
    try:
        return bool(read_topic(ctx).get("proxy"))
    except (OSError, ValueError, AttributeError):
        return False


# topic.json's ``retired``, what froze the topic (core/migrate.py): "desk" for a front-desk topic (前台话题, the retired
# desk_topics layout, desk-retire), "harness" for one bound to a removed Harness and "provider" for one on a removed
# provider's model (retired-topics). Nothing goes into it any more: a message quoting its cards goes to the butler
# (app/butler/butler.py app_for), a message or a click in it gets its RETIRED_TEXTS line (app/clicks/task_controls.py retired_action), the
# butler's tools say so (app/butler/butler_topics.py find_topic). Any other non-empty value freezes it as well (an older release
# treats every one so), with the generic line.
RETIRED_TEXT = "这个前台话题已下线，不再接新消息；在私聊里直接跟管家说要做什么。"
RETIRED_TEXTS = {
    "desk": RETIRED_TEXT,
    "harness": "这个话题用的 Harness 已下架，话题已停用、不能继续；请在主聊天发送新消息，选择其他模型开始新话题。",
    "provider": "这个话题的模型来自已下线的供应商，话题已停用、不能继续；请在主聊天发送新消息，选择其他模型开始新话题。",
}
RETIRED_ANY = "这个话题已停用，不能继续；请在主聊天发送新消息开始新话题。"


def retired_text(kind) -> str:
    """What a message or a click in a topic frozen as ``kind`` (topic.json ``retired``) is told."""
    return RETIRED_TEXTS.get(kind, RETIRED_ANY)


def retired_topic(state_dir, topic_id) -> str:
    """``topic_id``'s topic.json ``retired`` (core/migrate.py: "desk", "harness" or "provider"), '' when it is none's or
    cannot be read."""
    if not topic_id or not isinstance(topic_id, str) or "/" in topic_id:
        return ""
    retired = read_object(topic_file(Path(state_dir), topic_id)).get("retired")
    return retired if isinstance(retired, str) else ""


def topic_traits(ctx) -> butler.Traits:
    """What ctx's topic does as the butler's or a topic's (core/butler.py Traits): a context has no chat,
    so its topic.json names it. TOPIC when that cannot be read."""
    try:
        data = read_topic(ctx)
    except (OSError, ValueError, AttributeError):
        return butler.TOPIC
    return butler.traits_of(data) if isinstance(data, dict) else butler.TOPIC


def topic_project(state_dir, topic_id):
    """The ``project`` field of ``topic_id``'s topic.json (core/projects.py ``TopicProject``: id, role, chat_id), None
    without one. Read by a stat, kept until the file changes; not gated by COVEY_PROJECTS."""
    return projects.topic_project(state_dir, topic_id)


def set_topic_project(state_dir, topic_id, project_id, role) -> bool:
    """Write ``project`` {id, role} (core/projects.py: ``lead`` or ``thread``) into ``topic_id``'s topic.json, leaving
    the rest of it as it is; whether it changed (False: the field was already that). Under the same locks as
    ``topic_number`` (workspace ``LOCK``, then ``_LOCK``): the caller holds no network call and, if it holds a topic's lock
    (core/locks.py topic_lock), takes these after it, as every topic.json rewrite does. A missing topic.json raises."""
    field = projects.project_field(project_id, role)
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        data = read_json(path)
        if data.get("project") == field:
            return False
        data["project"] = field
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def set_answer_only(state_dir, topic_id) -> bool:
    """Mark ``topic_id`` a 直答话题 (core/agent_command.py: topic.json ``answer_only`` true), leaving the rest of it as it is;
    whether it changed. Under the same locks as ``set_topic_project``. A missing topic.json raises."""
    return _set_flag(state_dir, topic_id, "answer_only")


START_AT_ONCE = "start_at_once"  # topic.json: true for a topic that starts with no launch card (app/submission.py).


def set_start_at_once(state_dir, topic_id) -> bool:
    """Mark ``topic_id`` to start as its launch card would preselect it, with no card (``START_AT_ONCE``, app/launch/launch_submit.py
    start_at_once), as a group's new topic does: for a topic an extension opens itself, whose turns show as any topic's
    (covey_internal's /agent in any chat). Whether it changed; as ``set_answer_only``."""
    return _set_flag(state_dir, topic_id, START_AT_ONCE)


def _set_flag(state_dir, topic_id, field) -> bool:
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        data = read_json(path)
        if data.get(field) is True:
            return False
        data[field] = True
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def set_topic_title(state_dir, topic_id, title) -> bool:
    """The name the owner gives ``topic_id`` (topic.json ``custom_title``, as ``shown_title`` writes it, TITLE_CHARS at most):
    every card, the board, the web page and the butler name it by it from now on (``topic_title``); "" or None takes it
    off, and the topic is named as before. Whether it changed. Under the same locks as ``set_topic_project``, read for the
    write (core/state.py read_for_write: one that cannot be read is not written over). A missing topic.json raises."""
    title = shown_title(title)[:TITLE_CHARS].strip() if title else ""
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        if not topic_exists(state_dir, topic_id):
            raise FileNotFoundError(str(path))
        data = read_for_write(path)
        if (data.get("custom_title") or "") == title:
            return False
        if title:
            data["custom_title"] = title
        else:
            data.pop("custom_title", None)
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def set_topic_autonomy(state_dir, topic_id, field) -> bool:
    """``topic_id``'s own 托管 setting (topic.json ``autonomy``, core/autonomy_scope.py ``field``): ``field`` written, or
    taken out for None (the topic follows its project and the global default again). Whether it changed. Under the same
    locks as ``set_topic_project``, read for the write. A missing topic.json raises."""
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        if not topic_exists(state_dir, topic_id):
            raise FileNotFoundError(str(path))
        data = read_for_write(path)
        before = data.get("autonomy")
        if field is None:
            data.pop("autonomy", None)
        elif isinstance(before, dict) and before.get("mode") == field["mode"]:
            return False
        else:
            data["autonomy"] = field
        if data.get("autonomy") == before:
            return False
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def custom_title(state_dir, topic_id) -> str:
    """The name the owner gave ``topic_id`` (``set_topic_title``), "" without one."""
    value = read_object(topic_file(Path(state_dir), topic_id)).get("custom_title") if topic_id else None
    return value if isinstance(value, str) else ""


def clear_topic_project(state_dir, topic_id) -> bool:
    """Take ``project`` out of ``topic_id``'s topic.json (a project turned back into a plain job: 不要专项); whether
    there was one. A missing topic.json raises."""
    path = topic_file(Path(state_dir), topic_id)
    with LOCK, _LOCK:
        data = read_json(path)
        if "project" not in data:
            return False
        del data["project"]
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True


def workspace_locked(ctx) -> bool:
    """The topic's workspace is settled: chosen, or the topic ran before workspace choice existed."""
    data = read_topic(ctx)
    if data.get("workspace_locked") or ctx.session_path.exists():
        return True
    # Preserve every topic that already executed before this feature. The topic's records only:
    # copying all of them took 0.1-0.2 s, several times per message.
    return any(r.get("status") not in {"waiting_workspace", "cancelled"}
               for r in topic_job_records(ctx.state_dir, ctx.topic_id))


def bind_topic(ctx, name: str, directory: Path, *, stored: str = "") -> None:
    """Fix the topic's workspace. ``stored``: the value to write for a device (``gpu1:/home/me/proj``, core/devices.py
    ``Binding.value``), with ``directory`` its stand-in; '' for a directory here. A bound topic is compared by the
    text it keeps, not by resolving both directories: that is a look at the workspace's disk, and LOCK is held."""
    value = stored or str(directory)
    with LOCK:
        path = ctx.history_path.parent / "topic.json"
        data = read_json(path)
        # Legacy topics with a session are already bound.
        if (data.get("workspace_locked") or ctx.session_path.exists()) and data["workdir"] != value:
            raise ValueError("本话题已绑定工作区，请在其他工作区新开话题")
        data.update(workspace_name=name, workdir=value, workspace_locked=True)
        write_json(path, data, ensure_ascii=False, indent=2)


def home_start(data) -> bool:
    """Whether a topic (its topic.json ``data``) started in the home (core/home.py): its rules show the home block and
    the repositories it uses, not a workspace. A topic from before the home keeps its workspace."""
    return isinstance(data, dict) and data.get("home_start") is True


def start_marks(state_dir, home) -> dict:
    """What ``mark_home`` records of where a topic starts in ``home``, read before LOCK (rule 2): ``home`` and, when
    ``home.json`` is there, its ``runs_template`` now (core/home.py ``of`` and ``for_topic`` read them back, so a service
    moved to another home, or a template changed after, leaves the topic where it started)."""
    from covey.core import home as homes

    template = homes.read(state_dir).runs_template if homes.configured(state_dir) else ""
    return {"home": str(home or ""), "runs_template": template}


def mark_home(data: dict, *, title: str = "", now: float | None = None, home="", runs_template: str = "") -> dict:
    """``data`` (a topic.json being written, under LOCK) marked as started in the home: ``home_start``, and once its
    ``started_at`` and ``slug`` (core/home.py ``slug`` of ``title``), which app/turns/home_turn.py ``outputs_dir`` names the
    topic's outputs directory by, so it never moves after (a missing start would be each day's date); once too, when
    given (``start_marks``, with the binding of its workdir), the ``home`` it starts in and the ``runs_template`` it
    starts with (an older release reads past both). Every writer of ``home_start`` comes here: the
    butler's and the page's topics (app/butler/butler_topics.py bind_topic), the launch card's (app/launch/launch_submit.py), a
    project's lead (app/project/projects.py) and a fork (app/butler/forks.py). ``data``."""
    import time

    from covey.core.home import slug

    data["home_start"] = True
    if not isinstance(data.get("started_at"), (int, float)) or isinstance(data.get("started_at"), bool):
        data["started_at"] = time.time() if now is None else now
    if not str(data.get("slug") or "").strip():
        data["slug"] = slug(title)
    for key, value in (("home", str(home or "")), ("runs_template", runs_template)):
        if isinstance(value, str) and value.strip() and not (isinstance(data.get(key), str) and data[key].strip()):
            data[key] = value
    return data


def update_repos(state_dir: Path, topic_id: str, change, *, key="repos") -> list:
    """``change(repos) -> repos`` applied to the topic's topic.json ``repos`` (``key``: another list of dicts, as
    ``devices``, ``update_devices``) under LOCK; the list
    written, [] when the topic is not there. Nothing is written when nothing changed. Like every topic.json writer it
    holds LOCK of its own process only: the read, the change and the write follow each other at once (no git, no
    network in between), so another process's write of the same moment is the one window left, as for the others. Read
    first without LOCK: a change that changes nothing (most turns' end) takes no lock at all (T870 Wave 3.5: the end of
    every turn waited on it before its answer went out)."""
    path = topic_file(Path(state_dir), topic_id)

    def read():
        data = read_json(path)
        return data, [dict(item) for item in data.get(key) or () if isinstance(item, dict)]
    try:
        _, before = read()
    except (OSError, ValueError):
        return []
    after = change([dict(item) for item in before])
    if after == before:
        return after
    with LOCK:
        try:
            data, before = read()
        except (OSError, ValueError):
            return []
        after = change([dict(item) for item in before])
        if after != before:
            data[key] = after
            write_json(path, data, ensure_ascii=False, indent=2)
        return after


def update_devices(state_dir: Path, topic_id: str, change) -> list:
    """``change(devices) -> devices`` on the topic's topic.json ``devices`` (core/device_access.py ``fold``), as
    ``update_repos`` does it."""
    return update_repos(state_dir, topic_id, change, key="devices")


def topic_number(state_dir: Path, topic_id: str) -> int:
    """A short number shown on a topic's cards (T12), so the topic can be named and found. 0 if there is no topic, or
    it has no number: the butler, a project's lead, a 咨询通道, and the topics from before numbering.

    Only read, never given here: a number is given once, when ``_place`` makes the topic. Giving one on a read let any
    process that read a topic number it, and a script run outside the Bridge (which cannot tell a project's lead from a
    topic there) numbered projects' leads that way. Read without a lock and kept from then on (a number never
    changes): every card, the 专项卡 each second for each of its topics and the board ask for it."""
    if not topic_id:
        return 0
    key = (str(Path(state_dir)), topic_id)
    number = _numbers.get(key)
    if number is not None:
        return number
    path = topic_file(state_dir, topic_id)
    try:
        data = json.loads(file_cache.read_text(path))  # From memory on the web page's threads with the 本机实时通道 on.
    except (OSError, ValueError):
        return 0
    if not butler.traits(topic_id, data.get("chat_id")).numbered:
        return 0  # The butler (app/butler/butler.py) is no numbered topic.
    number = data.get("topic_number")
    if type(number) is not int:
        return 0
    _numbers[key] = number
    return number


def topic_label(state_dir: Path, topic_id: str) -> str:
    number = topic_number(state_dir, topic_id)
    return f"T{number}" if number else ""


@dataclasses.dataclass(frozen=True)
class TopicNumberIndex:
    """Incremental directory-mtime-validated index of numbered topics under ``<state>/topics``."""

    by_chat_num: Mapping[tuple[str, int], str]
    by_num: Mapping[int, tuple[str, str]]
    entries: Mapping[str, tuple[int, str, bool]]


_EMPTY_TOPIC_INDEX = TopicNumberIndex(
    by_chat_num=MappingProxyType({}),
    by_num=MappingProxyType({}),
    entries=MappingProxyType({}),
)


_TOPIC_INDEX_LOCK = threading.Lock()
_TOPIC_INDEX_TTL = 60.0
_TOPIC_INDEX_SETTLE = 2.0
_TOPIC_INDEX_MAX_STATES = 16
_TOPIC_INDEX_GEN = 0
# str(topics_dir) -> (stamp, settled, checked_at, known_folders, index)
# known_folders: topic_id -> (topic_number, chat_id, proxy, has_json)
_TOPIC_INDEX_CACHE: collections.OrderedDict[str, tuple] = collections.OrderedDict()


def clear_topic_number_index(state_dir: Path | str | None = None) -> None:
    """Clear the cached T-number index for ``state_dir``, or all state dirs when omitted."""
    global _TOPIC_INDEX_GEN
    with _TOPIC_INDEX_LOCK:
        _TOPIC_INDEX_GEN += 1
        if state_dir is None:
            _TOPIC_INDEX_CACHE.clear()
        else:
            _TOPIC_INDEX_CACHE.pop(str(Path(state_dir) / "topics"), None)
            _TOPIC_INDEX_CACHE.pop("db:" + str(Path(state_dir)), None)


def _db_topic_number_index(state_dir: Path) -> TopicNumberIndex:
    """The shared index built from the ``topics`` table: no topic folder or topic.json exists on disk in DB mode, so the
    directory stamp the file-mode index trusts says nothing. The cache is keyed on the table's newest change
    (state_adapter.newest_change), which every topic create, number, rebind, proxy change and delete moves: not on its
    newest ``updated_at``, which a change in the same second or after the clock went back leaves where it was."""
    global _TOPIC_INDEX_GEN
    key = "db:" + str(state_dir)
    numbered = {"topic_number": {"gt": 0}}
    stamp = state_adapter.newest_change(state_dir, ("topics",))
    with _TOPIC_INDEX_LOCK:
        start_gen = _TOPIC_INDEX_GEN
        cached = _TOPIC_INDEX_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _TOPIC_INDEX_CACHE.move_to_end(key)
            return cached[4]
    by_chat_num: dict[tuple[str, int], str] = {}
    by_num: dict[int, tuple[str, str]] = {}
    index_entries: dict[str, tuple[int, str, bool]] = {}
    for doc in state_adapter.list_topics(state_dir, where=numbered, columns="full"):
        name, num, tchat = str(doc["topic_id"]), int(doc["topic_number"]), str(doc.get("chat_id") or "")
        by_chat_num[(tchat, num)] = name
        by_num.setdefault(num, (name, tchat))
        index_entries[name] = (num, tchat, bool(doc.get("proxy")))
    index = TopicNumberIndex(
        by_chat_num=MappingProxyType(by_chat_num),
        by_num=MappingProxyType(by_num),
        entries=MappingProxyType(index_entries),
    )
    with _TOPIC_INDEX_LOCK:
        if _TOPIC_INDEX_GEN == start_gen:
            _TOPIC_INDEX_GEN += 1
            _TOPIC_INDEX_CACHE[key] = (stamp, True, time.monotonic(), {}, index)
            _TOPIC_INDEX_CACHE.move_to_end(key)
            while len(_TOPIC_INDEX_CACHE) > _TOPIC_INDEX_MAX_STATES:
                _TOPIC_INDEX_CACHE.popitem(last=False)
    return index


def topic_number_index(state_dir: Path | str) -> TopicNumberIndex:
    """Incremental directory-mtime-validated index of ``<state>/topics/*/topic.json`` -> T number, supporting O(1)
    positive lookups and O(1) negative misses without repeated full directory scans on network storage."""
    global _TOPIC_INDEX_GEN
    if state_adapter.recent_mode_of(state_dir) == "db":
        return _db_topic_number_index(Path(state_dir))
    base = Path(state_dir) / "topics"
    try:
        st = file_cache.retry_transient(lambda: os.stat(base))
    except OSError:
        return _EMPTY_TOPIC_INDEX
    key = str(base)
    stamp = (st.st_ino, st.st_mtime_ns)
    now_mono = time.monotonic()
    with _TOPIC_INDEX_LOCK:
        start_gen = _TOPIC_INDEX_GEN
        cached = _TOPIC_INDEX_CACHE.get(key)
        if cached is not None:
            _TOPIC_INDEX_CACHE.move_to_end(key)
            if cached[0] == stamp and cached[1] and (now_mono - cached[2]) < _TOPIC_INDEX_TTL:
                return cached[4]
            known = dict(cached[3])
        else:
            known = {}

    # Compute settled before scanning so a long NFS scan never treats a freshly-written directory as already settled.
    settled = (time.time() - st.st_mtime) >= _TOPIC_INDEX_SETTLE

    def _scan_dirs() -> list[str]:
        found: list[str] = []
        with os.scandir(base) as entries:
            for entry in entries:
                name = entry.name
                if name == "aliases" or name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        found.append(name)
                except OSError:
                    continue
        found.sort()
        return found

    try:
        names = file_cache.retry_transient(_scan_dirs)
    except OSError:
        return _EMPTY_TOPIC_INDEX

    updated: dict[str, tuple[int, str, bool, bool]] = {}
    for name in names:
        prev = known.get(name)
        if prev is not None and (prev[0] > 0 or (prev[3] and settled)):
            updated[name] = prev
            continue
        data = read_object(base / name / "topic.json")
        num = data.get("topic_number")
        if type(num) is int and num > 0:
            updated[name] = (num, str(data.get("chat_id") or ""), bool(data.get("proxy")), True)
        else:
            updated[name] = (0, "", False, bool(data))

    by_chat_num: dict[tuple[str, int], str] = {}
    by_num: dict[int, tuple[str, str]] = {}
    index_entries: dict[str, tuple[int, str, bool]] = {}
    for name, (num, tchat, proxy, _has_json) in updated.items():
        if num > 0:
            by_chat_num[(tchat, num)] = name
            by_num.setdefault(num, (name, tchat))
            index_entries[name] = (num, tchat, proxy)
    index = TopicNumberIndex(
        by_chat_num=MappingProxyType(by_chat_num),
        by_num=MappingProxyType(by_num),
        entries=MappingProxyType(index_entries),
    )

    with _TOPIC_INDEX_LOCK:
        if _TOPIC_INDEX_GEN == start_gen:
            _TOPIC_INDEX_GEN += 1
            _TOPIC_INDEX_CACHE[key] = (stamp, settled, time.monotonic(), updated, index)
            _TOPIC_INDEX_CACHE.move_to_end(key)
            while len(_TOPIC_INDEX_CACHE) > _TOPIC_INDEX_MAX_STATES:
                _TOPIC_INDEX_CACHE.popitem(last=False)
        else:
            fresher = _TOPIC_INDEX_CACHE.get(key)
            if fresher is not None:
                _TOPIC_INDEX_CACHE.move_to_end(key)
                return fresher[4]
    return index


def find_topic_by_number(state_dir: Path | str, label_or_num: str | int, chat_id: str = "") -> dict | None:
    """Locate a topic's metadata dict by short label (``T12``) or positive integer number."""
    raw = str(label_or_num or "").strip().upper()
    if raw.startswith("T"):
        raw = raw[1:]
    if not raw.isdigit():
        return None
    wanted = int(raw)
    if wanted <= 0:
        return None
    target_chat = str(chat_id or "")
    for attempt in range(2):
        index = topic_number_index(state_dir)
        if target_chat:
            tid = index.by_chat_num.get((target_chat, wanted), "")
        else:
            found = index.by_num.get(wanted)
            tid = found[0] if found else ""
        if not tid:
            return None
        data = read_object(topic_file(Path(state_dir), tid))
        if data.get("topic_number") == wanted and (not target_chat or str(data.get("chat_id") or "") == target_chat):
            return {**data, "topic_id": tid}
        if attempt == 0:
            clear_topic_number_index(state_dir)
    return None


_titles: dict[tuple[str, str], "Title"] = {}  # (state dir, topic id) -> its Title, as worked out last.
# A half-width colon or comma next to a Chinese character (验收:睡 70 秒) reads as the full-width one.
_HALF_WIDTH = re.compile(r"(?<=[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef])\s*([:,])\s*"
                         r"|\s*([:,])\s*(?=[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef])")
_FULL_WIDTH = {":": "：", ",": "，"}


def shown_title(text: Any) -> str:
    """A title as every card shows it: its whitespace one space, a half-width colon or comma beside a Chinese
    character full-width."""
    text = " ".join(str(text or "").split())
    return _HALF_WIDTH.sub(lambda match: _FULL_WIDTH[match.group(1) or match.group(2)], text)


TITLE_CHARS = limits.TOPIC_TITLE_CHARS  # Of a title the owner gives a topic (``set_topic_title``).


TITLED, FIRST, STAND_IN = "titled", "first", "stand-in"  # Where a Title comes from.


@dataclasses.dataclass(frozen=True)
class Title:
    """A topic's title (``topic_title``) worked out at ``stamp`` (its topic.json's, core/file_cache.py stamp): ``text``, and where
    it comes from (``source``): TITLED, topic.json's own; FIRST, its first user message; STAND_IN, neither there yet: its first
    task's title, else its 要点 (``_fallback_topic_title``). A stand-in has ``history``, ((history.jsonl, its stamp then),):
    it is worked out again once that file changes, for its first message may come since."""
    stamp: tuple | None
    text: str
    source: str
    history: tuple = ()


def topic_title(state_dir: Path, topic_id: str) -> str:
    """The topic's title, the one every card, the board and the butler name it by (C9): the name the owner gave it
    (topic.json ``custom_title``, ``set_topic_title``: the page's 改名, the butler's topic_rename), else the first
    line of the title the butler gave it (topic.json ``origin.title``, app/butler/butler_topics.py), else the first line
    that says something of its first user message (core/turn_words.py request_line: not a heading the Bridge put
    before the words), as ``shown_title`` writes it; "" without either. The caller cuts it to its own length. Kept
    until topic.json changes (a stand-in, until history.jsonl does too: ``Title``). A first message history.jsonl cannot
    give now (its passing error) leaves the title kept before, else the stand-in, neither kept: the next call reads it again."""
    if not topic_id:
        return ""
    path = topic_file(state_dir, topic_id)
    stamp = file_cache.stamp(path)  # The web page's threads: kept with the 本机实时通道 on (core/file_cache.py).
    if stamp is None:
        return ""
    kept = _titles.get((str(state_dir), topic_id))
    if _holds(kept, stamp):
        return kept.text
    try:
        data = json.loads(file_cache.read_text(path))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    try:
        return title_of(state_dir, topic_id, data, stamp).text
    except Unreadable:
        return kept.text if kept is not None else shown_title(_fallback_topic_title(state_dir, topic_id))


def title_of(state_dir: Path, topic_id: str, data: dict, stamp=None) -> Title:
    """The ``Title`` of a topic whose topic.json is ``data``, read by the caller (app/web/web_catalog.py: its number and project
    come from the same read) after taking ``stamp`` (its file_cache stamp). A title ``data`` has is the one (never one kept
    under ``stamp``: the file may have changed since it was taken, renamed or its name taken back); without one, the title of
    its first message kept under ``stamp`` (or a stand-in, while history.jsonl is as it was), else worked out from history.jsonl
    and kept, when topic.json is still at ``stamp``. Unreadable when history.jsonl cannot be read now (or a read of it finds
    nothing while a stat finds it): no stand-in takes the place of its first message and nothing is kept."""
    key = (str(state_dir), topic_id)
    origin, custom = data.get("origin"), data.get("custom_title")
    own = custom if isinstance(custom, str) and custom.strip() else origin.get("title") if isinstance(origin, dict) else None
    own = own.strip().split("\n")[0] if isinstance(own, str) else ""
    if own:
        title = Title(stamp, shown_title(own), TITLED)
    else:
        kept = _titles.get(key)
        if kept is not None and kept.source != TITLED and _holds(kept, stamp):
            return kept
        history = topic_file(state_dir, topic_id).parent / "history.jsonl"
        try:
            seen = _stamp_of(history)  # Before the read: a message written meanwhile changes it.
        except OSError as exc:
            raise Unreadable(f"{history.name} 查不了：{type(exc).__name__}") from exc
        line = request_line(_first_user_message(history, seen))
        title = (Title(stamp, shown_title(line), FIRST) if line else
                 Title(stamp, shown_title(_fallback_topic_title(state_dir, topic_id)), STAND_IN, ((history, seen),)))
    # Kept only when topic.json is as the stamp said after the read: the title is then of the file at that stamp. A topic
    # without one yet is read again: its first message may come.
    if title.text and stamp is not None and file_cache.stamp(topic_file(state_dir, topic_id)) == stamp:
        _titles[key] = title
    return title


def _holds(kept, stamp) -> bool:
    """Whether the Title ``kept`` (or None) is still the topic's at ``stamp`` of its topic.json: worked out at it and, a stand-in,
    at its history.jsonl as it is now (a stat of it that fails says it may not be)."""
    if kept is None or kept.stamp != stamp:
        return False
    try:
        return all(_stamp_of(path) == seen for path, seen in kept.history)
    except OSError:
        return False


def _stamp_of(path) -> tuple | None:
    """(inode, mtime_ns, size) of ``path`` as it is now (not the 本机实时通道's, which may be a little behind), None when there is
    no such file; another OSError raised."""
    try:
        stat = file_cache.retry_transient(lambda: os.stat(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _fallback_topic_title(state_dir: Path, topic_id: str) -> str:
    """Fallback title when topic.json and history.jsonl have no user line: first job's title/user_text, else gist."""
    for record in topic_job_records(state_dir, topic_id):
        for candidate in (record.get("title"), record.get("user_text")):
            line = request_line(candidate)
            if line:
                return line
    gist = read_object(state_dir / "topics" / topic_id / "gist.json")
    for field in ("essence", "goal"):
        line = request_line(gist.get(field))
        if line:
            return line
    return ""


def _first_user_message(path: Path, seen) -> str:
    """The text of the first user message the topic's history keeps (among its first 20 rows), '' without one (no history,
    or none among them); Unreadable when the history is there but cannot be read now: a read that fails, or one that finds no
    file while ``seen`` (its stamp, taken before) says it holds something (history_storage.history_lines passes over a file
    a stat says is not there)."""
    lines, count = history_lines(path), 0
    try:
        for count, line in enumerate(lines, 1):
            if count > 20:
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") == "user":
                return str(row.get("display_content") or row.get("content") or "")
    except OSError as exc:
        raise Unreadable(f"{path.name} 读不出来：{type(exc).__name__}") from exc
    finally:
        lines.close()
    if not count and seen is not None and seen[2]:
        raise Unreadable(f"{path.name} 读的时候说不在，查却还在")
    return ""


@dataclasses.dataclass(frozen=True)
class _Place:
    """Where an event goes (``_place``): its topic's id, topic.json and its contents."""
    topic_id: str
    path: Path
    data: dict
    existing: bool  # topic.json was there when looked at.
    pending: bool  # Something must still be written: the topic made, its Harness pinned or an alias (only when not writing).


def _place(ctx, event, base: Path, legacy_harness_id, *, write: bool, make: bool = True) -> _Place:
    """The topic ``event`` goes to (``context_for_topic``), found by its aliases. ``write`` False: nothing is written, and
    ``pending`` says whether something would be. ``write`` True (the caller holds _LOCK): the topic is made (only when
    ``make``: ``ctx`` is the one a new topic starts from; else it stays pending), its Harness pinned and the aliases written
    as needed."""
    chat_id = str(event.get("chat_id") or "")
    message_id = str(event.get("message_id") or event.get("id") or "")
    root_id = str(event.get("root_id") or "")
    thread_id = str(event.get("thread_id") or "")
    # Root/message aliases also work when a later event omits thread_id.
    # Parent aliases cover replies to a message already seen in the topic.
    parent_id = str(event.get("parent_id") or "")
    identifiers = list(dict.fromkeys(value for value in (root_id, thread_id, message_id) if value))
    topic_id = _key(chat_id, root_id or parent_id or message_id)
    # In a thread, with the butler on, only the quoted message's routes_to counts (the butler's
    #  card is in the owner's message's thread, so quoting it there is the topic it handed on to; the
    # thread is not that topic's). With the butler off (COVEY_BUTLER=0) a thread stays its root's.
    quoted = _routes_to(base, chat_id, parent_id) if not thread_id or butler.enabled() else ""
    if quoted:
        # A reply quoting a message routed to a topic (``route_message``): its chain's root is the owner's
        # message, the butler's, so the quoted message decides, and only this message becomes the topic's
        # alias.
        topic_id, identifiers = quoted, [message_id]
    found = bool(quoted)
    db_mode = state_adapter.is_db_mode(ctx.state_dir)
    for identifier in [] if quoted else [*identifiers, parent_id]:
        if not identifier:
            continue
        alias = _alias_path(base, chat_id, identifier)
        if db_mode:
            alias_row = state_adapter.read_topic_alias(ctx.state_dir, alias.stem)
            if alias_row and alias_row.get("topic_id"):
                topic_id, found = str(alias_row["topic_id"]), True
                break
        elif alias.exists():
            topic_id, found = json.loads(alias.read_text())["topic_id"], True
            break
    above = root_id or parent_id
    above_exists = (
        state_adapter.topic_exists(ctx.state_dir, topic_id)
        if db_mode else (base / topic_id / "topic.json").exists()
    )
    if (not found and not thread_id and above and above != message_id
            and not above_exists):
        # A reply at the chat's top level quoting a message no topic knows (a group member's, an older one; T1056): the
        # topic is this message's own, its cards under it where the @ was, not in the quoted message's thread. Only this
        # message becomes its alias: a later reply to the quoted one is no turn of it. What it quotes still reaches the
        # model (enrich_incoming_event reads parent_id from the event, not from the topic).
        root_id = parent_id = ""
        topic_id, identifiers = _key(chat_id, message_id), [message_id]
    if not thread_id and butler.is_butler_topic(topic_id, chat_id) and not butler.enabled():
        # The butler off (COVEY_BUTLER=0; its records stay): a top-level reply quoting one of the butler's
        # messages is a new message like any other, its own topic; the butler's messages stay its own.
        root_id = parent_id = ""
        topic_id, identifiers = _key(chat_id, message_id), [message_id]
    path = base / topic_id / "topic.json"
    if db_mode:
        loaded = state_adapter.read_topic(ctx.state_dir, topic_id)
        existing = loaded is not None
        data = loaded if loaded is not None else {}
    else:
        existing = path.exists()
        data = json.loads(path.read_text()) if existing else {}
    if not existing:
        if not write or not make:
            return _Place(topic_id, path, {}, False, True)
        data = {
            "topic_id": topic_id, "chat_id": chat_id,
            "root_id": root_id or parent_id or message_id, "thread_id": thread_id,
            "workspace_name": ctx.workspace_name, "workdir": devices.stored_value(ctx),
            "topic_number": _next_topic_number(ctx.state_dir),
        }
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    if ctx.options.get("harness_id") and not data.get("harness_id"):
        if not write:
            return _Place(topic_id, path, data, existing, True)
        # Unified routing pins old unbound topics to Codex even when this bot's new default changed.
        name = legacy_harness_id if existing and legacy_harness_id else ctx.options["harness_id"]
        data.update(harness_id=name, binding_revision=1)
        write_private_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    for identifier in identifiers:
        alias = _alias_path(base, chat_id, identifier)
        if db_mode:
            existing_alias = state_adapter.read_topic_alias(ctx.state_dir, alias.stem)
            if existing_alias is not None and existing_alias.get("topic_id") == topic_id:
                continue
            if not write:
                return _Place(topic_id, path, data, existing, True)
            with _alias_lock(alias):
                existing_alias = state_adapter.read_topic_alias(ctx.state_dir, alias.stem)
                if existing_alias is None or existing_alias.get("topic_id") != topic_id:
                    state_adapter.upsert_topic_alias(
                        ctx.state_dir,
                        alias.stem,
                        topic_id,
                        chat_id=chat_id,
                        identifier=identifier,
                        routes_to=str((existing_alias or {}).get("routes_to") or ""),
                    )
            continue
        if alias.exists() and json.loads(alias.read_text()).get("topic_id") == topic_id:
            continue
        if not write:
            return _Place(topic_id, path, data, existing, True)
        with _alias_lock(alias):
            if not alias.exists() or json.loads(alias.read_text()).get("topic_id") != topic_id:
                write_private_text(alias, json.dumps({"topic_id": topic_id}) + "\n")
    return _Place(topic_id, path, data, existing, False)


def context_for_topic(ctx: Any, event: dict[str, Any], sessions_dir: Any, *, legacy_harness_id: str | None = None,
                      default=None) -> Any:
    """``ctx`` in the topic of ``event``: found by its aliases, made when it is new. ``default()``, when given, is the
    context a new topic starts from (core/workspaces.py topic_context: the default workspace), asked for only when the
    topic is still to be made. Looked up without a lock first: a message or a click in a topic that is there, its aliases
    written, takes none, so a read hung on the network disk holds up its own thread alone. What must be written is
    written under _LOCK, everything looked up again there (T680)."""
    chat_id = str(event.get("chat_id") or "")
    message_id = str(event.get("message_id") or event.get("id") or "")
    if not chat_id or not message_id:
        return ctx
    base = ctx.state_dir / "topics"
    place = _place(ctx, event, base, legacy_harness_id, write=False)
    defaulted = default is None
    while place.pending:
        if not place.existing and not defaulted:
            # Before _LOCK: it may take LOCK (core/workspaces.py load_config), which comes first.
            ctx, defaulted = default(), True
        with _LOCK:
            place = _place(ctx, event, base, legacy_harness_id, write=True, make=defaulted)
    return _entered(ctx, place.topic_id, place.path, place.data, message_id, sessions_dir)


def rootless_context(ctx: Any, data: dict, sessions_dir: Any) -> Any:
    """``ctx`` in the topic whose topic.json is ``data`` when it has no root message to address it by: a project's lead
    (core/projects.py), the butler's (app/butler/butler.py). No event finds such a topic by a message of it here: one with no
    message id gets the default workspace's context, of no topic (core/workspaces.py topic_context), whose history sits
    at the state directory's top and whose topic.json is not there (T1170: an answer's continuation of a lead's task,
    queued for its task runner, was refused with "模型配置无法确认。[Errno 2] … <state>/topic.json"). Its answer is a new
    message at the chat's top level. Nothing is read or written: ``data`` is the topic.json the caller read. ValueError
    for one that names no topic."""
    topic_id = str(data.get("topic_id") or "")
    if Path(topic_id).name != topic_id or topic_id in {"", ".."}:
        raise ValueError("话题记录没有写明是哪个话题，任务未提交")
    return _entered(ctx, topic_id, topic_file(ctx.state_dir, topic_id), data, "", sessions_dir)


def _entered(ctx: Any, topic_id: str, path: Path, data: dict, message_id: str, sessions_dir: Any) -> Any:
    """``ctx`` in topic ``topic_id`` (its topic.json at ``path``, its contents ``data``), as the event of ``message_id``
    ('' for none) reaches it."""
    # A device value (``gpu1:/home/me/proj``) becomes the stand-in and the device's directory; one for a device that
    # devices.json no longer lists still does (refused by name when a turn starts, app/turns/runs.py).
    binding = devices.bind_workdir(ctx, data["workdir"], strict=False)
    workdir = binding.workdir
    # The butler's topic has no root: each message is answered quoting it, at the chat's top level.
    # Unwrap synthetic edit IDs to their real Feishu message ID, and clear non-om_ synthetic IDs so no
    # reply call ever passes a synthetic key to Feishu.
    top_level = butler.traits(topic_id, data.get("chat_id")).top_level
    reply_to = normalize_reply_target(message_id if top_level else data.get("root_id"))
    return dataclasses.replace(
        ctx, topic_id=topic_id, reply_to_message_id=reply_to,
        workspace_name=data["workspace_name"], workdir=workdir,
        **({"device": binding.device, "remote_workdir": binding.remote_workdir}
           if binding.device or getattr(ctx, "device", "") else {}),
        history_path=path.parent / "history.jsonl",
        session_path=path.parent / ctx.session_path.name,
        sessions_dir=sessions_dir(workdir),
        options={**ctx.options, **({"harness_id": data["harness_id"],
                                   "binding_revision": data.get("binding_revision", 1)}
                                  if data.get("harness_id") else {})},
    )


def _routes_to(base: Path, chat_id: str, parent_id: str) -> str:
    """The topic ``parent_id``'s alias routes a quote of it to (``route_message``), or ''."""
    if not parent_id:
        return ""
    alias = _alias_path(base, chat_id, parent_id)
    if state_adapter.is_db_mode(base.parent):
        row = state_adapter.read_topic_alias(base.parent, alias.stem)
        return str((row or {}).get("routes_to") or "")
    try:
        return str(json.loads(alias.read_text()).get("routes_to") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def remember_topic_message(state_dir: Path, topic_id: str, chat_id: str, message_id: str) -> None:
    """Persist outgoing card aliases so callbacks need no network lookup. Written once, under the alias's own lock (one
    already there is left as it is), never _LOCK: each card sent and each message of the butler's writes one (T680)."""
    if not topic_id or not chat_id or not message_id:
        return
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    if state_adapter.is_db_mode(state_dir):
        if state_adapter.read_topic_alias(state_dir, path.stem) is not None:
            return
        with _alias_lock(path):
            if state_adapter.read_topic_alias(state_dir, path.stem) is None:
                state_adapter.upsert_topic_alias(
                    state_dir, path.stem, topic_id, chat_id=chat_id, identifier=message_id
                )
        return
    if path.exists():
        return
    with _alias_lock(path):
        if not path.exists():
            write_private_text(path, json.dumps({"topic_id": topic_id}) + "\n")


def move_topic_message(state_dir: Path, topic_id: str, chat_id: str, message_id: str) -> None:
    """Make the card message ``message_id`` belong to ``topic_id``, whichever topic it belonged to: the owner's
    message a 话题区 takes as its root (``claim_area_root``); clicks on it and replies quoting it go to that topic from then on. Every other
    alias is written once (``remember_topic_message``)."""
    if not topic_id or not chat_id or not message_id:
        return
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    with _alias_lock(path):
        if state_adapter.is_db_mode(state_dir):
            state_adapter.upsert_topic_alias(state_dir, path.stem, topic_id, chat_id=chat_id, identifier=message_id)
            return
        write_private_text(path, json.dumps({"topic_id": topic_id}) + "\n")


def route_message(state_dir: Path, chat_id: str, message_id: str, topic_id: str, *, holder: str = "") -> None:
    """A top-level reply quoting the message ``message_id`` goes to ``topic_id`` (``context_for_topic``,
    app/butler/butler.py app_for), while the message stays whose it was: a reply the Bridge sends to it stays where that
    topic's replies go (feishu/message_request.py reply_in_thread). For the butler's card that handed work to one
    话题区 alone, and a relay quoting it (app/butler/butler_relay.py: 引用直达)."""
    if not topic_id or not chat_id or not message_id:
        return
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    with _alias_lock(path):
        if state_adapter.is_db_mode(state_dir):
            existing = state_adapter.read_topic_alias(state_dir, path.stem) or {}
            owner_tid = str(existing.get("topic_id") or holder or topic_id)
            if existing.get("routes_to") != topic_id:
                state_adapter.upsert_topic_alias(
                    state_dir,
                    path.stem,
                    owner_tid,
                    chat_id=chat_id,
                    identifier=message_id,
                    routes_to=topic_id,
                )
            return
        try:
            alias = json.loads(path.read_text())
        except (OSError, ValueError):
            alias = {}
        # A message no topic knew yet is ``holder``'s (the butler's card), else the topic's.
        alias = alias if isinstance(alias, dict) and alias.get("topic_id") else {"topic_id": holder or topic_id}
        if alias.get("routes_to") != topic_id:
            write_private_text(path, json.dumps({**alias, "routes_to": topic_id}) + "\n")


def routed_topic(state_dir: Path, chat_id: str, message_id: str) -> str:
    """The topic a quote of ``message_id`` goes to by ``route_message``, or ''."""
    if not chat_id or not message_id:
        return ""
    return _routes_to(state_dir / "topics", chat_id, message_id)


def message_topic(state_dir: Path, chat_id: str, message_id: str) -> str:
    """The topic a message (or a card the bridge sent) belongs to, or ''."""
    if not chat_id or not message_id:
        return ""
    alias = file_cache.read_object_cached(_alias_path(state_dir / "topics", chat_id, message_id), copy_result=False)
    return str(alias.get("topic_id") or "")


def has_topic_message(state_dir: Path, chat_id: str, message_id: str) -> bool:
    path = _alias_path(state_dir / "topics", chat_id, message_id)
    if state_adapter.is_db_mode(state_dir):
        return state_adapter.read_topic_alias(state_dir, path.stem) is not None
    return path.exists()


def label_title(state_dir, topic_id, unknown=""):
    """(T number, title) of ``topic_id`` as topic.json has them now, read only: "" for a topic without a number
    yet (``topic_number`` gives one), ``unknown`` for no title (``topic_title``)."""
    if not topic_id:
        return "", unknown
    if projects.enabled():  # A project's lead is the board's cell of the project (core/projects.py cells): its name.
        record = projects.lead_record(state_dir, topic_id, readonly=True)
        if record:
            return "专项", " ".join(str(record.get("name") or "").split()) or unknown
    number = _numbers.get((str(Path(state_dir)), topic_id))  # Kept by topic_number: a number never changes.
    if number is None:
        number = read_object(topic_file(Path(state_dir), topic_id)).get("topic_number")
    return (f"T{number}" if type(number) is int else ""), topic_title(Path(state_dir), topic_id) or unknown


def claim_area_root(state_dir, chat_id: str, message_id: str) -> str:
    """The owner's message ``message_id`` made the root of a 话题区 (app/butler/butler_topics.py topic_start, app/butler/forks.py
    a fork the butler opens): the butler's message until now, from now on the topic's whose key it makes
    (its first context makes the topic, replies to it go in its thread). That topic's id."""
    topic_id = topic_key(chat_id, message_id)
    move_topic_message(Path(state_dir), topic_id, chat_id, message_id)
    return topic_id


DELIVERY_MODE = "delivery_mode"
BRANCH_QUIET = "branch_quiet"
# (state dir, topic id) of the topics made as no branch (``is_branch_hidden``), kept from their first read.
_no_branch: set[tuple[str, str]] = set()


def _valid_topic_key(topic_id: object) -> bool:
    if not isinstance(topic_id, str) or not topic_id:
        return False
    if topic_id in (".", "..") or "/" in topic_id or "\\" in topic_id or "\x00" in topic_id or ".." in topic_id:
        return False
    return True


def topic_delivery_mode(state_dir, topic_id) -> str:
    """``topic_id``'s topic.json ``delivery_mode`` (e.g. ``branch_quiet``), '' when absent or unreadable."""
    if not isinstance(state_dir, (str, os.PathLike)) or not state_dir or not _valid_topic_key(topic_id):
        return ""
    raw = file_cache.read_object_cached(topic_file(Path(state_dir), topic_id), copy_result=False).get(DELIVERY_MODE)
    return raw.strip() if isinstance(raw, str) else ""


def is_branch_quiet(state_dir, topic_id) -> bool:
    """Whether ``topic_id`` is a Feishu-quiet branch topic without a real Feishu thread root.

    Quiet branches keep full multi-turn state and updates on the web workbench while emitting no Feishu lobby
    root card, relay/stop card, or Feishu board unread noise. If a topic ever carries a real Feishu ``om_``
    root message ID, normal Feishu viewing/threading remains intact.
    """
    if not isinstance(state_dir, (str, os.PathLike)) or not state_dir or not _valid_topic_key(topic_id):
        return False
    return _quiet_in(file_cache.read_object_cached(topic_file(Path(state_dir), topic_id), copy_result=False))


def _quiet_in(data) -> bool:
    """``is_branch_quiet`` of the topic whose topic.json is ``data``."""
    return data.get(DELIVERY_MODE) == BRANCH_QUIET and not feishu_reply_id(data.get("root_id"))


def topic_branch_meta(state_dir, topic_id) -> dict:
    """``topic_id``'s ``branch`` metadata dict from topic.json (state/updated_at/mode/discard_reason), {} when absent."""
    if not isinstance(state_dir, (str, os.PathLike)) or not state_dir or not _valid_topic_key(topic_id):
        return {}
    raw = file_cache.read_object_cached(topic_file(Path(state_dir), topic_id), copy_result=False).get("branch")
    return dict(raw) if isinstance(raw, dict) else {}


def is_branch_discarded(state_dir, topic_id) -> bool:
    """Whether ``topic_id`` is a co-creation branch explicitly marked ``discarded``."""
    return topic_branch_meta(state_dir, topic_id).get("state") == "discarded"


def is_branch_hidden(state_dir, topic_id, include_quiet=False) -> bool:
    """Whether the lists leave ``topic_id`` out as a branch: one marked ``discarded``, or a Feishu-quiet one (``is_branch_quiet``)
    unless ``include_quiet`` (the web page's lists, which show those). The one place a list asks both: topic.json is read once,
    not once for each question (with the state database, each was a call to its service).

    A topic made as no branch is none for good: ``branched_from`` and ``delivery_mode`` are written together with its ``origin``
    (app/butler/butler_topics.py), and only a topic with ``branched_from`` is ever discarded (app/web/web_branch.py). So
    that is read once a process: a project's thousands of old topics are asked of again and again."""
    if not isinstance(state_dir, (str, os.PathLike)) or not state_dir or not _valid_topic_key(topic_id):
        return False
    key = (str(state_dir), topic_id)
    if key in _no_branch:
        return False
    data = file_cache.read_object_cached(topic_file(Path(state_dir), topic_id), copy_result=False)
    if isinstance(data.get("origin"), dict) and not any(data.get(field) for field in ("branched_from", "branch", DELIVERY_MODE)):
        _no_branch.add(key)
        return False
    branch = data.get("branch")
    if isinstance(branch, dict) and branch.get("state") == "discarded":
        return True
    return not include_quiet and _quiet_in(data)
