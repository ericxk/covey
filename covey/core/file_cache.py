"""The Bridge's copy of the small files its web page and boards look at on every pass (the page's config, project and draft
records, topic.json, history.jsonl, the folders they sit in), with the 本机实时通道 on (app/live.py): those reads come from
memory, and a thread of its own (``file-cache``) looks at the disk behind them.

Only inside ``reading()`` (``scoped``), on the threads that build what the page and the boards show, and only once ``enable``d:
anywhere else, and with the channel off, every function here reads the disk as its caller did before. A file read for the
first time is read there and then (as before); from then on the thread looks at it again every HOT_EVERY seconds while it is
read (COLD_EVERY otherwise), reads it again only when its inode, time or size moved, and forgets it EVICT seconds after its
last use. This process's own writes (core/state.py atomic_write_bytes) go in at once. A look stuck on the disk holds up that
thread only: the pages read what it had. Nothing is written; the disk stays the record. Standard library and
core/storage_watch.py only (core/state.py imports this)."""
from __future__ import annotations

import contextlib
import functools
import itertools
import os
import threading
import time
from pathlib import Path

from covey.core import storage_watch

HOT_EVERY = 1.0  # A file read again within HOT_FOR seconds of its last read, and lately, is looked at this often (the quick look's).
HOT_FOR = 15.0
COLD_EVERY = 60.0  # Any other, this often: the web page's full pass reads each topic's once a minute, and stat-ed them as often.
SAME_LOOK = 0.5  # Reads closer than this are one look's (a step reads one file several times): they do not make it hot.
LIST_EVERY = 30.0  # A folder is listed again when its stamp moves, and this often whatever it says.
EVICT = 600.0  # Forgotten this long after its last use.
TICK = 0.5  # The thread's rounds.
MAX_BYTES = 2 << 20  # A larger file's content is not kept: it is read where it is used, when its stamp moved, as before.
MAX_TOTAL = 128 << 20  # Contents kept at most: past it, those used longest ago go first.

_scope = threading.local()
_cache = None  # The Cache while enabled.
_tokens = itertools.count(1)


class _Entry:
    __slots__ = ("stamp", "data", "has_data", "want_data", "names", "listed_at", "checked_at", "used_at", "gap")

    def __init__(self, now):
        self.stamp = None  # (inode, mtime_ns, size) as last seen; None: not there; a negative inode: this process wrote it since.
        self.data = None  # Its bytes, when kept (has_data).
        self.has_data = False
        self.want_data = False
        self.names = None  # Of a folder listed: {name: ((inode, mtime_ns, size) or None, is_symlink)}.
        self.listed_at = 0.0
        self.checked_at = now
        self.used_at = now
        self.gap = None  # Between its last two looks' reads; None: read once so far.

    def hot(self, now):
        return self.gap is not None and self.gap < HOT_FOR and now - self.used_at < HOT_FOR


def _written(size):
    return -next(_tokens), time.time_ns(), size


def _stamp_of(path):
    """(inode, mtime_ns, size) of ``path`` (following a link, as Path.stat does), None when there is none."""
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = os.stat(path)
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _read(path):
    with storage_watch.watched("读文件 " + storage_watch.named(path)):
        with open(path, "rb") as handle:
            return handle.read()


def _list(path):
    """{name: (stamp, is_symlink)} of the folder's entries; None when it cannot be listed. An entry's stamp is its inode as the
    listing gives it, (inode, 0, 0), no stat a file: every writer renames a new file in (a new inode), and a stat of each of
    the thousands in main-thread/relays was most of the slow listings of 12-02 (T1137)."""
    try:
        with storage_watch.watched("列目录 " + storage_watch.named(path)), os.scandir(path) as entries:
            found = {}
            for entry in entries:
                try:
                    stamp = (entry.inode(), 0, 0)
                except OSError:
                    stamp = None
                try:
                    link = entry.is_symlink()
                except OSError:
                    link = False
                found[entry.name] = (stamp, link)
            return found
    except OSError:
        return None


