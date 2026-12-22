"""送审前检查: whether the commits a topic delivers passed the check their repository has for a branch before its review.

A repository has it when its checkout's ``scripts/land.py`` has the ``check`` command (its opening lines name it: LISTED). That
command keeps what it found by commit in the clone's shared git directory, ``covey-land/checks/<commit>.json`` (``state``:
PASSED or not). ``unchecked`` is what 实查 asks (core/fact_check.py): the delivered commits nothing says passed. A commit
is let go when a record of it passed, or one of a later commit of its branch (the topic's worktree is on), when the branch
was handed in with it (scripts/land.py checks it then) and when it is on main.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from covey.core.delivery_pipeline import LAND, land_name

SCRIPT = Path("scripts") / "land.py"
LISTED = b"scripts/land.py check"
OPENING = 4096  # Bytes of the script looked at for LISTED: its docstring lists its commands first.
MAIN = "origin/main"
PASSED = "passed"
GIT_SECONDS = 2.0


def _git(repo: Path, *args) -> str | None:
    """What git prints in ``repo``; None when it fails or takes longer than GIT_SECONDS."""
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=GIT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _has_check(repo: Path) -> bool:
    try:
        with open(repo / SCRIPT, "rb") as script:
            return LISTED in script.read(OPENING)
    except OSError:
        return False


def _record(path: Path) -> dict:
    """A record land.py keeps, {} when it is not there or cannot be read."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _passed(checks: Path, commit: str) -> bool:
    """Whether a record of ``commit`` (a full or short id) passed."""
    return any(_record(path).get("state") == PASSED for path in checks.glob(f"{commit}*.json"))


def unchecked(repos, commits) -> list[str]:
    """Those of ``commits`` (full or short ids) that one of ``repos`` (a topic's checkouts) has, with the check, and that
    nothing says passed. One no repository here has, or git cannot tell of now, is not among them."""
    clones: dict[Path, tuple[Path, list[str]]] = {}  # The shared git directory -> (a checkout, the commits let go).
    for repo in dict.fromkeys(Path(repo) for repo in repos):
        if not _has_check(repo):
            continue
        said = (_git(repo, "rev-parse", "--git-common-dir", "HEAD", "--abbrev-ref", "HEAD") or "").splitlines()
        if len(said) != 3:
            continue
        shared, head, branch = (repo / said[0]).resolve(), said[1], land_name(said[2])
        let_go = clones.setdefault(shared, (repo, []))[1]
        land = shared / LAND
        if _passed(land / "checks", head):
            let_go.append(head)
        result = _record(land / "results" / f"{branch}.json")
        handed = result.get("handed_in") if result.get("state") == "merged" else None
        let_go += [commit for commit in (handed, _record(land / "queue" / f"{branch}.json").get("commit")) if commit]
    missing = []
    for shared, (repo, let_go) in clones.items():
        passed = [commit for commit in commits if _passed(shared / LAND / "checks", commit)]
        for commit in commits:
            if commit in passed or commit in missing:
                continue
            # The newest commit that ``commit`` brings beyond those let go and main: none when it is one of theirs.
            if _git(repo, "rev-list", "--max-count=1", commit, "--not", *let_go, *passed, MAIN):
                missing.append(commit)
    return missing
