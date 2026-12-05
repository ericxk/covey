"""The Bridge's copy of the small files its web page and boards look at on every pass (the page's config, project and draft
records, topic.json, history.jsonl, the folders they sit in), with the 本机实时通道 on (app/turns/live.py): those reads come from
memory, and a thread of its own (``file-cache``) looks at the disk behind them.

Only inside ``reading()`` (``scoped``), on the threads that build what the page and the boards show, and only once ``enable``d:
anywhere else, and with the channel off, every function here reads the disk as its caller did before. Only the hot readers keep
what they read (the quick look, the touch, the re-read, 手上的事: ``reading(keep=True)``); the full pass, which reads every
topic's files once a minute, takes what they kept and keeps nothing new (``keep=False``), and a task's trace and checkpoint are
never kept. A file read for the first time is read there and then (as before); from then on the thread looks at it again every
HOT_EVERY seconds while it is read (COLD_EVERY otherwise), reads it again only when its inode, time or size moved (a file of a
folder kept listed: when the listing's inode moved), and lets it go EVICT seconds after its last use, or sooner, the one used
longest ago first, past MAX_TOTAL bytes or MAX_ENTRIES (the web page's config never). This process's own writes
(core/state.py atomic_write_bytes) go in at once. A look stuck on the disk holds up that thread only: the pages read what it
had. Nothing is written; the disk stays the record. Standard library and core/storage_watch.py only (core/state.py imports
this)."""
from __future__ import annotations

import collections
import contextlib
import functools
import itertools
import logging
import os
import threading
import time
from pathlib import Path

from covey.core import storage_watch

LOG = logging.getLogger(__name__)
ERROR_LOG_INTERVAL = 60.0  # Rate-limit background refresh and write-hook warning logs.


def _short_err(exc: Exception, limit: int = 200) -> str:
    msg = str(exc)
    return msg if len(msg) <= limit else msg[:limit - 1] + "…"

HOT_EVERY = 1.0  # A file read again within HOT_FOR seconds of its last read, and lately, is looked at this often (the quick look's).
HOT_FOR = 15.0
COLD_EVERY = 60.0  # Any other, this often.
SAME_LOOK = 0.5  # Reads closer than this are one look's (a step reads one file several times): they do not make it hot.
LIST_EVERY = 30.0  # A folder is listed again when its stamp moves, and this often whatever it says.
EVICT = 600.0  # Forgotten this long after its last use (a pinned one never).
TICK = 0.5  # The thread's rounds.
MAX_BYTES = 2 << 20  # A larger file's content is not kept: it is read where it is used, when its stamp moved, as before.
MAX_TOTAL = 64 << 20  # Contents kept at most, and files and folders known at most: past either, those used longest ago go,
MAX_ENTRIES = 6000  # whole (12-02 T1190: the full pass had filled 128 MiB with 16,822 files in 28 minutes, 3.2 s a round).
RELOAD_MOST = 200  # Files of a folder that changed read again in one round at most; the rest the next.
# Not kept: a task's trace and checkpoint (the 本机实时通道's copy, core/live_book.py, has a running task's; an ended one's is
# read once and kept by the page), nor a gzipped file.
SKIPPED_FOLDERS = frozenset({"traces", "checkpoints"})

_scope = threading.local()  # ``on``: None (the disk), KEEP (the copy, and keep what is read) or PEEK (the copy, keep nothing new).
KEEP, PEEK = "keep", "peek"
_cache = None  # The Cache while enabled.
_tokens = itertools.count(1)


class _Entry:
    __slots__ = ("stamp", "data", "has_data", "want_data", "names", "listed_at", "checked_at", "used_at", "gap", "pinned")

    def __init__(self, now):
        self.stamp = None  # (inode, mtime_ns, size) as last seen; None: not there; a negative inode: this process wrote it since.
        self.data = None  # Its bytes, when kept (has_data).
        self.has_data = False
        self.want_data = False
        self.names = None  # Of a folder listed: {name: (stamp, is_symlink, is_dir)}, a stamp (inode, 0, 0) from the listing.
        self.listed_at = 0.0
        self.checked_at = now
        self.used_at = now
        self.gap = None  # Between its last two looks' reads; None: read once so far.
        self.pinned = False  # Never let go (the web page's config, ``read_bytes(always=True)``).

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
    """{name: (stamp, is_symlink, is_dir)} of the folder's entries; None when it cannot be listed.
    Each entry carries (inode, mtime_ns, size) so in-place writes on non-NFSv4 filesystems are detected."""
    try:
        with storage_watch.watched("列目录 " + storage_watch.named(path)), os.scandir(path) as entries:
            found = {}
            for entry in entries:
                try:
                    stat = entry.stat(follow_symlinks=True)
                    stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
                except OSError:
                    stamp = None
                try:
                    link, folder = entry.is_symlink(), entry.is_dir(follow_symlinks=False)
                except OSError:
                    link = folder = False
                found[entry.name] = (stamp, link, folder)
            return found
    except OSError:
        return None


