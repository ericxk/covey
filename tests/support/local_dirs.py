"""Keeps the tests out of the account's own local directories: the logs, databases and caches Covey puts on a disk of this
machine (core/local_paths.py), ``~/.local/state/covey`` and ``~/.cache/covey`` on Linux.

Those directories hold one folder per state directory or data home, named by the hash of its path. A test's is a new
temporary path every time, so each left its folders in the real place for good: tens of thousands a day.

``isolate`` (from this package's ``__init__``, before any test module loads covey) gives the process a directory of its own
for them, removed when it ends. ``XDG_STATE_HOME`` and ``XDG_CACHE_HOME`` name it (``own``), so the processes a test starts
write there too; a test that makes up an environment of its own puts ``own`` in it. Covey passes over a directory on a memory or
network disk or in a task's own and goes back to the account's home, so each place is tried by asking
``resolve_local_roots`` itself. A temporary directory (``TMPDIR``) in the real place, which a Covey topic's shell has, is
replaced by one in there too: every ``tempfile`` call would be a write into the real place.

``install`` makes a write that reaches the real directories anyway fail: it raises where it happens, and ``check`` fails the
test for one that was swallowed or made by a thread. A child process is not watched, only sent elsewhere. A test module that
does not import this package gets none of this when run by its name (``python -m unittest test_x`` in tests/): with
test_map.py or ``discover``, which import it first, a test of such a module that writes logs or caches fails (``_alone``).
Left alone is ``page/``, the page databases: state/place.py reads no environment variable on purpose, and the tests that start one remove its
folder. On macOS, where Covey reads no ``XDG_*``, neither is done.
"""
from __future__ import annotations

import atexit
import contextlib
import functools
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
PREFIX = "covey-td-"  # One per run; each of its test processes has a directory in it.
XDG = ("XDG_STATE_HOME", "XDG_CACHE_HOME")
KEPT_SECONDS = 86400  # A directory this old is of a run that was killed.
WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT

own: dict[str, str] = {}  # This process's directory, as the variables Covey reads.
real: tuple[str, ...] = ()  # The account's own directories, each ending in a separator; empty: nothing is watched.
found: list[str] = []  # Writes into them not yet failed in a test.
_guard = threading.Lock()


class RealDirectoryWritten(AssertionError):
    """A test wrote into the account's own local directories."""


def _variables(directory) -> dict:
    return {name: str(Path(directory) / leaf) for name, leaf in zip(XDG, ("s", "c"))}


def _used(directory, local_paths) -> bool:
    """Whether Covey would keep its local files in ``directory``, given in the variables."""
    roots = local_paths.resolve_local_roots({**os.environ, **_variables(directory)})
    return all(Path(root).is_relative_to(directory) for root in (roots.state_root, roots.cache_root))


def isolate() -> None:
    global real
    if not sys.platform.startswith("linux"):
        return
    from covey.core import local_paths

    plain = local_paths.resolve_local_roots({name: value for name, value in os.environ.items() if name not in XDG})
    real = tuple(f"{root}/" for root in (plain.state_root, plain.cache_root))
    run = Path(os.environ.get(XDG[0]) or "/").parent.parent
    if run.name.startswith(PREFIX) and run.is_dir():  # Started by a test process, which removes this too if we are killed.
        directory = made = Path(tempfile.mkdtemp(prefix="", dir=run))
    else:
        # The shortest first: a Unix socket's path, some are in there, is 107 characters at most.
        places = ("/var/tmp", tempfile.gettempdir(), os.environ.get("BRIDGE_TEST_EXEC_TMPDIR"))
        base = next((base for base in places if base and not f"{base}/".startswith(real)
                     and _used(Path(base) / PREFIX, local_paths)), None)
        if base is None:
            raise RuntimeError("no temporary directory on a disk of this machine's own for the tests' local files: name one "
                               "in BRIDGE_TEST_EXEC_TMPDIR")
        for old in Path(base).glob(f"{PREFIX}*"):
            with contextlib.suppress(OSError):  # Another run removed it.
                stat = old.lstat()
                if stat.st_uid == os.getuid() and time.time() - stat.st_mtime > KEPT_SECONDS:
                    shutil.rmtree(old, ignore_errors=True)
        made = Path(tempfile.mkdtemp(prefix=PREFIX, dir=base))
        directory = Path(tempfile.mkdtemp(prefix="", dir=made))
    own.update(_variables(directory))
    os.environ.update(own)
    if f"{tempfile.gettempdir()}/".startswith(real):
        tempfile.tempdir = os.environ["TMPDIR"] = tempfile.mkdtemp(prefix="", dir=directory)
    atexit.register(_leave, made, os.getpid())


