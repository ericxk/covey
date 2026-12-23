"""在手工作集状态、可逆未读标记与双态托管存储（``<state>/desk-state.json``）：单文件集中管理话题的在手态、3 天动态沉降判定、与单调 ``topic-seen.json`` 解耦的手动未读，以及带负责人专项子话题的 ``delegated`` / ``owner_driven`` 托管态。

所有写操作持独立叶级跨进程文件锁（``shared_file_lock``），经 ``core/state.py`` ``read_for_write`` 读改写并在放锁后异步通知监听方（``defer_after_shared_lock``）；不嵌套 ``topic_lock`` / ``LOCK``，纯标准库与 ``covey.core`` 模块。
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from covey.core import bg, butler, collab, file_cache, projects, revisits, state_router, topic_pins, topics
from covey.core import state as cstate
from covey.core.locks import defer_after_shared_lock, shared_file_lock
from covey.core.state import write_json
from covey.core.store import directory_store

FILE = "desk-state.json"
SCHEMA_VERSION = 1
AUTO_SETTLE_SECONDS = 3 * 86400

STATE_OPEN = "open"
STATE_CLOSED = "closed"
STATE_EPHEMERAL = "ephemeral"
DESK_STATES = (STATE_OPEN, STATE_CLOSED, STATE_EPHEMERAL)

CLOSED_BY_OWNER = "owner"
CLOSED_BY_AUTO = "auto"
CLOSED_BYS = (CLOSED_BY_OWNER, CLOSED_BY_AUTO)

CUSTODY_DELEGATED = "delegated"
CUSTODY_OWNER = "owner_driven"
CUSTODIES = (CUSTODY_DELEGATED, CUSTODY_OWNER)
# The owner's 交回负责人托管 (app/project/custody.py handback_to_lead): each one stamps ``custody_at`` anew, the topic already
# its lead's or not, for a lead may hand work to a topic he stopped once he handed it back after (app/project/project_tools.py
# owner_held).
OWNER_HANDOFF = "owner_handoff"
CUSTODY_SOURCES = (
    "lead_open",
    "owner_open",
    "owner_spoke",
    "owner_takeover",
    OWNER_HANDOFF,
    "topic_move",
    "group_upgrade",
    "group_downgrade",
)

PRUNE_THRESHOLD = 5000
PRUNE_AGE_SECONDS = 180 * 86400

logger = logging.getLogger(__name__)
_listeners: list = []
_listeners_lock = threading.Lock()


@dataclass(frozen=True)
class UnseenMark:
    """用户手动标为未读的独立标记；``seen[topic] < at`` 时持续生效，不回退单调 ``topic-seen.json``。"""

    at: float
    job_id: int = 0


@dataclass(frozen=True)
class DeskEntry:
    """``desk-state.json`` 中单个话题的持久化状态。"""

    desk_state: str = STATE_OPEN
    closed_at: float | None = None
    reopened_at: float = 0.0
    unseen_mark: UnseenMark | None = None
    unseen_cleared_at: float = 0.0
    custody: str = ""
    custody_by: str = ""
    custody_at: float = 0.0
    updated_at: float = 0.0


@dataclass(frozen=True)
class DeskView:
    """经过 3 天自动沉降计算后的有效在手视图。"""

    state: str
    closed_at: float | None = None
    closed_by: str = ""


@dataclass(frozen=True)
class DeskSignals:
    """计算有效在手态所需的只读运行信号（零 I/O，由读端预先收集）。"""

    last_ended_at: float = 0.0
    topic_created_at: float = 0.0
    seen_at: float = 0.0
    pinned: bool = False
    unseen: bool = False
    running: bool = False
    waiting_non_idle: bool = False
    stopped_unignored: bool = False
    has_revisit: bool = False
    has_bg: bool = False


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def _float_or(value, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return float(value) if value > 0 else default


def _parse_entry(raw, strict: bool = False, topic_id: str = "") -> DeskEntry | None:
    if not isinstance(raw, Mapping):
        if strict:
            raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} 不是对象")
        return None
    state = raw.get("desk_state")
    if strict and state is not None and state not in DESK_STATES:
        raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} desk_state 非法：{state!r}")
    desk_state = state if state in DESK_STATES else STATE_OPEN
    raw_closed = _float_or(raw.get("closed_at"), 0.0) if desk_state == STATE_CLOSED else 0.0
    closed_at = raw_closed if raw_closed > 0 else None
    mark_raw = raw.get("unseen_mark")
    if strict and mark_raw is not None and not isinstance(mark_raw, Mapping):
        raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} unseen_mark 非法")
    mark = None
    if isinstance(mark_raw, Mapping):
        mark_at = _float_or(mark_raw.get("at"), 0.0)
        raw_job = mark_raw.get("job_id")
        if strict:
            if mark_at <= 0:
                raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} unseen_mark.at 非法")
            if raw_job is not None and (isinstance(raw_job, bool) or not isinstance(raw_job, int) or raw_job < 0):
                raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} unseen_mark.job_id 非法")
        job_id = raw_job if isinstance(raw_job, int) and not isinstance(raw_job, bool) and raw_job > 0 else 0
        if mark_at > 0:
            mark = UnseenMark(at=mark_at, job_id=job_id)
    custody_raw = raw.get("custody")
    if strict and custody_raw not in (None, "") and custody_raw not in CUSTODIES:
        raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} custody 非法：{custody_raw!r}")
    custody = custody_raw if custody_raw in CUSTODIES else ""
    by_raw = raw.get("custody_by")
    custody_by = by_raw if by_raw in CUSTODY_SOURCES else ""
    if strict:
        for ts_field in ("closed_at", "reopened_at", "unseen_cleared_at", "custody_at", "updated_at"):
            ts_val = raw.get(ts_field)
            if ts_val is not None and (
                isinstance(ts_val, bool) or not isinstance(ts_val, (int, float))
                or not math.isfinite(ts_val) or ts_val < 0
            ):
                raise cstate.Unreadable(f"desk-state.json 话题条目 {topic_id!r} {ts_field} 非法：{ts_val!r}")
    return DeskEntry(
        desk_state=desk_state,
        closed_at=closed_at,
        reopened_at=_float_or(raw.get("reopened_at"), 0.0),
        unseen_mark=mark,
        unseen_cleared_at=_float_or(raw.get("unseen_cleared_at"), 0.0),
        custody=custody,
        custody_by=custody_by,
        custody_at=_float_or(raw.get("custody_at"), 0.0),
        updated_at=_float_or(raw.get("updated_at"), 0.0),
    )


def _dump_entry(entry: DeskEntry) -> dict:
    mark = {"at": entry.unseen_mark.at, "job_id": entry.unseen_mark.job_id} if entry.unseen_mark else None
    return {
        "desk_state": entry.desk_state,
        "closed_at": entry.closed_at if entry.desk_state == STATE_CLOSED else None,
        "reopened_at": entry.reopened_at,
        "unseen_mark": mark,
        "unseen_cleared_at": entry.unseen_cleared_at,
        "custody": entry.custody,
        "custody_by": entry.custody_by,
        "custody_at": entry.custody_at,
        "updated_at": entry.updated_at,
    }


def _parse_map(data, strict: bool = False, file_exists: bool = False) -> dict[str, DeskEntry]:
    if strict and file_exists:
        if not isinstance(data, Mapping) or "topics" not in data or not isinstance(data.get("topics"), Mapping):
            raise cstate.Unreadable("desk-state.json 缺少合法 topics 映射，拒绝覆盖写入")
        ver = data.get("schema_version")
        if ver is not None and (isinstance(ver, bool) or not isinstance(ver, int) or ver > SCHEMA_VERSION or ver < 1):
            raise cstate.Unreadable(f"desk-state.json schema_version={ver!r} 超出支持版本 {SCHEMA_VERSION}，拒绝覆盖写入")
    raw_topics = data.get("topics") if isinstance(data, Mapping) else None
    if not isinstance(raw_topics, Mapping):
        return {}
    out: dict[str, DeskEntry] = {}
    for topic_id, raw in raw_topics.items():
        if not isinstance(topic_id, str) or not topic_id:
            if strict:
                raise cstate.Unreadable(f"desk-state.json 含非法话题键：{topic_id!r}")
            continue
        parsed = _parse_entry(raw, strict=strict, topic_id=topic_id)
        if parsed is not None:
            out[topic_id] = parsed
    return out


def read_all(state_dir, strict: bool = False) -> dict[str, DeskEntry]:
    """读取全部话题的 ``DeskEntry``；``strict=True`` 时读错或结构畸形抛 ``Unreadable``，绝不当成空表。"""
    if not state_dir:
        return {}
    file = path(state_dir)
    if strict:
        routed_exists = state_router.routed_path_exists(file)
        exists = file.exists() if routed_exists is None else routed_exists
        raw = cstate.read_for_write(file)
        return _parse_map(raw, strict=True, file_exists=exists)
    return _parse_map(file_cache.read_object_cached(file, copy_result=False))


def read_entry(state_dir, topic_id: str) -> DeskEntry | None:
    """读取单个话题的持久化 ``DeskEntry``，无记录时返回 None。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id:
        return None
    topics_kept = file_cache.read_object_cached(path(state_dir), copy_result=False).get("topics")
    if not isinstance(topics_kept, Mapping) or topic_id not in topics_kept:
        return None
    return _parse_entry(topics_kept[topic_id], topic_id=topic_id)  # This one alone: a page asks of a hundred topics a look.


