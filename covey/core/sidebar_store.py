"""网页侧栏跨设备同步的偏好 (data contract v112, docs/web.md 侧栏偏好): the owner's hand order of the groups and projects,
of the pinned topics and of the quiet topics inside each group or project, and the topic sort of the sidebar, in one small
file of the state directory (``FILE``). What stays in one browser alone (the sidebar's width, what is folded, a filter) is
not here.

The page changes it by what the owner meant (``sidebar_prefs``, one of ``OPS``), never by writing the whole of it: two
devices that each moved one row keep both moves. An order holds only the keys the owner arranged by hand (sparse): a key
the page no longer shows (a project gone quiet into history, a topic filtered away) keeps its place, and comes back to it.

Every write holds the file's cross-process lock (``shared_file_lock``, as core/avatars.py) and reads the file again under it
(core/state.py read_for_write: one that cannot be read now is never written over); ``revision`` moves on by one with each
change, nothing is written for a change that changes nothing; the listeners (``add_listener``: the web sync, which pushes the
``settings`` item ``sidebar``) are told after the lock is let go. Standard library and core only."""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from covey.core import file_cache
from covey.core import state as cstate
from covey.core.locks import defer_after_shared_lock, shared_file_lock
from covey.core.state import write_json

FILE = "sidebar-prefs.json"
SCHEMA = 1
SORTS = ("status", "recent", "number_desc", "number_asc")  # The four topic sorts of the sidebar; the first is the default.
OPS = ("set_sort", "reorder_groups", "reorder_pins", "reorder_bucket", "clear_order")
CLEAR_SCOPES = ("groups", "bucket", "all")
KEY_RE = re.compile(r"[0-9a-z]{6,128}")  # A group's or project's id (core/projects.py ID_RE) or a topic's id.
KEYS_MAX = 500  # Keys one change may name.
ORDER_MAX = 2000  # Keys one order keeps: past it the ones at its end go, logged.
BUCKETS_MAX = 500  # Groups and projects with a hand order of their topics.
logger = logging.getLogger(__name__)
_listeners: list = []
_listeners_lock = threading.Lock()


@dataclass(frozen=True)
class Change:
    """One ``sidebar_prefs`` of the page, checked (``parse``): ``op`` one of OPS; ``sort`` for set_sort; ``keys`` the new order
    of the keys named, for a reorder; ``bucket`` the group's or project's key for reorder_bucket and a clear of one bucket;
    ``scope`` one of CLEAR_SCOPES for clear_order."""
    op: str
    sort: str = ""
    keys: tuple = ()
    bucket: str = ""
    scope: str = ""


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def empty() -> dict:
    """What a state directory with no file says: the default sort, no hand order, ``revision`` 0."""
    return {"schema_version": SCHEMA, "topic_sort": SORTS[0], "group_order": [], "pin_order": [], "bucket_orders": {},
            "revision": 0, "updated_at": 0.0}


