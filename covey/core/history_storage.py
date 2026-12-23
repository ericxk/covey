"""A topic's history: appending a turn's rows (append_history), reading the latest ones and rounds
(recent_history, recent_rounds), dropping and restoring the last round for a rewind, with per-history
isolation, newest-first reads and an exclusive maintenance gate."""
from __future__ import annotations

import datetime as _dt
import functools
import gzip
import hashlib
import itertools
import json
import logging
import re
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from covey.core import file_cache
from covey.core.attachments import reword
from covey.core.locks import resource_lock
from covey.core.logs import append_private_text
from covey.core.state import write_private_text

_log = logging.getLogger(__name__)
_SAFE_MESSAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
FULL_TEXT_DIR = "messages"


def full_text_file(history_path: Path, key: str, full_text: str) -> Path:
    """Where ``save_full_text`` keeps the full text of the message ``key``, there or not."""
    raw_key = str(key or "").strip()
    if raw_key and _SAFE_MESSAGE_ID.fullmatch(raw_key) and raw_key not in (".", ".."):
        stem = raw_key
    else:
        stem = "msg-" + hashlib.sha256((raw_key or str(full_text or "").strip()).encode("utf-8")).hexdigest()[:16]
    return Path(history_path).parent / FULL_TEXT_DIR / f"{stem}.md"


def save_full_text(history_path: Path, key: str, full_text: str) -> str:
    """Persist lossless full text beside ``history_path`` under ``messages/<key>.md``; '' on empty text or write error."""
    cleaned = str(full_text or "").strip()
    if not cleaned:
        return ""
    target = full_text_file(history_path, key, cleaned)
    try:
        if not target.exists():
            write_private_text(target, cleaned + "\n")
        return str(target)
    except OSError as exc:
        _log.warning("full message text not saved path=%s: %s", target, type(exc).__name__)
        return ""


def maybe_save_full_text(history_path: Path, key: str, shown: str, full_text: str) -> str:
    """Save ``full_text`` beside ``history_path`` only when it carries meaningful content omitted from ``shown``."""
    shown_norm = " ".join(str(shown or "").split())
    full_norm = " ".join(str(full_text or "").split())
    if not full_norm or full_norm == shown_norm:
        return ""
    if not (len(full_norm) > len(shown_norm) + 40 or shown_norm.endswith("…")):
        return ""
    return save_full_text(history_path, key, full_text)


class MaintenanceGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.readers = 0
        self.writer = False
        self.waiting_writers = 0

    @contextmanager
    def shared(self):
        with self.condition:
            self.condition.wait_for(lambda: not self.writer and not self.waiting_writers)
            self.readers += 1
        try:
            yield
        finally:
            with self.condition:
                self.readers -= 1
                self.condition.notify_all()

    def __enter__(self):
        with self.condition:
            self.waiting_writers += 1
            self.condition.wait_for(lambda: not self.writer and not self.readers)
            self.waiting_writers -= 1
            self.writer = True
        return self

    def __exit__(self, *args):
        with self.condition:
            self.writer = False
            self.condition.notify_all()


HISTORY_LOCK = MaintenanceGate()


def history_locked(fn):
    @functools.wraps(fn)
    def wrapped(path, *args, **kwargs):
        with HISTORY_LOCK.shared(), resource_lock('history', Path(path).absolute()):
            return fn(path, *args, **kwargs)
    return wrapped


def history_files(path):
    archive = path.parent / (path.name + '.archive')
    files = {}
    if archive.exists():
        for p in archive.iterdir():
            if p.is_file() and not p.is_symlink() and (p.name.endswith('.jsonl') or p.name.endswith('.jsonl.gz')):
                key = p.name.removesuffix('.gz')
                if key not in files or p.suffix == '.gz':
                    files[key] = p
    return [*(files[k] for k in sorted(files)), path]


def reverse_lines(path):
    if path.suffix == '.gz':
        # Only reached when more rows are needed than newer segments contain.
        with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as f:
            yield from reversed(f.readlines())
        return
    with path.open('rb') as f:
        offset = f.seek(0, 2)
        tail = b''
        while offset:
            length = min(offset, 8192)
            offset -= length
            f.seek(offset)
            chunks = (f.read(length) + tail).split(b'\n')
            tail = chunks[0]
            for chunk in reversed(chunks[1:]):
                if chunk:
                    yield chunk.decode('utf-8', errors='replace')
        if tail:
            yield tail.decode('utf-8', errors='replace')


def history_lines(path: Path, newest_first=False):
    with HISTORY_LOCK.shared(), resource_lock('history', path.absolute()):
        files = history_files(path)
        for p in reversed(files) if newest_first else files:
            if not p.exists():
                continue
            if newest_first:
                yield from reverse_lines(p)
            else:
                opener = gzip.open if p.suffix == '.gz' else open
                with opener(p, 'rt', encoding='utf-8', errors='replace') as handle:
                    yield from handle


def user_line_known(path: Path, message_ids, rows: int = 50) -> bool:
    """Whether one of the newest ``rows`` lines of the history is a user's of one of ``message_ids``. Read from the end: the
    archived segments (.jsonl.gz) are not unpacked while the newer lines are enough."""
    with closing(history_lines(path, newest_first=True)) as lines:  # Closed early, it lets go of the history's lock.
        for line in itertools.islice(lines, rows):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") == "user" and str(row.get("message_id") or "") in message_ids:
                return True
    return False