def _same_file(one, other) -> bool:
    """Whether two stamps describe the same unchanged file state: (inode, mtime_ns, size)."""
    return one is not None and other is not None and one == other


def _skipped(path) -> bool:
    text = str(path)
    return text.endswith(".gz") or os.path.basename(os.path.dirname(text)) in SKIPPED_FOLDERS


class Cache:
    """What is kept: an LRU (``entries``, the one used longest ago first), whole entries let go past MAX_TOTAL bytes or
    MAX_ENTRIES files and folders, or EVICT seconds after their last use; a file in a folder that is kept listed is told
    changed by the listing (its inode), not by a stat of its own."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.entries = collections.OrderedDict()  # str(path) -> _Entry, the one used longest ago first
        self.total = 0
        self.stopped = threading.Event()
        self.thread = None
        self.rounds = 0
        self.round_ms = 0
        self.evicted = 0
        self.gone = 0  # Kept files whose folder's listing no longer has them.
        self.busy_since = None
        self._error_logged_at = -ERROR_LOG_INTERVAL
        self._wrote_error_logged_at = -ERROR_LOG_INTERVAL

    # What the readers ask (``keep``: KEEP's, a new one is kept; PEEK's take what is kept, keep nothing new) --------------

    def _use(self, key, entry, keep):
        """Note a use of ``entry`` (a KEEP reader's: the full pass's would keep every topic's file warm); the caller holds
        ``lock``."""
        if not keep:
            return
        now = self.clock()
        if now - entry.used_at > SAME_LOOK:
            entry.gap, entry.used_at = now - entry.used_at, now
        self.entries.move_to_end(key)

    def _listed(self, key):
        """(the folder's kept entry, the name's row in its listing or None) when ``key``'s folder is kept listed and ``key`` is
        not a folder there; (None, None) otherwise. The caller holds ``lock``."""
        folder = self.entries.get(os.path.dirname(key))
        if folder is None or folder.names is None:
            return None, None
        row = folder.names.get(os.path.basename(key))
        if row is not None and row[2]:
            return None, None  # A folder's inode says nothing of what is in it: its own stat.
        return folder, row

    def _add(self, key):
        entry = self.entries[key] = _Entry(self.clock())
        return entry

    def stamp(self, path, keep=True):
        key = str(path)
        with self.lock:
            folder, row = self._listed(key)
            if folder is not None:
                self._use(os.path.dirname(key), folder, keep)
                return None if row is None else row[0]
            entry = self.entries.get(key)
            if entry is not None:
                self._use(key, entry, keep)
                return entry.stamp
        stamp = _stamp_of(key)
        if keep:
            with self.lock:
                entry = self.entries.get(key) or self._add(key)
                entry.stamp, entry.checked_at = stamp, self.clock()
                self._evict()
        return stamp

    def read_bytes(self, path, keep=True, pin=False):
        """The file's bytes; FileNotFoundError when it is not there (as an open says)."""
        key = str(path)
        with self.lock:
            folder, row = self._listed(key)
            entry = self.entries.get(key)
            if entry is not None and entry.has_data and (folder is None or (row is not None and _same_file(row[0], entry.stamp))):
                self._use(key, entry, keep)
                entry.pinned = entry.pinned or pin
                if entry.data is None:
                    raise FileNotFoundError(2, "No such file or directory", key)
                return entry.data
            listed = folder is not None
            if listed and row is None:  # Its folder's listing says it is not there: nothing kept, nothing read.
                raise FileNotFoundError(2, "No such file or directory", key)
            stamp = row[0] if listed else None
        if not listed:
            if not keep:
                return _read(key)
            stamp = _stamp_of(key)
        data = None if stamp is None else _read(key)  # Raises as the open did: not kept then.
        if keep:
            with self.lock:
                entry = self.entries.get(key) or self._add(key)
                entry.want_data, entry.pinned = True, entry.pinned or pin
                entry.stamp, entry.checked_at = stamp, self.clock()
                self._keep(entry, data)
                self._evict()
        if data is None:
            raise FileNotFoundError(2, "No such file or directory", key)
        return data

    def listing(self, folder, keep=True):
        """{name: (stamp, is_symlink, is_dir)} of the folder's entries ({} without it)."""
        key = str(folder)
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None and entry.names is not None:
                self._use(key, entry, keep)
                return entry.names
        if not keep:
            return _list(key) or {}
        stamp = _stamp_of(key)
        names = (_list(key) if stamp is not None else None) or {}
        if keep:
            with self.lock:
                entry = self.entries.get(key) or self._add(key)
                entry.stamp, entry.names, entry.listed_at = stamp, names, self.clock()
                entry.checked_at = entry.listed_at
                self._evict()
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

    def _drop(self, key, evicted=True):
        """Let ``key`` go: ``evicted`` (past a limit, or idle), else its file is gone (``_reload``: counted as ``gone``)."""
        entry = self.entries.pop(key)
        if entry.has_data and entry.data is not None:
            self.total -= len(entry.data)
        if evicted:
            self.evicted += 1
        else:
            self.gone += 1

    def _evict(self):
        """Let go of those used longest ago, whole, while past MAX_TOTAL or MAX_ENTRIES (a pinned one goes to the end): O(1)
        each. The caller holds ``lock``."""
        guard = len(self.entries)
        while (self.total > MAX_TOTAL or len(self.entries) > MAX_ENTRIES) and guard > 0:
            guard -= 1
            key, entry = next(iter(self.entries.items()))
            if entry.pinned:
                self.entries.move_to_end(key)
                continue
            self._drop(key)

    def drop(self, path) -> None:
        """Forget a cached file entry so the next read fetches fresh data from disk."""
        key = str(path)
        with self.lock:
            entry = self.entries.pop(key, None)
            if entry is not None and entry.has_data and entry.data is not None:
                self.total -= len(entry.data)

    # This process's writes -------------------------------------------------------------------------------------------

    def wrote(self, path, data):
        """``path`` was just written whole with ``data`` (renamed in place): its content and its folder's listing as they are
        now. A new stamp of its own (a negative inode, which no file has, the time now, its size), so a reader that compares
        stamps reads it again (from here)."""
        key, folder = str(path), os.path.dirname(str(path))
        stamp = _written(len(data))
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None:
                entry.stamp = stamp
                self._keep(entry, bytes(data))
            parent = self.entries.get(folder)
            if parent is not None and parent.names is not None:
                names = dict(parent.names)
                names[os.path.basename(key)] = (stamp, False, False)
                parent.names = names
                parent.stamp = _written(0)
            self._evict()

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
            except Exception as exc:  # noqa: BLE001 - the next round tries again; the readers keep what they had
                now = self.clock()
                if now - self._error_logged_at >= ERROR_LOG_INTERVAL:
                    self._error_logged_at = now
                    LOG.warning("file cache refresh failed: %s: %s", type(exc).__name__, _short_err(exc))

    def round(self):
        """One look at each one due: a folder's stat, then its listing when it moved (and its kept files read again when theirs
        moved); a file's stat, then a read when it moved. A file of a folder kept listed is not looked at on its own."""
        begun = self.clock()
        due = []
        with self.lock:
            while self.entries:  # The idle ones are first.
                key, entry = next(iter(self.entries.items()))
                if entry.pinned and begun - entry.used_at > EVICT:
                    self.entries.move_to_end(key)
                    break
                if begun - entry.used_at <= EVICT:
                    break
                self._drop(key)
            for key, entry in self.entries.items():
                if entry.names is None and self._listed(key)[0] is not None:
                    continue
                every = HOT_EVERY if entry.hot(begun) else COLD_EVERY
                if begun - entry.checked_at >= every:
                    due.append((key, entry))
        self.rounds += 1
        try:
            for key, entry in due:
                if self.stopped.is_set():
                    return
                self.busy_since = self.clock()
                try:
                    self._look(key, entry)
                finally:
                    self.busy_since = None
        finally:
            self.round_ms = round((self.clock() - begun) * 1000)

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
                    self._reload(key, names)

    def _reload(self, folder, names):
        """After a listing of ``folder``: its kept files that changed read again (RELOAD_MOST a round), those gone let go. The
        caller holds ``lock``; the reads are done with it let go and taken again."""
        prefix = folder + os.sep
        stale, gone = [], []
        for key, entry in self.entries.items():
            if not key.startswith(prefix) or os.sep in key[len(prefix):] or not entry.has_data:
                continue
            row = names.get(key[len(prefix):])
            if row is None:
                gone.append(key)
            elif not _same_file(row[0], entry.stamp):
                stale.append((key, entry, row[0]))
        for key in gone:
            self._drop(key, evicted=False)
        if not stale:
            return
        self.lock.release()
        try:
            found = []
            for key, entry, stamp in stale[:RELOAD_MOST]:
                try:
                    found.append((key, entry, stamp, _read(key)))
                except OSError:
                    continue
        finally:
            self.lock.acquire()
        for key, entry, stamp, data in found:
            if self.entries.get(key) is entry:
                entry.stamp = stamp
                self._keep(entry, data)
        self._evict()

    def state(self):
        with self.lock:
            busy = self.busy_since
            return {"files": len(self.entries), "bytes": self.total, "rounds": self.rounds,
                    "busy": 0.0 if busy is None else round(self.clock() - busy, 1),
                    "round_ms": self.round_ms, "evicted": self.evicted, "gone": self.gone,
                    "pinned": sum(1 for entry in self.entries.values() if entry.pinned)}


# The switch and the scope ----------------------------------------------------------------------------------------------

def enable(name="file-cache"):
    """Start keeping the files (app/turns/live.py, with the 本机实时通道 on): the Cache, its thread started."""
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
def reading(keep=True):
    """Inside, this thread's reads through this module (and core/state.py read_json) come from the copy, when enabled;
    ``keep``: what is read is kept from then on (the quick look's, the touch's, 手上的事's); not: only what is kept already is
    taken from it, the rest read from the disk as before (the full pass, which reads every topic's once a minute)."""
    before = getattr(_scope, "on", None)
    _scope.on = KEEP if keep else PEEK
    try:
        yield
    finally:
        _scope.on = before


@contextlib.contextmanager
def bypass():
    """Inside, this thread reads the disk even within ``reading()``: a write's read (core/state.py read_for_write)."""
    before = getattr(_scope, "on", None)
    _scope.on = None
    try:
        yield
    finally:
        _scope.on = before


def scoped(step, keep=True):
    """``step`` run inside ``reading(keep)``: a web sync loop's step, the 手上的事 tick."""
    @functools.wraps(step)
    def run(*args, **kwargs):
        with reading(keep):
            return step(*args, **kwargs)
    return run


def active():
    """The Cache to read from on this thread now, or None (read the disk)."""
    cache = _cache
    return cache if cache is not None and getattr(_scope, "on", None) else None


def _keeping() -> bool:
    return getattr(_scope, "on", None) == KEEP


def state():
    cache = _cache
    return None if cache is None else cache.state()


# What the readers call: the copy inside ``reading()``, the disk as before outside it --------------------------------------

def stamp(path):
    """(inode, mtime_ns, size) of the file or folder at ``path``, None when there is none."""
    cache = active()
    if cache is not None and not _skipped(path):
        return cache.stamp(path, _keeping())
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def read_bytes(path, *, always=False):
    """The file's bytes (FileNotFoundError when there is none). ``always``: from the copy whenever it is enabled, not only inside
    ``reading()``, and never let go: a file nothing but a setting writes (the web page's config, core/web_sync.py page_url)."""
    if always and _cache is not None:
        return _cache.read_bytes(path, keep=True, pin=True)
    cache = active()
    if cache is not None and not _skipped(path):
        return cache.read_bytes(path, _keeping())
    with storage_watch.watched("读文件 " + storage_watch.named(path)):
        return Path(path).read_bytes()


def read_text(path, *, always=False) -> str:
    """The file's text: from the copy as ``read_bytes``, else ``Path.read_text()`` as its caller read it before."""
    if (always and _cache is not None) or (active() is not None and not _skipped(path)):
        return read_bytes(path, always=always).decode("utf-8")
    return Path(path).read_text()


def _listing(folder):
    """The folder's entries as {name: (stamp, is_symlink, is_dir)}: kept inside ``reading()``, None outside it."""
    cache = active()
    return None if cache is None else cache.listing(folder, _keeping())


def names(folder, suffix=".json", *, dots=True) -> list:
    """The sorted names of the folder's entries ending in ``suffix`` ([] without it); ``dots``: with those starting with a dot, as
    Path.glob('*.json') gives them."""
    found = _listing(folder)
    if found is None:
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
    found = _listing(folder)
    if found is not None:
        found = {name: row[0] for name, row in found.items()}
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
    found = _listing(os.path.dirname(str(path)))
    if found is not None:
        row = found.get(os.path.basename(str(path)))
        return bool(row and row[1])
    return Path(path).is_symlink()


def wrote(path, data) -> None:
    """core/state.py atomic_write_bytes' hook: this process wrote ``path`` whole. Nothing when not enabled; never raises."""
    cache = _cache
    if cache is None:
        return
    try:
        cache.wrote(path, data)
    except Exception as exc:  # noqa: BLE001 - the copy never fails a write
        now = cache.clock()
        if now - cache._wrote_error_logged_at >= ERROR_LOG_INTERVAL:
            cache._wrote_error_logged_at = now
            LOG.warning("file cache wrote hook failed for %s: %s: %s", os.path.basename(str(path)),
                        type(exc).__name__, _short_err(exc))


def drop(path) -> None:
    """Forget ``path``'s cached copy so the next read goes straight to disk."""
    cache = _cache
    if cache is not None:
        cache.drop(path)


def reset():
    """Tests: no copy, no scope."""
    disable()
    _scope.on = None