def is_manual_unseen(topic_id: str, seen_map: Mapping[str, float], entry: DeskEntry | None) -> bool:
    """判断话题当前是否处于有效的手动未读态（单调 ``seen_map`` 推进到 ``mark.at`` 及以后即自动清零）。"""
    mark = entry.unseen_mark if entry is not None else None
    if mark is None or mark.at <= 0:
        return False
    return float(seen_map.get(topic_id, 0.0)) < mark.at


def _topic_data(state_dir, topic_id: str, topic_data: Mapping | None = None) -> Mapping:
    if isinstance(topic_data, Mapping):
        return topic_data
    if not state_dir or not isinstance(topic_id, str) or not topic_id or "/" in topic_id:
        return {}
    return file_cache.read_object_cached(topics.topic_file(Path(state_dir), topic_id), copy_result=False)


def topic_created_at(state_dir, topic_id: str, topic_data: Mapping | None = None) -> float:
    """话题创建时间锚点（秒），供无历史结束轮次的话题作为 3 天自动沉降兜底锚点。"""
    data = _topic_data(state_dir, topic_id, topic_data)
    for key in ("started_at", "created_at", "updated_at"):
        val = cstate.epoch_seconds(data.get(key))
        if val is not None and val > 0:
            return float(val)
    return 0.0