def _leave(made, owner) -> None:
    """At exit: remove what this process made; a write into the real directories no test failed for ends it with status 1."""
    if os.getpid() != owner:  # A fork of it.
        return
    shutil.rmtree(made, ignore_errors=True)
    if found:
        print("written in the account's own local directories after the last test:\n  " + "\n  ".join(found),
              file=sys.stderr, flush=True)
        sys.stdout.flush()
        os._exit(1)


def watch(event, args) -> None:
    """The audit hook: raises on a directory made or a file opened for writing in the real directories."""
    if event == "open":
        if not isinstance(args[2], int) or not args[2] & WRITES:
            return
    elif event != "os.mkdir":
        return
    path = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else ""
    if path.startswith(real) and not f"{path}/".startswith(f"{real[0]}page/"):
        with _guard:
            found.append(path)
        raise RealDirectoryWritten(f"a test wrote {path}, one of the account's own directories")


def check() -> None:
    """Fail on the writes into the real directories since the last check."""
    with _guard:
        seen, found[:] = list(found), []
    if seen:
        raise RealDirectoryWritten("written in the account's own local directories (tests/support/local_dirs.py):\n  "
                                   + "\n  ".join(seen))


@functools.lru_cache(maxsize=None)
def _alone(module) -> bool:
    """Whether ``module`` is a test module of the core that imports this package neither itself nor through another one."""
    path = Path(getattr(sys.modules.get(module), "__file__", None) or "/").resolve()
    if path.parent != TESTS:
        return False
    seen, names = set(), [path.stem]
    while names:
        name = names.pop()
        file = TESTS / f"{name}.py"
        if name not in seen and file.is_file():  # Not one: a line of a text in the module that reads like an import.
            seen.add(name)
            text = file.read_text(encoding="utf-8")
            if re.search(r"^(?:from|import) support\b", text, re.MULTILINE):
                return False
            names += re.findall(r"^(?:from|import) (test_\w+)", text, re.MULTILINE)
    return True


def _folders() -> set[Path]:
    """What Covey has made so far in this process's own directory: a folder per state directory or data home, which the
    caches have at the top and in ``tmp`` and ``deploy-tmp`` (core/local_paths.py runtime_tmp, deploy_tmp)."""
    state, cache = (Path(own[name]) / "covey" for name in XDG)
    return {*state.glob("*/*"), *cache.glob("*"), *cache.glob("t/*"), *cache.glob("tmp/*"), *cache.glob("deploy-tmp/*")}


def _check_alone(module, before) -> None:
    new = _folders() - before
    if new:
        raise AssertionError(f"{module} makes Covey write logs or caches and does not import support: run by its name it writes "
                             "them in the account's own directories. Add `from support import local_dirs` and "
                             "`tearDownModule = local_dirs.check` to it. Written:\n  " + "\n  ".join(sorted(map(str, new))))


def install() -> None:
    if not real:
        return
    sys.addaudithook(watch)
    run = unittest.TestCase.run

    def checked_run(self, result=None):
        self.addCleanup(check)  # The first added runs last: after the test's own cleanups.
        if _alone(type(self).__module__):
            self.addCleanup(_check_alone, type(self).__module__, _folders())
        return run(self, result)

    unittest.TestCase.run = checked_run