def _keys(value) -> list:
    """The valid keys of ``value``, once each, in their order; [] for anything not a list."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(key for key in value if isinstance(key, str) and KEY_RE.fullmatch(key)))


def normal(data) -> dict:
    """``data`` as read from the file brought to what this module writes: a field missing or not of its kind is its default
    (a file an older or a hand edit left), a key that is no key dropped."""
    data = data if isinstance(data, dict) else {}
    out = empty()
    if data.get("topic_sort") in SORTS:
        out["topic_sort"] = data["topic_sort"]
    out["group_order"], out["pin_order"] = _keys(data.get("group_order")), _keys(data.get("pin_order"))
    buckets = data.get("bucket_orders") if isinstance(data.get("bucket_orders"), dict) else {}
    out["bucket_orders"] = {bucket: kept for bucket, keys in buckets.items()
                            if isinstance(bucket, str) and KEY_RE.fullmatch(bucket) and (kept := _keys(keys))}
    revision, stamp = data.get("revision"), data.get("updated_at")
    out["revision"] = revision if isinstance(revision, int) and not isinstance(revision, bool) and revision > 0 else 0
    out["updated_at"] = float(stamp) if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) else 0.0
    return out


def read(state_dir, strict=False) -> dict:
    """The owner's sidebar preferences (``normal``), from the cached file: ``empty`` without one, or when it cannot be read now.
    ``strict`` (what is pushed to the page, app/web/web_sync.py push_sidebar): a file that is there and cannot be read now (a
    network disk's passing error, a file half written or broken) raises core/state.py Unreadable (an OSError) instead, so it
    is not taken for one with nothing in it."""
    if strict:
        return normal(cstate.read_for_write(path(state_dir)))  # No file: {}, so ``empty``.
    return normal(file_cache.read_object_cached(path(state_dir), copy_result=False))


def parse(payload) -> Change:
    """The page's ``sidebar_prefs`` payload as a ``Change``; ValueError says what is wrong with it."""
    if not isinstance(payload, dict) or payload.get("op") not in OPS:
        raise ValueError("侧栏偏好的操作不认识")
    op = payload["op"]
    if op == "set_sort":
        if payload.get("sort") not in SORTS:
            raise ValueError("排序方式只能是状态优先、最近活动、编号倒序或编号正序")
        return Change(op, sort=payload["sort"])
    if op == "clear_order":
        scope = payload.get("scope")
        if scope not in CLEAR_SCOPES:
            raise ValueError("清除手排的范围不认识")
        bucket = payload.get("bucket") if scope == "bucket" else ""
        if scope == "bucket" and not (isinstance(bucket, str) and KEY_RE.fullmatch(bucket)):
            raise ValueError("要清除手排的分组编号不对")
        return Change(op, scope=scope, bucket=bucket)
    keys = payload.get("keys")
    if not isinstance(keys, list) or not keys or len(keys) > KEYS_MAX:
        raise ValueError(f"手排要给 1 到 {KEYS_MAX} 个编号")
    if not all(isinstance(key, str) and KEY_RE.fullmatch(key) for key in keys):
        raise ValueError("手排里有编号格式不对")
    if op != "reorder_bucket":
        return Change(op, keys=tuple(dict.fromkeys(keys)))
    bucket = payload.get("bucket")
    if not (isinstance(bucket, str) and KEY_RE.fullmatch(bucket)):
        raise ValueError("要手排的分组编号不对")
    return Change(op, keys=tuple(dict.fromkeys(keys)), bucket=bucket)


def merge(order, keys) -> list:
    """``order`` with ``keys`` in their new order (a sparse hand order: only the keys the owner arranged). The keys named
    go as one block where the first of them stood (the front when none stood in it); every other key keeps its place, so
    one the page does not show now (a project gone into history) is where it was when it comes back. A drag across several
    keys names the whole span from where it started to where it landed: A of [A, B, C, D, E] dropped after D is
    [B, C, D, A] (giving [D, A] alone puts that block where A stood, [D, A, B, C, E]). At most ORDER_MAX: the keys past
    it, at the end, go (logged)."""
    named = list(dict.fromkeys(keys))
    chosen = set(named)
    rest = [key for key in order if key not in chosen]
    first = next((index for index, key in enumerate(order) if key in chosen), None)
    at = 0 if first is None else sum(1 for key in order[:first] if key not in chosen)
    merged = [*rest[:at], *named, *rest[at:]]
    if len(merged) > ORDER_MAX:
        logger.warning("sidebar order kept %d of %d keys: the last %d dropped", ORDER_MAX, len(merged), len(merged) - ORDER_MAX)
    return merged[:ORDER_MAX]


def changed(data: dict, change: Change) -> dict:
    """``data`` (``normal``) with ``change`` made: a new dict, ``revision`` and ``updated_at`` as they were."""
    out = {**data, "bucket_orders": dict(data["bucket_orders"])}
    if change.op == "set_sort":
        out["topic_sort"] = change.sort
    elif change.op == "reorder_groups":
        out["group_order"] = merge(data["group_order"], change.keys)
    elif change.op == "reorder_pins":
        out["pin_order"] = merge(data["pin_order"], change.keys)
    elif change.op == "reorder_bucket":
        if change.bucket not in out["bucket_orders"] and len(out["bucket_orders"]) >= BUCKETS_MAX:
            raise ValueError(f"手排过话题顺序的分组已有 {BUCKETS_MAX} 个，先清除一些再排")
        out["bucket_orders"][change.bucket] = merge(data["bucket_orders"].get(change.bucket, []), change.keys)
    elif change.scope == "bucket":
        out["bucket_orders"].pop(change.bucket, None)
    else:
        if change.scope == "all":
            out["pin_order"], out["bucket_orders"] = [], {}
        out["group_order"] = []
    return out


def apply(state_dir, change: Change) -> tuple[dict, bool]:
    """``change`` written (under the file's lock, the file read again for the write), ``revision`` on by one; nothing written
    when it changes nothing. (the preferences as they are now, whether this wrote them). ValueError, nothing written, when
    the file is there but cannot be read now or the change is refused (``changed``). The listeners are told of a write once
    the lock is let go."""
    file = path(state_dir)
    with shared_file_lock(file):
        try:
            data = normal(cstate.read_for_write(file))
        except cstate.Unreadable:
            raise ValueError("侧栏偏好暂时读不出来，这次没有改；稍后再试") from None
        after = changed(data, change)
        if after == data:
            return data, False
        after.update(revision=data["revision"] + 1, updated_at=round(time.time(), 3))
        write_json(file, after, ensure_ascii=False, indent=2)
    if not defer_after_shared_lock(lambda: _tell(after)):
        _tell(after)
    return after, True


def add_listener(callback) -> None:
    """``callback(preferences)`` after each write (``apply``), with no lock held."""
    with _listeners_lock:
        if callback not in _listeners:
            _listeners.append(callback)


def remove_listener(callback) -> None:
    """``callback`` (``add_listener``) is told no more."""
    with _listeners_lock:
        if callback in _listeners:
            _listeners.remove(callback)


def _tell(data) -> None:
    """Each listener told of ``data``; one that raises is logged and the others still told."""
    with _listeners_lock:
        listeners = list(_listeners)
    for callback in listeners:
        try:
            callback(data)
        except Exception as exc:  # noqa: BLE001 - the write is done; the page catches up on its next pass
            logger.warning("sidebar listener failed: %s", type(exc).__name__)