_TURN_CACHE_MAX = 4096
_turn_count_cache: dict[tuple[str, str], tuple[tuple[object, object], int]] = {}
_turn_count_lock = threading.Lock()


def _count_user_turns_at_least_two(state_dir, topic_id: str) -> int:
    """统计 ``answer_only`` 存量话题的真实对话轮数（按文件 stamp 缓存并严格 JSON 解析，避免热路径反复扫盘与正文串误判）。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id or "/" in topic_id:
        return 0
    state_path = Path(state_dir)
    jobs_dir = state_path / "jobs"
    history_path = state_path / "topics" / topic_id / "history.jsonl"
    stamp = (
        file_cache.stamp(jobs_dir / ".journal"),
        file_cache.stamp(jobs_dir),
        file_cache.stamp(history_path),
    )
    cache_key = (str(state_path.absolute()), topic_id)
    with _turn_count_lock:
        cached = _turn_count_cache.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    count = 0
    ran_stages = ("execution_started", "started", "execution_finished", "delivered")
    for _, rec in directory_store(jobs_dir).query(topic_id=topic_id, readonly=True):
        if rec.get("quiet_skip") is True:
            continue
        if rec.get("status") == "cancelled":
            timings = rec.get("timings") if isinstance(rec.get("timings"), Mapping) else {}
            if any(rec.get(k) for k in ("merged_into_job_id", "never_started")) or not any(
                isinstance(timings.get(s), (int, float)) and not isinstance(timings.get(s), bool)
                for s in ran_stages
            ):
                continue
        count += 1
        if count >= 2:
            break
    hist_ok = True
    if count < 2 and history_path.is_file():
        hist_turns = 0
        try:
            with history_path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if '"role"' not in line:
                        continue
                    try:
                        parsed = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(parsed, Mapping) and parsed.get("role") == "user":
                        hist_turns += 1
                        if hist_turns >= 2:
                            break
        except OSError:
            hist_ok = False
        count = max(count, hist_turns)
    if hist_ok:
        with _turn_count_lock:
            if len(_turn_count_cache) >= _TURN_CACHE_MAX:
                _turn_count_cache.clear()
            _turn_count_cache[cache_key] = (stamp, count)
    return count


def default_desk_state(
    state_dir,
    topic_id: str,
    topic_data: Mapping | None = None,
    user_turns: int | None = None,
) -> str:
    """历史存量或尚未写入 ``desk-state.json`` 的话题默认在手态（零迁移兼容规则）。"""
    data = _topic_data(state_dir, topic_id, topic_data)
    origin = data.get("origin") if isinstance(data.get("origin"), Mapping) else {}
    if origin.get("requested_light") is True:
        return STATE_EPHEMERAL
    if data.get("answer_only") is True:
        turns = _count_user_turns_at_least_two(state_dir, topic_id) if user_turns is None else user_turns
        if turns <= 1:
            return STATE_EPHEMERAL
    return STATE_OPEN


def effective_custody(
    state_dir,
    topic_id: str,
    entries: Mapping[str, DeskEntry] | None = None,
    topic_data: Mapping | None = None,
    member_of: str = "",
) -> str:
    """计算话题的有效托管态：独立话题与普通分组（``mode='group'``）恒返 ``owner_driven``。

    ``member_of``：调用方手里的专项记录（带负责人）已把它列为成员时传专项 id，不用再读 ``topic.json`` 查归属：桌面状态里有
    托管记录的不碰盘，没有的只在第一次读一次（``projects.member_custody``）；文件里还没写归属的照旧逐项查。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id:
        return CUSTODY_OWNER
    if member_of and projects.enabled():
        entry = entries.get(topic_id) if entries is not None else read_entry(state_dir, topic_id)
        if entry is not None and entry.custody in CUSTODIES:
            return entry.custody
        custody, placed = projects.member_custody(state_dir, member_of, topic_id)
        if placed:
            return custody
    place = projects.managed_place(state_dir, topic_id)
    if place is None or place.role != projects.MEMBER:
        return CUSTODY_OWNER
    entry = entries.get(topic_id) if entries is not None else read_entry(state_dir, topic_id)
    if entry is not None and entry.custody in CUSTODIES:
        return entry.custody
    return projects.infer_custody(None, _topic_data(state_dir, topic_id, topic_data))


