"""This checkout's code on the test temp directory (``local_checkout``), for tests that start its scripts as processes.

Every process such a test starts opens the modules it imports again (test_structure's entries test alone 3,800 files). On a
network disk one open in many thousands stands still for a minute or more while the rest take a millisecond, and the child
is over its own limit (60 s in most tests): that stopped release rounds, no matter how loaded the machine was. Processes
started from this copy open nothing in the checkout. Copying reads the same disk, once per test process and with no
limit but scripts/test_map.py's MODULE_TIMEOUT: a slow open there makes the module late, not red.
"""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from support import REPO, TESTS

NAME = "covey-local-checkout"  # The copy's directory: scripts/test_map.py (LOCAL_COPY) maps what ran there to the checkout.
PARTS = ("covey", "bin", "scripts", "extensions", "plugins", "skills", "docs", "pyproject.toml", ".gitignore")
TEST_PARTS = ("fixtures", "support")  # Of tests/: the stand-in programs tests start.
_LOCK = threading.Lock()
_made: list[Path] = []


def local_checkout() -> Path:
    """The copy: PARTS and TEST_PARTS as they are in the working tree, uncommitted changes too, in a git repository of one commit (HEAD is
    not the checkout's, and there is no history). Made once per test process, removed when it ends; do not change it."""
    with _LOCK:
        if not _made:
            base = Path(tempfile.mkdtemp(prefix="checkout-"))
            atexit.register(shutil.rmtree, base, ignore_errors=True)
            copy = base / NAME
            (copy / "tests").mkdir(parents=True)
            # cp, not shutil: test_map.py build notes each file a test process opens as one its tests read.
            parts = [str(REPO / part) for part in PARTS if (REPO / part).exists()]
            subprocess.run(["cp", "-R", *parts, str(copy)], check=True)
            subprocess.run(["cp", "-R", *(str(TESTS / part) for part in TEST_PARTS), str(copy / "tests")], check=True)
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
                   "GIT_AUTHOR_EMAIL": "t@localhost", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost"}
            for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "local copy"]):
                subprocess.run(["git", *command], cwd=copy, env=env, check=True, capture_output=True)
            _made.append(copy)
        return _made[0]