class Cache:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.entries = {}  # str(path) -> _Entry
        self.total = 0
        self.stopped = threading.Event()
        self.thread = None
        self.rounds = 0
        self.busy_since = None

    # What the readers ask --------------------------------------------------------------------------------------------

    def _entry(self, key):
        """(entry, new) of ``key``, its use noted; the caller holds ``lock``."""
        now = self.clock()
        entry = self.entries.get(key)
        if entry is None:
            entry = self.entries[key] = _Entry(now)
            return entry, True
        if now - entry.used_at > SAME_LOOK:
            entry.gap, entry.used_at = now - entry.used_at, now
        return entry, False

    def stamp(self, path):
        key = str(path)
        with self.lock:
            entry, new = self._entry(key)
            if not new:
                return entry.stamp
        stamp = _stamp_of(key)
        with self.lock:
            entry.stamp, entry.checked_at = stamp, self.clock()
        return stamp

    def read_bytes(self, path):
        """The file's bytes; FileNotFoundError when it is not there (as an open says)."""
        key = str(path)
        with self.lock:
            entry, _ = self._entry(key)
            entry.want_data = True
            if entry.has_data:
                if entry.data is None:
                    raise FileNotFoundError(2, "No such file or directory", key)
                return entry.data
        stamp = _stamp_of(key)
        data = None if stamp is None else _read(key)  # Raises as the open did: not kept then.
        with self.lock:
            entry.stamp, entry.checked_at = stamp, self.clock()
            self._keep(entry, data)
        if data is None:
            raise FileNotFoundError(2, "No such file or directory", key)
        return data

    def listing(self, folder):
        """{name: (stamp, is_symlink)} of the folder's entries ({} without it)."""
        key = str(folder)
        with self.lock:
            entry, _ = self._entry(key)
            if entry.names is not None:
                return entry.names
        stamp = _stamp_of(key)
        names = (_list(key) if stamp is not None else None) or {}
        with self.lock:
            entry.stamp, entry.names, entry.listed_at = stamp, names, self.clock()
            entry.checked_at = entry.listed_at
        return names

    def _keep(self, entry, data, too_large=False):
        """``data`` as ``entry``'s content (None: not there), unless it is (``too_large``) too large; the caller holds ``lock``."""
        if entry.has_data and entry.data is not None:
            self.total -= len(entry.data)
        if too_large or (data is not None and len(data) > MAX_BYTES):
            entry.data, entry.has_data = None, False
            return
        entry.data, entry.has_data = data, True
        if data is not None:
            self.total += len(data)
        while self.total > MAX_TOTAL:
            oldest = min((e for e in self.entries.values() if e.has_data and e.data), key=lambda e: e.used_at, default=None)
            if oldest is None or oldest is entry:
                break
            self.total -= len(oldest.data)
            oldest.data, oldest.has_data = None, False

    # This process's writes -------------------------------------------------------------------------------------------

    def wrote(self, path, data):
        """``path`` was just written whole with ``data`` (renamed in place): its content and its folder's listing as they are
        now. A new stamp of its own (a negative inode, which no file has, the time now, its size), so a reader that compares
        stamps reads it again (from here)."""
        key, folder = str(path), os.path.dirname(str(path))
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None:
                entry.stamp = _written(len(data))
                self._keep(entry, bytes(data))
            parent = self.entries.get(folder)
            if parent is not None and parent.names is not None:
                names = dict(parent.names)
                names[os.path.basename(key)] = (_written(len(data)), False)
                parent.names = names
                parent.stamp = _written(0)

    # The thread behind them ------------------------------------------------------------------------------------------

    def start(self, name):
        self.thread = threading.Thread(target=self.run, daemon=True, name=name)
        self.thread.start()

    def stop(self):
        self.stopped.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)

    def run(self):
        while not self.stopped.wait(TICK):
            try:
                self.round()
            except Exception:  # noqa: BLE001 - the next round tries again; the readers keep what they had
                pass

    def round(self):
        """One look at each file due: a stat, then a read or a listing when it moved."""
        now = self.clock()
        due = []
        with self.lock:
            for key, entry in list(self.entries.items()):
                if now - entry.used_at > EVICT:
                    if entry.has_data and entry.data is not None:
                        self.total -= len(entry.data)
                    del self.entries[key]
                    continue
                every = HOT_EVERY if entry.hot(now) else COLD_EVERY
                if now - entry.checked_at >= every:
                    due.append((key, entry))
        self.rounds += 1
        for key, entry in due:
            if self.stopped.is_set():
                return
            self.busy_since = self.clock()
            try:
                self._look(key, entry)
            finally:
                self.busy_since = None

    def _look(self, key, entry):
        stamp = _stamp_of(key)
        with self.lock:
            moved = stamp != entry.stamp
            want_data, listed, listed_at = entry.want_data, entry.names is not None, entry.listed_at
        data = names = None
        read = want_data and moved and stamp is not None
        if read and stamp[2] <= MAX_BYTES:
            try:
                data = _read(key)
            except OSError:
                return  # Looked at again next round; the readers keep what they had.
        relist = listed and stamp is not None and (moved or self.clock() - listed_at >= LIST_EVERY)
        if relist:
            names = _list(key)
            if names is None:
                return
        with self.lock:
            if self.entries.get(key) is not entry:
                return
            entry.checked_at = self.clock()
            entry.stamp = stamp
            if want_data and moved:
                if stamp is None:
                    self._keep(entry, None)
                else:  # Too large now: not kept, read where it is used.
                    self._keep(entry, data, too_large=data is None)
            if listed:
                if stamp is None:
                    entry.names, entry.listed_at = {}, entry.checked_at
                elif names is not None:
                    entry.names, entry.listed_at = names, entry.checked_at

    def state(self):
        with self.lock:
            busy = self.busy_since
            return {"files": len(self.entries), "bytes": self.total, "rounds": self.rounds,
                    "busy": 0.0 if busy is None else round(self.clock() - busy, 1)}


# The switch and the scope ----------------------------------------------------------------------------------------------