def effective_desk(
    entry: DeskEntry | None,
    signals: DeskSignals,
    now: float,
    default_state: str = STATE_OPEN,
) -> DeskView:
    """按严格顺序求值有效在手态，包含 5 条自动沉降豁免红线与确定性静默锚点。"""
    stored = entry.desk_state if entry is not None else default_state
    if stored == STATE_EPHEMERAL:
        return DeskView(state=STATE_EPHEMERAL)
    if stored == STATE_CLOSED:
        return DeskView(state=STATE_CLOSED, closed_at=entry.closed_at if entry is not None else None, closed_by=CLOSED_BY_OWNER)
    if (
        signals.pinned
        or signals.unseen
        or signals.running
        or signals.waiting_non_idle
        or signals.stopped_unignored
        or signals.has_revisit
        or signals.has_bg
    ):
        return DeskView(state=STATE_OPEN)
    activity_anchor = signals.last_ended_at if signals.last_ended_at > 0 else signals.topic_created_at
    seen_anchor = signals.seen_at if signals.seen_at >= activity_anchor else 0.0
    reopened_at = entry.reopened_at if entry is not None else 0.0
    unseen_cleared_at = entry.unseen_cleared_at if entry is not None else 0.0
    custody_anchor = entry.custody_at if entry is not None and entry.custody == CUSTODY_OWNER else 0.0
    idle_since = max(activity_anchor, seen_anchor, reopened_at, unseen_cleared_at, custody_anchor)
    if idle_since > 0 and now - idle_since >= AUTO_SETTLE_SECONDS:
        return DeskView(state=STATE_CLOSED, closed_at=idle_since + AUTO_SETTLE_SECONDS, closed_by=CLOSED_BY_AUTO)
    return DeskView(state=STATE_OPEN)


