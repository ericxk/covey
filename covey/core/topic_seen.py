"""When the owner last saw each topic: <state>/topic-seen.json, a JSON object of topic_id -> the epoch seconds
(float) of the latest read receipt (im.message.message_read_v1) for a message the bot sent in that topic.
app/panels/topic_seen.py writes it from the read events; the pinned topics board reads it to tell a result the owner has
not looked at from one they have. Both are always on, the same for every deployment (their switch COVEY_PINNED_TOPICS
is retired, core/switches.py RETIRED_MANIFEST_ENV).

A topic keeps its latest time only: a receipt older than the one saved changes nothing. A topic last seen more than
KEEP seconds ago is dropped, and of the rest at most LIMIT, the most recent, so the file stays small. One process
writes it (the Bridge's read event consumer), under one lock; a reader sees the whole file before or after a write.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from pathlib import Path

from covey.core import desk_state, state_adapter
from covey.core.locks import defer_after_shared_lock, resource_lock
from covey.core.state import read_for_write, read_object, write_json

SEEN_FILE = "topic-seen.json"
KEEP = 90 * 86400
LIMIT = 2000

logger = logging.getLogger(__name__)
_listeners: list = []
_listeners_lock = threading.Lock()


def add_listener(callback) -> None:
    """Register a callback ``callback(state_dir, moved_dict)`` fired outside the topic-seen lock when read times advance."""
    with _listeners_lock:
        if callback not in _listeners:
            _listeners.append(callback)


def remove_listener(callback) -> None:
    with _listeners_lock:
        if callback in _listeners:
            _listeners.remove(callback)


def _tell(state_dir: Path, moved: dict[str, float]) -> None:
    if not moved:
        return
    try:
        desk_state.clear_unseen_marks_on_read(state_dir, moved)
    except Exception as exc:  # noqa: BLE001 - listener failure must not break read-receipt persistence
        logger.warning("topic-seen desk-state sync failed: %s", type(exc).__name__)
    with _listeners_lock:
        callbacks = list(_listeners)
    for cb in callbacks:
        try:
            cb(state_dir, moved)
        except Exception as exc:  # noqa: BLE001 - listener failure must not break read-receipt persistence
            logger.warning("topic-seen listener failed: %s", type(exc).__name__)


def seen_path(state_dir: Path) -> Path:
    return Path(state_dir) / SEEN_FILE


def _seconds(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def read_seen(state_dir: Path) -> dict[str, float]:
    """topic_id -> when the owner last read a bot message there; {} when the file is missing or unreadable.
    An entry that is not a topic and a positive time is left out."""
    return {topic: seconds for topic, value in read_object(seen_path(state_dir)).items()
            if isinstance(topic, str) and topic and (seconds := _seconds(value)) is not None}


def record_reads(state_dir: Path, reads: dict[str, float], *, now: float | None = None) -> dict[str, float]:
    """Merge ``reads`` (topic_id -> read time, epoch seconds), keeping each topic's latest, then drop what KEEP
    and LIMIT leave out. Written only when something changed. The topics whose time moved on, with their time."""
    now = time.time() if now is None else now
    root = Path(state_dir)
    if state_adapter.is_db_mode(root):
        moved_db: dict[str, float] = {}
        existing = {str(r["topic_id"]): float(r.get("seen_at") or 0.0) for r in state_adapter.read_desk_all(root)}
        ops = []
        for topic, value in reads.items():
            seconds = _seconds(value)
            if isinstance(topic, str) and topic and seconds is not None and seconds >= now - KEEP and seconds > existing.get(topic, 0.0):
                moved_db[topic] = seconds
                ops.append({"op": "topic_mark_seen", "args": {"topic_id": topic, "seen_at": seconds, "now": now}})
        for start in range(0, len(ops), 200):
            state_adapter.tx_batch(root, ops[start : start + 200])
        if moved_db:
            with _listeners_lock:
                callbacks = list(_listeners)
            for cb in callbacks:
                try:
                    cb(root, moved_db)
                except Exception as exc:  # noqa: BLE001 - listener failure must not break read-receipt persistence
                    logger.warning("topic-seen listener failed: %s", type(exc).__name__)
        return moved_db
    path = seen_path(state_dir)
    with resource_lock("topic-seen", path):
        raw = read_for_write(path)
        saved = {topic: seconds for topic, value in raw.items()
                 if isinstance(topic, str) and topic and (seconds := _seconds(value)) is not None}
        seen = dict(saved)
        moved = {}
        for topic, value in reads.items():
            seconds = _seconds(value)
            if isinstance(topic, str) and topic and seconds is not None and seconds > seen.get(topic, 0):
                seen[topic] = moved[topic] = seconds
        kept = sorted(((t, s) for t, s in seen.items() if s >= now - KEEP), key=lambda item: item[1],
                      reverse=True)[:LIMIT]
        seen = dict(kept)
        if seen != saved:
            write_json(path, seen)
        moved_kept = {topic: seconds for topic, seconds in moved.items() if topic in seen}
    if moved_kept:
        if not defer_after_shared_lock(lambda: _tell(Path(state_dir), moved_kept)):
            _tell(Path(state_dir), moved_kept)
    return moved_kept