def enable(name="file-cache"):
    """Start keeping the files (app/live.py, with the 本机实时通道 on): the Cache, its thread started."""
    global _cache
    if _cache is None:
        cache = Cache()
        cache.start(name)
        _cache = cache
    return _cache


def disable():
    global _cache
    cache, _cache = _cache, None
    if cache is not None:
        cache.stop()


def enabled() -> bool:
    return _cache is not None


@contextlib.contextmanager
def reading():
    """Inside, this thread's reads through this module (and core/state.py read_json) come from the copy, when enabled."""
    before = getattr(_scope, "on", False)
    _scope.on = True
    try:
        yield
    finally:
        _scope.on = before


@contextlib.contextmanager
def bypass():
    """Inside, this thread reads the disk even within ``reading()``: a write's read (core/state.py read_for_write)."""
    before = getattr(_scope, "on", False)
    _scope.on = False
    try:
        yield
    finally:
        _scope.on = before


def scoped(step):
    """``step`` run inside ``reading()``: a web sync loop's step, the 手上的事 tick."""
    @functools.wraps(step)
    def run(*args, **kwargs):
        with reading():
            return step(*args, **kwargs)
    return run


def active():
    """The Cache to read from on this thread now, or None (read the disk)."""
    cache = _cache
    return cache if cache is not None and getattr(_scope, "on", False) else None


def state():
    cache = _cache
    return None if cache is None else cache.state()


# What the readers call: the copy inside ``reading()``, the disk as before outside it --------------------------------------

def stamp(path):
    """(inode, mtime_ns, size) of the file or folder at ``path``, None when there is none."""
    cache = active()
    if cache is not None:
        return cache.stamp(path)
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def read_bytes(path, *, always=False):
    """The file's bytes (FileNotFoundError when there is none). ``always``: from the copy whenever it is enabled, not only inside
    ``reading()``: a file nothing but a setting writes (the web page's config, core/web_sync.py page_url)."""
    cache = _cache if always else active()
    if cache is not None:
        return cache.read_bytes(path)
    with storage_watch.watched("读文件 " + storage_watch.named(path)):
        return Path(path).read_bytes()


def read_text(path, *, always=False) -> str:
    """The file's text: from the copy as ``read_bytes``, else ``Path.read_text()`` as its caller read it before."""
    cache = _cache if always else active()
    if cache is not None:
        return cache.read_bytes(path).decode("utf-8")
    return Path(path).read_text()


def names(folder, suffix=".json", *, dots=True) -> list:
    """The sorted names of the folder's entries ending in ``suffix`` ([] without it); ``dots``: with those starting with a dot, as
    Path.glob('*.json') gives them."""
    cache = active()
    if cache is not None:
        found = cache.listing(folder)
    else:
        try:
            with storage_watch.watched("列目录 " + storage_watch.named(folder)), os.scandir(folder) as entries:
                found = {entry.name: None for entry in entries}
        except OSError:
            found = {}
    return sorted(name for name in found if name.endswith(suffix) and (dots or not name.startswith(".")))


def paths(folder, pattern="*.json") -> list:
    """``sorted(Path(folder).glob(pattern))`` for a ``*<suffix>`` pattern: from the folder's listing inside ``reading()``."""
    if active() is None:
        return sorted(Path(folder).glob(pattern))
    if not pattern.startswith("*") or any(ch in pattern[1:] for ch in "*?["):
        return sorted(Path(folder).glob(pattern))
    return [Path(folder) / name for name in names(folder, pattern[1:])]


def stamps(folder, suffix=".json", *, dots=False) -> dict:
    """{name: stamp} of the folder's files ending in ``suffix`` (none starting with a dot unless ``dots``), {} without the folder:
    to tell a file that changed (a writer renames a new one in). Outside ``reading()`` (inode, mtime_ns, size) from one listing and
    a stat a file; inside it (inode, 0, 0) from the kept listing (``_list``). Compare one with one of the same kind only."""
    cache = active()
    if cache is not None:
        found = {name: stamp for name, (stamp, _) in cache.listing(folder).items()}
    else:
        found = {}
        try:
            with storage_watch.watched("列目录 " + storage_watch.named(folder)), os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        stat = entry.stat()
                    except OSError:
                        continue
                    found[entry.name] = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except OSError:
            return {}
    return {name: stamp for name, stamp in sorted(found.items())
            if stamp is not None and name.endswith(suffix) and (dots or not name.startswith("."))}


def is_symlink(path) -> bool:
    """Path(path).is_symlink(), from its folder's listing inside ``reading()``."""
    cache = active()
    if cache is not None:
        found = cache.listing(os.path.dirname(str(path))).get(os.path.basename(str(path)))
        return bool(found and found[1])
    return Path(path).is_symlink()


def wrote(path, data) -> None:
    """core/state.py atomic_write_bytes' hook: this process wrote ``path`` whole. Nothing when not enabled; never raises."""
    cache = _cache
    if cache is None:
        return
    try:
        cache.wrote(path, data)
    except Exception:  # noqa: BLE001 - the copy never fails a write
        pass


def reset():
    """Tests: no copy, no scope."""
    disable()
    _scope.on = False
