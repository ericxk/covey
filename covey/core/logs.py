"""Logs of a state directory: appending private lines, rotating a live log by size (rotate_live, keep_log) and
a bounded line log (line_log)."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from pathlib import Path

from covey.core import storage_watch
from covey.core.file_lock import file_lock
from covey.core.state import PRIVATE_DIR_MODE, PRIVATE_FILE_MODE, ensure_private_dir


# bridge.log and the Manager's logs go by size alone, never at a start (repo review E3: rotated at each of
# about 14 starts a day, 4 copies held 10 hours). bridge.log grew about 2 MB a day in 2026-10: 10 files of
# 10 MiB hold weeks of it, and still 3 days at 30 MB a day.
LOG_BYTES = 10 * 1024 * 1024


LOG_KEEP = 9


def rotate_stream_log(path: Path, max_bytes=LOG_BYTES, keep=LOG_KEEP) -> bool:
    """Rotate a single-process log by renaming it aside, opening a fresh inode (0600) and rebinding
    any stdout/stderr descriptor that currently points to the rotated inode. Avoids copytruncate so a
    network-filesystem inode with stale writeback errors is replaced cleanly on rotation."""
    target = Path(path)
    where = f"rotate {target.name}"
    fd = -1
    try:
        try:
            current = os.stat(target)
        except FileNotFoundError:
            return False
        if current.st_size < max_bytes:
            return False
        bound: list[tuple[object, int]] = []
        for stream, number in ((sys.stdout, 1), (sys.stderr, 2)):
            with contextlib.suppress(OSError):
                if os.path.samestat(os.fstat(number), current):
                    bound.append((stream, number))
        for number in range(keep, 1, -1):
            previous = Path(f"{target}.{number - 1}")
            with contextlib.suppress(FileNotFoundError):
                os.replace(previous, Path(f"{target}.{number}"))
        os.replace(target, Path(f"{target}.1"))
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
        for stream, number in bound:
            if stream:
                with contextlib.suppress(OSError, ValueError):
                    stream.flush()
            os.dup2(fd, number)
        return True
    except OSError as exc:
        storage_watch.note_failure(exc, where, path=target)
        raise
    finally:
        if fd >= 0:
            closing, fd = fd, -1
            try:
                os.close(closing)
            except OSError as close_exc:
                storage_watch.note_failure(close_exc, where, path=target)


def keep_log(path: Path, stop: threading.Event, every=60):
    """Rotate ``path`` by size (``rotate_stream_log``) now and every ``every`` seconds until ``stop`` is set."""
    target = Path(path)
    while True:
        try:
            rotate_stream_log(target, LOG_BYTES, LOG_KEEP)
        except OSError as exc:
            storage_watch.note_failure(exc, f"keep_log {target.name}", path=target)
        if stop.wait(every):
            return


def rotate_live(path: Path, max_bytes=10 * 1024 * 1024, keep=4):
    """Bound redirected logs without replacing the inode held by adopted children.

    Like logrotate copytruncate, a small concurrent-write window can lose log
    lines. Durable task/results records never use this best-effort log path.
    """
    target = Path(path)
    try:
        if not target.is_file() or target.stat().st_size < max_bytes:
            return False
        with target.open('r+b') as source, file_lock(target, source=source):
            if os.fstat(source.fileno()).st_size < max_bytes:
                return False
            for number in range(keep, 1, -1):
                previous = Path(str(target) + f'.{number - 1}')
                if previous.exists():
                    previous.replace(Path(str(target) + f'.{number}'))
            destination = Path(str(target) + '.1')
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            # Snapshot a bounded prefix; an active writer cannot keep the copy alive.
            remaining = os.fstat(source.fileno()).st_size
            with os.fdopen(fd, 'wb') as out:
                while remaining:
                    block = source.read(min(remaining, 1024 * 1024))
                    if not block:
                        break
                    out.write(block)
                    remaining -= len(block)
            source.truncate(0)
        return True
    except OSError as exc:
        storage_watch.note_failure(exc, f"rotate {target.name}", path=target)
        raise


def append_private_text(path: Path, content: str) -> None:
    ensure_private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, PRIVATE_FILE_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(content)


def line_log(path: Path, *, max_bytes, keep=1, live=False):
    """A ``log(line)`` that appends ``line`` to ``path`` (0600) after the local time; an OSError is dropped, as a
    log never stops its writer. Past ``max_bytes`` the file goes to ``path.1`` (``keep`` older files): renamed
    once it is larger, or with ``live``, for a file another process may hold open, copied and truncated once it
    is as large (``rotate_live``)."""
    path = Path(path)

    def log(line):
        try:
            if live:
                rotate_live(path, max_bytes=max_bytes, keep=keep)
                append_private_text(path, time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
                return
            path.parent.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > max_bytes:
                for number in range(keep, 1, -1):
                    previous = Path(f"{path}.{number - 1}")
                    if previous.exists():
                        os.replace(previous, f"{path}.{number}")
                os.replace(path, f"{path}.1")
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, PRIVATE_FILE_MODE)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        except OSError as exc:
            storage_watch.note_failure(exc, f"line_log {path.name}", path=path)
    return log