def has_active_revisit(state_dir, topic_id: str) -> bool:
    """话题是否存在未完结的定时或条件回看（``pending`` / ``fired``）。"""
    if not state_dir or not topic_id:
        return False
    rec = revisits.read(state_dir, topic_id)
    return bool(rec) and rec.get("state") in (revisits.PENDING, revisits.FIRED)


def active_revisit_topics(state_dir) -> frozenset[str]:
    """状态目录下全部存在活跃回看的话题 ID 集合。"""
    if not state_dir:
        return frozenset()
    return frozenset(
        str(rec["topic_id"])
        for rec in revisits.records(state_dir)
        if isinstance(rec.get("topic_id"), str)
        and rec["topic_id"]
        and rec.get("state") in (revisits.PENDING, revisits.FIRED)
    )


def has_active_bg(state_dir, topic_id: str) -> bool:
    """话题是否存在在跑或等待消费退出唤醒的本机长命令。"""
    if not state_dir or not topic_id:
        return False
    rec = bg.read_topic_record(state_dir, topic_id)
    return any(not item.seen and not item.stopped and item.state != bg.STATE_STOPPED for item in rec.items)


def active_bg_topics(state_dir) -> frozenset[str]:
    """状态目录下全部存在活跃长命令的话题 ID 集合。"""
    if not state_dir:
        return frozenset()
    return frozenset(
        rec.topic_id
        for rec in bg.all_topic_records(state_dir)
        if any(not item.seen and not item.stopped and item.state != bg.STATE_STOPPED for item in rec.items)
    )


def _prune(state_dir, entries: dict[str, DeskEntry], now: float) -> dict[str, DeskEntry]:
    if len(entries) <= PRUNE_THRESHOLD:
        return entries
    try:
        protected: set[str] = set(topic_pins.all_pinned(state_dir, strict=True))
    except cstate.Unreadable:
        logger.warning("desk-state prune skipped: topic-pins.json transiently unreadable")
        return entries
    for record in projects.records(state_dir, states=(projects.ACTIVE, projects.PAUSED), readonly=True):
        lead = record.get("lead_topic_id")
        if isinstance(lead, str) and lead:
            protected.add(lead)
        for tid in record.get("threads") or ():
            if isinstance(tid, str) and tid:
                protected.add(tid)
    cutoff = now - PRUNE_AGE_SECONDS
    candidates = sorted(
        (
            (entry.updated_at, tid)
            for tid, entry in entries.items()
            if tid not in protected
            and entry.desk_state in (STATE_CLOSED, STATE_EPHEMERAL)
            and entry.updated_at < cutoff
        ),
        key=lambda item: (item[0], item[1]),
    )
    need_drop = len(entries) - PRUNE_THRESHOLD
    dropped = {tid for _, tid in candidates[:need_drop]}
    if dropped:
        logger.warning("desk-state pruned %d stale entries (kept %d)", len(dropped), len(entries) - len(dropped))
        return {tid: entry for tid, entry in entries.items() if tid not in dropped}
    return entries


def _mutate(state_dir, edit, now: float | None = None):
    stamp = round(time.time() if now is None else float(now), 3)
    file = path(state_dir)
    changed_topics: tuple[str, ...] = ()
    with shared_file_lock(file):
        # A write's existence check must use the current storage mode, not a read-scoped cached mode.
        exists = state_router.exists(file, read=False)
        raw = cstate.read_for_write(file)
        entries = _parse_map(raw, strict=True, file_exists=exists)
        result, touched = edit(entries, stamp)
        if touched:
            entries = _prune(state_dir, entries, stamp)
            payload = {
                "schema_version": SCHEMA_VERSION,
                "topics": {tid: _dump_entry(entry) for tid, entry in entries.items()},
            }
            write_json(file, payload, ensure_ascii=False, indent=2)
            changed_topics = tuple(dict.fromkeys(touched))
    if changed_topics:
        if not defer_after_shared_lock(lambda: _tell(changed_topics)):
            _tell(changed_topics)
    return result