@history_locked
def append_history(path: Path, role: str, content: str, event: dict[str, Any] | None = None) -> None:
    record: dict[str, Any] = {
        "time": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "role": role,
        "content": content,
    }
    if event:
        for key in (
            "display_content",
            "chat_id",
            "chat_type",
            "message_id",
            "event_id",
            "sender_id",
            "sender_type",
            "message_type",
            "root_id",
            "parent_id",
            "thread_id",
            "create_time",
            "update_time",
            "timestamp",
            "type",
            "mentions",
            "sender",
            "user_agent",
            "job_id",
            "job_key",
            "answer_message_ids",
            "source_op",
            "panel_origin",
            "handoff_ref",
            "full_text_path",
            "plain_body",
            "quiet_skip",
            "quiet_skip_reason",
        ):
            value = event.get(key)
            if value not in (None, "", [], {}):
                record[key] = value
    if role == "user" and not record.get("source_op"):
        mid = str(record.get("message_id") or "")
        if mid.startswith("web-") and len(mid) > 4:
            record["source_op"] = mid[4:]
    append_private_text(path, json.dumps(record, ensure_ascii=False) + "\n")
    file_cache.drop(path)


def append_user_once(path: Path, message_ids, content: str, event: dict[str, Any]) -> bool:
    """``append_history`` of the user's line ``content``, unless one of the newest lines is already of one of ``message_ids``
    (``user_line_known``); whether it was written. Of two threads that come with the same words one writes: the look and the
    write are under a lock of their own, not the history's (a thread inside HISTORY_LOCK's ``shared`` must not enter it again:
    a compression waiting for it would hold both for ever)."""
    with resource_lock("user-line", Path(path).absolute()):
        if user_line_known(path, message_ids):
            return False
        append_history(path, "user", content, event)
        return True


def recent_history(path: Path, limit: int = 12) -> list[dict[str, Any]]:
    rows = []
    try:
        # Explicit close releases the per-history lock even on an early break.
        with closing(history_lines(path, newest_first=True)) as lines:
            for line in lines:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("type") in {"session_reset", "session_resume"}:
                    break
                rows.append(item)
                if limit > 0 and len(rows) >= limit:
                    break
    except OSError:
        return []
    return list(reversed(rows))


def recent_rounds(path: Path, rounds: int) -> list[dict[str, Any]]:
    """The last `rounds` rounds (each ends with an assistant reply), plus any newer user rows."""
    rows, replies = [], 0
    try:
        with closing(history_lines(path, newest_first=True)) as lines:
            for line in lines:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("role") == "assistant":
                    if replies == rounds:
                        break
                    replies += 1
                rows.append(item)
    except OSError:
        return []
    return list(reversed(rows))


@history_locked
def drop_last_round(path: Path) -> list[str]:
    """Take the last round (its user rows and the replies after them) out of the topic history, for ↩️ 回退;
    the lines taken, to put back with restore_rounds. Only the current file: a round is never split by a rotation
    that happened while it ran, and the older rounds stay where they are."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return []

    def role(line):
        try:
            item = json.loads(line)
        except ValueError:
            return None
        if not isinstance(item, dict) or item.get("type") in {"session_reset", "session_resume"}:
            return None
        return item.get("role")
    cut = len(lines)
    while cut and role(lines[cut - 1]) == "assistant":
        cut -= 1
    while cut and role(lines[cut - 1]) == "user":
        cut -= 1
    dropped = lines[cut:]
    if dropped:
        write_private_text(path, "".join(lines[:cut]))
    return dropped


@history_locked
def restore_rounds(path: Path, lines: list[str]) -> None:
    """Put back what drop_last_round took (撤销回退)."""
    if lines:
        append_private_text(path, "".join(lines))
        file_cache.drop(path)


@history_locked
def update_history_message(path: Path, message_id: str, words: str, display_content: str | None = None) -> bool:
    """Put what the user wrote of the newest user row matching ``message_id`` as ``words``, in place, for editing an unstarted
    queued message: its content keeps the blocks the Bridge added after it (core/attachments.py reword). When the row carries
    ``display_content`` (Feishu messages whose ``content`` holds mentions, reply context, document-link hints or merged-forward
    bodies), update ``display_content`` in place to ``display_content`` (or ``words``) instead of dropping it, so internal blocks
    never leak into displayed bubbles and quote extraction stays intact."""
    if not message_id:
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return False
    for index in range(len(lines) - 1, -1, -1):
        try:
            item = json.loads(lines[index])
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("role") != "user" or item.get("message_id") != message_id:
            continue
        item["content"] = reword(str(item.get("content") or ""), words)
        if item.get("display_content"):
            if display_content:
                item["display_content"] = display_content
            elif words:
                item["display_content"] = words
            else:
                item.pop("display_content", None)
        lines[index] = json.dumps(item, ensure_ascii=False) + "\n"
        write_private_text(path, "".join(lines))
        file_cache.drop(path)
        return True
    return False
