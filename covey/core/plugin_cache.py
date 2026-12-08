"""What the hot paths build from the plugin files, kept in memory and built again only when those files change.

The ACP agents (core/acp_agents.py ``plugin_agents``, ``agent_dirs``), the 代答 sender (app/proxy/proxy_send.py
``find_proxy_plugin``) and a turn's plugin entries (core/plugin_inject.py ``enabled_entries``) are asked for on every look of
the web page, for every row of a model menu, for every topic and 产物 the page builds. Each ask read registry.json, every
enabled plugin's covey-plugin.json and config/<id>.json, and resolved its folders; on the network disk one such open took
7.8-43 s while a stat of the same file came back at once (2026-12-09: once two plugins were installed, the page's quick look,
touch and pass were left behind on these reads again and again, and a message sent on the page showed there 53 s later).

``kept(key, build)`` builds a value once and keeps it with the stamps (inode, mtime_ns, size) its files had before they were
read: ``read_bytes`` and ``present`` note them, and a ``kept`` used inside another's build passes its own on. Every use stats
those files (a stat, never an open) and the value is built again

- when one of the stamps moved: another process wrote the file (the command line, a task runner, a hand edit), or this one;
- after a read that failed for anything but a missing file (UNREAD never matches a stamp, and wins over a stamp noted before);
- at its next use after this process wrote a plugin file (``changed``: core/plugin_store.py's writes call it), even within
  the same stamp (a file rewritten in the same tick at the same size).

Only the files read are watched: a plugin's entry program, its venv and where a symlink of its folder points are checked when
the value is built (core/plugin_manifest.py resolve_plugin_command). The Bridge runs the commands kept so (an ACP agent's
``models_command``, listing its models); a turn's own agent process is started by its task runner, a process of its own that
builds its agents again. Installs make the venv before they write registry.json; one removed or changed by hand is seen at the
next write of a plugin file or restart. What is kept is shared between threads: callers hand out copies of what is mutable. Keys carry
the plugin folders they read, so two data homes (a test's temporary folder) never share a value. Standard library only: the
task runner and the deploy checks import core/acp_agents.py.
"""
from __future__ import annotations

import contextlib
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Hashable

from covey.core import file_cache, storage_watch

MAX_KEPT = 256  # Values kept at most (one per kind and data home): past it the oldest goes.
UNREAD = ("unread",)  # Noted for a file whose read failed: never a stamp, so the value is built again at its next use.


@dataclass(frozen=True)
class _Kept:
    value: Any
    stamps: tuple  # ((path, stamp), ...): each file the build looked at, with its stamp before the read (None: not there).
    generation: int


_lock = threading.Lock()
_kept: dict = {}
_generation = 0
_building = threading.local()  # ``files``: {path: stamp} of the build under way on this thread; None outside one.


def stamp_of(path) -> tuple | None:
    """(inode, mtime_ns, size) of ``path``, following a link; None when there is none."""
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = os.stat(path)
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _note(path, stamp) -> None:
    files = getattr(_building, "files", None)
    if files is None:
        return
    key = str(path)
    if stamp == UNREAD or key not in files:  # A failed read wins over a stamp noted before it (``present`` first).
        files[key] = stamp


def present(path) -> bool:
    """Whether ``path`` is there, noted for the value being built (one that appears or goes builds it again)."""
    stamp = stamp_of(path)
    _note(path, stamp)
    return stamp is not None


def read_bytes(path) -> bytes:
    """``Path(path).read_bytes()`` (its OSError as it raises it), the file's stamp before the read noted for the value being
    built; a read that failed notes UNREAD, so a passing error of the disk is not kept."""
    stamp = stamp_of(path)
    try:
        with storage_watch.watched("读文件 " + storage_watch.named(path)):
            data = file_cache.retry_transient(Path(path).read_bytes)
    except FileNotFoundError:
        _note(path, None if stamp is None else UNREAD)
        raise
    except OSError:
        _note(path, UNREAD)
        raise
    _note(path, stamp)
    return data


def _pass_on(stamps) -> None:
    """A kept value used inside another's build: its files are that build's too."""
    for path, stamp in stamps:
        _note(path, stamp)


def kept(key: Hashable, build: Callable[[], Any]) -> Any:
    """``build()``'s value for ``key``, built again only as the module says. What ``build`` raises reaches the caller and
    nothing is kept. The value is shared: the caller copies what it hands out that can be changed."""
    with _lock:
        generation = _generation
        entry = _kept.get(key)
    if entry is not None and entry.generation == generation and all(stamp_of(path) == stamp for path, stamp in entry.stamps):
        _pass_on(entry.stamps)
        return entry.value
    outer = getattr(_building, "files", None)
    _building.files = {}
    try:
        value = build()
        stamps = tuple(_building.files.items())
    finally:
        _building.files = outer
    with _lock:
        # Built from what was there before a write of this process (``changed`` since): kept under its generation, so the next
        # use builds it again; never over a value built after that write.
        current = _kept.get(key)
        if current is None or current.generation <= generation:
            _kept.pop(key, None)
            _kept[key] = _Kept(value, stamps, generation)
            while len(_kept) > MAX_KEPT:
                _kept.pop(next(iter(_kept)))
    _pass_on(stamps)
    return value


@contextlib.contextmanager
def writing():
    """Around a write of a plugin file: ``changed`` after it, whether it went through or not."""
    try:
        yield
    finally:
        changed()


def changed() -> None:
    """This process wrote a plugin file (registry.json, a plugin's config, an installed version): every value is built again
    at its next use."""
    global _generation
    with _lock:
        _generation += 1
        _kept.clear()