def set_initial(
    state_dir,
    topic_id: str,
    desk_state: str = STATE_OPEN,
    custody: str = "",
    custody_by: str = "",
    now: float | None = None,
) -> DeskEntry:
    """新建话题时写入初始在手态与托管态。"""
    if desk_state not in DESK_STATES:
        raise ValueError(f"不支持的在手状态：{desk_state!r}")
    if custody and custody not in CUSTODIES:
        raise ValueError(f"不支持的托管状态：{custody!r}")
    if custody_by and custody_by not in CUSTODY_SOURCES:
        raise ValueError(f"不支持的托管变更来源：{custody_by!r}")

    def edit(entries: dict[str, DeskEntry], stamp: float):
        prev = entries.get(topic_id)
        entry = DeskEntry(
            desk_state=desk_state,
            closed_at=stamp if desk_state == STATE_CLOSED else None,
            reopened_at=stamp if desk_state == STATE_OPEN else (prev.reopened_at if prev else 0.0),
            unseen_mark=prev.unseen_mark if prev else None,
            unseen_cleared_at=prev.unseen_cleared_at if prev else 0.0,
            custody=custody if custody else (prev.custody if prev else ""),
            custody_by=custody_by if custody_by else (prev.custody_by if prev else ""),
            custody_at=stamp if custody else (prev.custody_at if prev else 0.0),
            updated_at=stamp,
        )
        entries[topic_id] = entry
        return entry, [topic_id]

    return _mutate(state_dir, edit, now=now)


def set_desk(
    state_dir,
    topic_id: str,
    state: str,
    now: float | None = None,
    force_reopen: bool = False,
) -> tuple[DeskEntry, bool]:
    """显式设置话题的在手态（``open`` / ``closed`` / ``ephemeral``），返回 ``(新记录, 是否发生变化)``。"""
    if state not in DESK_STATES:
        raise ValueError(f"不支持的在手状态：{state!r}")

    def edit(entries: dict[str, DeskEntry], stamp: float):
        prev = entries.get(topic_id)
        base = prev if prev is not None else DeskEntry()
        if state == STATE_CLOSED:
            if prev is not None and prev.desk_state == STATE_CLOSED:
                return (prev, False), []
            updated = replace(base, desk_state=STATE_CLOSED, closed_at=stamp, updated_at=stamp)
        elif state == STATE_OPEN:
            if prev is not None and prev.desk_state == STATE_OPEN and not force_reopen:
                return (prev, False), []
            updated = replace(base, desk_state=STATE_OPEN, closed_at=None, reopened_at=stamp, updated_at=stamp)
        else:
            if prev is not None and prev.desk_state == STATE_EPHEMERAL:
                return (prev, False), []
            updated = replace(base, desk_state=STATE_EPHEMERAL, closed_at=None, updated_at=stamp)
        entries[topic_id] = updated
        return (updated, True), [topic_id]

    return _mutate(state_dir, edit, now=now)


def reopen(
    state_dir,
    topic_id: str,
    promote_ephemeral: bool = False,
    now: float | None = None,
) -> bool:
    """收到新消息、非静默新结果或交互动作时自动重开已结案话题；``promote_ephemeral=True`` 时同步晋升轻快问。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id:
        return False

    def edit(entries: dict[str, DeskEntry], stamp: float):
        prev = entries.get(topic_id)
        if prev is None:
            inferred = default_desk_state(state_dir, topic_id)
            if inferred == STATE_EPHEMERAL and not promote_ephemeral:
                return False, []
            entries[topic_id] = DeskEntry(desk_state=STATE_OPEN, reopened_at=stamp, updated_at=stamp)
            return True, [topic_id]
        if prev.desk_state == STATE_EPHEMERAL and not promote_ephemeral:
            return False, []
        if prev.desk_state == STATE_OPEN and stamp - prev.reopened_at < 60.0:
            return False, []
        entries[topic_id] = replace(prev, desk_state=STATE_OPEN, closed_at=None, reopened_at=stamp, updated_at=stamp)
        return True, [topic_id]

    return _mutate(state_dir, edit, now=now)


def reopen_topic(
    state_dir,
    topic_id: str,
    chat_id: str = "",
    promote_ephemeral: bool = False,
    now: float | None = None,
) -> bool:
    """对普通话题执行最佳努力重开/晋升：自动跳过管家、负责人、协作通道、代答与托管子话题，遇磁盘异常记日志不阻断主链路。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id:
        return False
    if collab.is_channel(topic_id) or butler.traits_at(state_dir, topic_id, chat_id).coordinator:
        return False
    data = _topic_data(state_dir, topic_id)
    if data.get("proxy"):
        return False
    if effective_custody(state_dir, topic_id, topic_data=data) == CUSTODY_DELEGATED:
        return False
    try:
        return reopen(state_dir, topic_id, promote_ephemeral=promote_ephemeral, now=now)
    except OSError as exc:
        logger.warning("desk-state reopen failed topic=%s: %s", topic_id[-8:], type(exc).__name__)
        return False


def mark_unseen(
    state_dir,
    topic_id: str,
    seen_now: float,
    job_id: int = 0,
    reopen_if_needed: bool = True,
    now: float | None = None,
) -> DeskEntry:
    """写入严格大于当前已读时间的手动未读标记；普通话题若在结案或轻快问态则同步重开为 ``open``。"""
    def edit(entries: dict[str, DeskEntry], stamp: float):
        prev = entries.get(topic_id)
        base = prev if prev is not None else DeskEntry()
        mark_at = round(max(stamp, float(seen_now or 0.0) + 0.001), 3)
        mark = UnseenMark(at=mark_at, job_id=int(job_id or 0))
        if reopen_if_needed:
            updated = replace(
                base,
                desk_state=STATE_OPEN,
                closed_at=None,
                reopened_at=stamp,
                unseen_mark=mark,
                updated_at=stamp,
            )
        else:
            updated = replace(base, unseen_mark=mark, updated_at=stamp)
        entries[topic_id] = updated
        return updated, [topic_id]

    return _mutate(state_dir, edit, now=now)


def clear_unseen_mark(state_dir, topic_id: str, now: float | None = None) -> bool:
    """用户再次读过该话题时清掉手动未读标记并记下 ``unseen_cleared_at``。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id:
        return False

    def edit(entries: dict[str, DeskEntry], stamp: float):
        prev = entries.get(topic_id)
        if prev is None or prev.unseen_mark is None:
            return False, []
        entries[topic_id] = replace(prev, unseen_mark=None, unseen_cleared_at=stamp, updated_at=stamp)
        return True, [topic_id]

    return _mutate(state_dir, edit, now=now)


def set_custody(
    state_dir,
    topic_id: str,
    custody: str,
    by: str,
    open_desk: bool = False,
    clear_unseen: bool = False,
    now: float | None = None,
) -> tuple[DeskEntry, bool]:
    """在一把叶级锁内原子切换话题托管态，并按需同步重开在手态或清除手动未读。"""
    if custody not in CUSTODIES:
        raise ValueError(f"不支持的托管状态：{custody!r}")
    if by not in CUSTODY_SOURCES:
        raise ValueError(f"不支持的托管变更来源：{by!r}")

    def edit(entries: dict[str, DeskEntry], stamp: float):
        prev = entries.get(topic_id)
        base = prev if prev is not None else DeskEntry()
        custody_changed = base.custody != custody
        updated = replace(
            base,
            custody=custody,
            custody_by=by,
            custody_at=stamp if custody_changed or base.custody_at <= 0 or by == OWNER_HANDOFF else base.custody_at,
            desk_state=STATE_OPEN if open_desk else base.desk_state,
            closed_at=None if open_desk else base.closed_at,
            reopened_at=stamp if open_desk else base.reopened_at,
            unseen_mark=None if clear_unseen else base.unseen_mark,
            updated_at=stamp,
        )
        if prev is not None and updated == prev:
            return (prev, False), []
        entries[topic_id] = updated
        return (updated, custody_changed), [topic_id]

    return _mutate(state_dir, edit, now=now)


def set_custody_batch(
    state_dir,
    topic_ids: Iterable[str],
    custody: str,
    by: str,
    open_desk: bool = False,
    clear_unseen: bool = False,
    only_if_currently: str = "",
    clear_lead_unseen: str = "",
    now: float | None = None,
) -> list[str]:
    """批量原子切换一组话题的托管态（供分组升级与专项降级使用），可选同步清理负责人残留手动未读。"""
    if custody not in CUSTODIES:
        raise ValueError(f"不支持的托管状态：{custody!r}")
    if by not in CUSTODY_SOURCES:
        raise ValueError(f"不支持的托管变更来源：{by!r}")
    targets = [tid for tid in dict.fromkeys(topic_ids) if isinstance(tid, str) and tid]

    def edit(entries: dict[str, DeskEntry], stamp: float):
        changed: list[str] = []
        touched: list[str] = []
        for tid in targets:
            prev = entries.get(tid)
            current = prev.custody if prev is not None and prev.custody in CUSTODIES else ""
            if only_if_currently:
                actual = current or projects.infer_custody(None, _topic_data(state_dir, tid))
                if actual != only_if_currently:
                    continue
            base = prev if prev is not None else DeskEntry()
            custody_changed = base.custody != custody
            updated = replace(
                base,
                custody=custody,
                custody_by=by,
                custody_at=stamp if custody_changed or base.custody_at <= 0 else base.custody_at,
                desk_state=STATE_OPEN if open_desk else base.desk_state,
                closed_at=None if open_desk else base.closed_at,
                reopened_at=stamp if open_desk else base.reopened_at,
                unseen_mark=None if clear_unseen else base.unseen_mark,
                updated_at=stamp,
            )
            entries[tid] = updated
            changed.append(tid)
            touched.append(tid)
        if clear_lead_unseen:
            lead_prev = entries.get(clear_lead_unseen)
            if lead_prev is not None and lead_prev.unseen_mark is not None:
                entries[clear_lead_unseen] = replace(
                    lead_prev, unseen_mark=None, unseen_cleared_at=stamp, updated_at=stamp
                )
                touched.append(clear_lead_unseen)
        return changed, touched

    return _mutate(state_dir, edit, now=now)


def add_listener(callback) -> None:
    """注册写后回调 ``callback(topic_ids)``，在释放文件锁后触发。"""
    with _listeners_lock:
        if callback not in _listeners:
            _listeners.append(callback)


def remove_listener(callback) -> None:
    """反注册已添加的写后回调，供进程重建或测试清理使用。"""
    with _listeners_lock:
        if callback in _listeners:
            _listeners.remove(callback)


def _tell(topic_ids: tuple[str, ...]) -> None:
    with _listeners_lock:
        listeners = list(_listeners)
    for callback in listeners:
        try:
            callback(topic_ids)
        except Exception as exc:  # noqa: BLE001 - write already persisted; callers catch up on next pass
            logger.warning("desk-state listener failed: %s", type(exc).__name__)


def clear_unseen_marks_on_read(state_dir, moved: Mapping[str, float]) -> None:
    """飞书或网页推进 ``topic-seen.json`` 时同步清理已被读过的 ``unseen_mark``，防止 90 天裁剪后幽灵未读复活。"""
    if not state_dir or not moved:
        return
    entries = read_all(state_dir)
    stale = {
        tid: float(seen_at)
        for tid, seen_at in moved.items()
        if (entry := entries.get(tid)) is not None
        and entry.unseen_mark is not None
        and float(seen_at) >= entry.unseen_mark.at
    }
    if not stale:
        return

    def edit(cur: dict[str, DeskEntry], stamp: float):
        touched: list[str] = []
        for tid, seen_at in stale.items():
            prev = cur.get(tid)
            if prev is None or prev.unseen_mark is None or seen_at < prev.unseen_mark.at:
                continue
            cleared_at = max(prev.unseen_cleared_at, seen_at, stamp)
            cur[tid] = replace(prev, unseen_mark=None, unseen_cleared_at=cleared_at, updated_at=stamp)
            touched.append(tid)
        return len(touched), touched

    try:
        _mutate(state_dir, edit)
    except (cstate.Unreadable, OSError) as exc:
        logger.warning("desk-state clear unseen_mark on read failed: %s", type(exc).__name__)
