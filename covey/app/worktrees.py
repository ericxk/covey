"""Topic worktrees under core/workspaces.py ``worktree_root()``: which there are, which may go, and removing one.

One rule for both places that offer them for cleaning: the 网页「常用路径」 (app/web/web_settings.py, data contract v43 ``repos``'s
``worktrees`` and ``worktrees_prune``) and the evening digest's 话题 worktree (app/panels/digest.py ``worktrees_view``, 清掉).

- What there are (``scan_worktrees``): two levels of the root at most, the layout ``T<号>-<id8>/<仓库>/`` and the old
  ``<仓库>-<时间>-<id8>``; a directory is a worktree when it is no link and its ``.git`` is a file (``is_worktree``). No git, no
  deeper, at most WORKTREE_SCAN. The scan and the branch reads run in a thread of their own (``Scan``), one per root at a time:
  a page asked for while one runs waits for that one, it does not start a second; a network disk that hangs leaves one thread,
  not one per page. ``worktrees_page`` waits WORKTREE_SECONDS for it; a scan not done by then gives the last complete scan
  marked ``stale``, or before any ``reading``, never a partial or empty list that reads as a full one.
- Which may go (``topic_ended``): the worktree's topic, by the id8 in its path, has every job ended and the last more than
  PRUNABLE_AFTER ago; one that cannot be told is not offered.
- Removing one (``prune_worktrees``, the one entry of the page and of 清掉): each path read again at the click
  (``prune_refusal``: its topic as above, no running job with its workdir in it, no background command or pending revisit of
  its topic, no process in it), for ``T<号>-<id8>/<仓库>/`` under the lock core/repomap.py ``worktree_for`` takes to use it
  again, so a topic starting again does not have it removed under it; only a worktree directory under the root, no link;
  ``git worktree remove`` without --force from its main repository (one with changes, untracked files or a lock stays), its
  branch untouched.
"""
from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from covey.core import bg, revisits
from covey.core.file_lock import file_lock
from covey.core.jobs import running_job_records, topic_job_records
from covey.core.process import paths_in_use
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import ENDED
from covey.core.workspaces import worktree_root

PRUNE_MAX = 50  # The most worktrees offered for cleaning (core/web_sync.py's check of worktrees_prune's payload is the same).
WORKTREE_SCAN = 200  # The most worktree directories counted (two levels of worktree_root(), no deeper).
WORKTREE_SECONDS = 4.0  # How long a page waits for the scan: past it, the last complete scan (``stale``) or ``reading``.
PRUNABLE_AFTER = 86400  # A worktree is offered for cleaning once its topic ended this long ago.
GIT_SECONDS = 20  # ``git worktree remove``'s time.
NEW_LAYOUT, TOPIC_DIR = re.compile(r"T(\d+)-([0-9a-f]{8})"), re.compile(r"(?:.*-)?([0-9a-f]{8})")
REMOVED, KEPT, SKIPPED = "removed", "kept", "skipped"  # ``Pruned.outcome``.


def worktree_branch(path) -> str:
    """The branch a worktree has checked out, from its ``.git`` file and the HEAD that names: two small reads, no git."""
    try:
        text = (path / ".git").read_text(encoding="utf-8")[:500]
        if not text.startswith("gitdir:"):
            return ""
        head = (Path(text[len("gitdir:"):].strip()) / "HEAD").read_text(encoding="utf-8")[:300]
    except (OSError, ValueError):
        return ""
    return head[len("ref: refs/heads/"):].strip() if head.startswith("ref: refs/heads/") else ""


def is_worktree(path) -> bool:
    """Whether ``path`` is a git worktree's directory: a real directory (no link) whose ``.git`` is a file."""
    try:
        return path.is_dir() and not path.is_symlink() and (path / ".git").is_file() and not (path / ".git").is_symlink()
    except OSError:
        return False


def scan_worktrees(root, found) -> None:
    """The worktrees under ``root``, two levels at most (the new layout ``T<号>-<id8>/<仓库>/``, the old ``<仓库>-<时间>-<id8>``), appended
    to ``found`` as {rel (the path under root), repo, topic8, number}: no deeper, no git, at most WORKTREE_SCAN."""
    try:
        top = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return
    for first in top:
        if len(found) >= WORKTREE_SCAN:
            return
        path = Path(first.path)
        if first.name.startswith(".") or not is_dir_here(first):
            continue
        if is_worktree(path):
            found.append({"rel": first.name, "repo": first.name, "topic8": (TOPIC_DIR.fullmatch(first.name) or [None, ""])[1],
                          "number": None, "path": path})
            continue
        match = NEW_LAYOUT.fullmatch(first.name)
        if not match:
            continue
        try:
            second = sorted(os.scandir(path), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in second:
            if len(found) >= WORKTREE_SCAN:
                return
            if is_dir_here(entry) and is_worktree(Path(entry.path)):
                found.append({"rel": f"{first.name}/{entry.name}", "repo": entry.name, "topic8": match[2],
                              "number": int(match[1]), "path": Path(entry.path)})


def is_dir_here(entry) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


@dataclasses.dataclass(frozen=True)
class Ended:
    """``topic_ended``'s answer: the topic, its number (None when topic.json has none) and when its last job ended; or, when
    its worktree may not go, ``why`` (the words the receipt shows)."""

    topic: str = ""
    number: int | None = None
    at: float | None = None
    why: str = ""


def topic_ended(state_dir, topics, id8, now) -> Ended:
    """Whether the topic whose id starts with ``id8`` (``topics``: the topic directories' names) has every job over and the
    last more than PRUNABLE_AFTER ago; ``why`` not when that cannot be told: no or several topics by that name, no job, one
    still not ended, one without a time."""
    ids = [name for name in topics if name.startswith(id8)] if id8 else []
    if len(ids) != 1:
        return Ended(why="找不到它的话题" if not ids else "对得上的话题不止一个")
    try:
        records = topic_job_records(Path(state_dir), ids[0])
    except Exception as exc:  # noqa: BLE001 - not told, and the page says why
        return Ended(why=f"读不了话题的任务记录（{type(exc).__name__}）")
    if not records:
        return Ended(why="话题没有任务记录")
    if any(str(record.get("status") or "") not in ENDED for record in records):
        return Ended(why="话题还有任务没结束")
    stamps = [epoch_seconds(record.get("updated_at") or record.get("created_at")) for record in records]
    if any(stamp is None for stamp in stamps):
        return Ended(why="话题的任务记录缺时间")
    if now - max(stamps) <= PRUNABLE_AFTER:
        return Ended(why="话题一天内还有动静")
    number = read_object(Path(state_dir) / "topics" / ids[0] / "topic.json").get("topic_number")
    return Ended(ids[0], number if type(number) is int else None, max(stamps))


class Scan:
    """One scan of a worktree root in a thread of its own (``worktrees_page``): ``scan_worktrees`` and each one's branch
    (``worktree_branch``), so a page given an older scan reads nothing on that disk. ``done`` once it ended; the scan of a
    root that ended is kept as LAST_SCAN, the scan running as SCANS, both under SCANS_LOCK."""

    def __init__(self, root) -> None:
        self.root, self.found, self.done = root, [], False
        self.worker = threading.Thread(target=self.run, name="worktree-scan", daemon=True)

    def run(self) -> None:
        try:
            scan_worktrees(self.root, self.found)
            for each in self.found:
                each["branch"] = worktree_branch(each["path"])
            self.done = True
        finally:  # The next page starts a new scan, even after this one failed.
            with SCANS_LOCK:
                SCANS.pop(str(self.root), None)
                if self.done:
                    LAST_SCAN[str(self.root)] = (time.time(), self.found)


SCANS_LOCK = threading.Lock()
SCANS: dict[str, Scan] = {}  # root -> its scan running now: at most one a root.
LAST_SCAN: dict[str, tuple[float, list]] = {}  # root -> (when, what) of its last complete scan.


def worktrees_page(state_dir, now) -> dict:
    """``worktrees`` of the repos page: {total, prunable: [{repo, branch, tail, topic_number?, ended_at?}]}: the worktrees under
    core/workspaces.py ``worktree_root()`` (``Scan``: the one running, else a new one; WORKTREE_SECONDS at most), those whose
    topic ended over a day ago offered for cleaning (``topic_ended``; one that cannot be told is not), PRUNE_MAX at most.
    A scan not done in time: the last complete one with ``stale`` and ``scanned_at``, or before any {total 0, prunable [],
    ``reading``}. ``tail`` is the path under that root, which ``prune_worktrees`` takes as it is."""
    root = worktree_root()
    with SCANS_LOCK:
        scan = SCANS.get(str(root))
        if scan is None:
            scan = SCANS[str(root)] = Scan(root)
            scan.worker.start()
    scan.worker.join(WORKTREE_SECONDS)
    marks = {}
    if scan.done:
        found = scan.found
    else:
        with SCANS_LOCK:
            last = LAST_SCAN.get(str(root))
        if last is None:
            return {"total": 0, "prunable": [], "reading": True}
        found, marks = last[1], {"stale": True, "scanned_at": last[0]}
    topics = []
    if found:
        try:
            topics = os.listdir(Path(state_dir) / "topics")
        except OSError:
            topics = []
    prunable = []
    for each in found:
        ended = topic_ended(state_dir, topics, each["topic8"], now)
        if ended.why:
            continue
        number = each["number"] or ended.number
        prunable.append({"repo": each["repo"], "branch": each["branch"], "tail": each["rel"],
                         **({"topic_number": number} if number else {}), "ended_at": ended.at})
        if len(prunable) >= PRUNE_MAX:
            break
    return {"total": len(found), "prunable": prunable, **marks}


@dataclasses.dataclass(frozen=True)
class Pruned:
    """What ``prune_worktrees`` did with one path (``path`` as it was asked): REMOVED; SKIPPED, not a worktree to remove or not
    one that may go now (``why``); KEPT, git would not remove it (``why``: changes, untracked files, a lock)."""

    path: str
    outcome: str
    why: str = ""


def prune_worktrees(state_dir, paths, now) -> list[Pruned]:
    """The worktrees ``paths`` name (absolute, or under the root as the page's ``tail``), each read again and removed when it
    still may go (``prune_one``), one by one; nothing else is touched, not a directory around one, not a branch."""
    root = worktree_root()
    real = Path(os.path.realpath(root))
    try:
        used = paths_in_use(real)
    except OSError:  # No /proc (macOS): the topic, its jobs and git's own check still hold.
        used = set()
    return [prune_one(state_dir, root, str(text), now, used) for text in dict.fromkeys(paths)]


def prune_one(state_dir, root, text, now, used) -> Pruned:
    """``text``'s worktree removed when ``prune_refusal`` finds nothing against it. A ``T<号>-<id8>/<仓库>/`` one is read again
    and removed under the lock core/repomap.py ``worktree_for`` holds while it takes that worktree up again; one whose lock
    is held now is skipped, not waited for: a topic is using it."""
    try:
        target = worktree_target(root, text)
    except ValueError as exc:
        return Pruned(text, SKIPPED, str(exc))
    rel = target.relative_to(Path(os.path.realpath(root)))
    held = contextlib.ExitStack()
    if len(rel.parts) == 2:
        try:
            held.enter_context(file_lock(target.parent / f".{target.name}.lock", operation=fcntl.LOCK_EX | fcntl.LOCK_NB))
        except BlockingIOError:
            return Pruned(text, SKIPPED, "有话题正在用它")
        except (OSError, ValueError) as exc:
            return Pruned(text, SKIPPED, f"拿不到它的锁（{type(exc).__name__}）")
    with held:
        why = prune_refusal(state_dir, rel, target, now, used)
        if why:
            return Pruned(text, SKIPPED, why)
        why = remove_worktree(target)
    return Pruned(text, KEPT, why) if why else Pruned(text, REMOVED)


def prune_refusal(state_dir, rel, target, now, used) -> str:
    """Why the worktree ``target`` (``rel``: its path under the root) may not go now, '' when it may: its topic by the id8 in
    its path has not ended over a day ago (``topic_ended``), a process of this user is in it or holds a file there (``used``:
    core/process.py ``paths_in_use`` of the root), a running job works in it, its topic has a background command running or
    a revisit pending."""
    if len(rel.parts) == 2:  # The layout T<号>-<id8>/<仓库>/ (``scan_worktrees``), else the old <仓库>-<时间>-<id8>.
        match = NEW_LAYOUT.fullmatch(rel.parts[0])
        id8 = match[2] if match else ""
    else:
        match = TOPIC_DIR.fullmatch(rel.parts[0])
        id8 = match[1] if match else ""
    if not id8:
        return "认不出是哪个话题的 worktree"
    try:
        topics = os.listdir(Path(state_dir) / "topics")
    except OSError as exc:
        return f"读不了话题目录（{type(exc).__name__}）"
    ended = topic_ended(state_dir, topics, id8, now)
    if ended.why:
        return ended.why
    # paths_in_use names the root's own entries: for T<号>-<id8>/<仓库>/ a process in any worktree of the topic keeps them all.
    if (target.parent if len(rel.parts) == 2 else target) in used:
        return "有进程正在这个目录里"
    try:
        running = running_job_records(Path(state_dir))
    except (OSError, ValueError) as exc:
        return f"读不了在跑的任务（{type(exc).__name__}）"
    inside = str(target) + os.sep
    if any((os.path.realpath(str(record["workdir"])) + os.sep).startswith(inside) for record in running
           if record.get("workdir")):
        return "有任务正在这个目录里跑"
    if any(item.state == bg.STATE_RUNNING and not item.seen and not item.stopped
           for item in bg.read_topic_record(state_dir, ended.topic).items):
        return "话题还有后台命令在跑"
    if revisits.read(state_dir, ended.topic).get("state") == "pending":
        return "话题约了到点回来看"
    return ""


def worktree_target(root, text):
    """The worktree directory ``text`` names under ``root`` (an absolute path, or the path under it that the page's ``tail`` is), as a
    Path; ValueError says why it is not one to remove: outside the root, deeper or shallower than a worktree is, a link, not a
    directory whose ``.git`` is a file."""
    real = Path(os.path.realpath(root))
    path = Path(text)
    if ".." in path.parts or not str(text).strip():
        raise ValueError("路径不在 worktree 目录下")
    if path.is_absolute():
        base = next((r for r in (root, real) if path == r or r in path.parents), None)
        if base is None:
            raise ValueError("路径不在 worktree 目录下")
        path = path.relative_to(base)
    if not 1 <= len(path.parts) <= 2:
        raise ValueError("路径不在 worktree 目录下")
    target = real / path
    if any((real / Path(*path.parts[:n])).is_symlink() for n in range(1, len(path.parts) + 1)):
        raise ValueError("路径是个链接，不删")
    if not is_worktree(target):
        raise ValueError("不是 git worktree（.git 不是文件），不删")
    return target


def remove_worktree(target) -> str:
    """``git worktree remove`` (no --force) of the worktree ``target``, run from its main repository, GIT_SECONDS at most; '' when it is
    gone, else why it was not removed (a worktree with changes, a locked one, a main repository that is not there)."""
    try:
        gitdir = Path((target / ".git").read_text(encoding="utf-8")[:500].partition("gitdir:")[2].strip())
    except (OSError, ValueError):
        return "读不出它的主仓库"
    if gitdir.parent.name != "worktrees" or gitdir.parent.parent.name != ".git" or not gitdir.parent.parent.parent.is_dir():
        return "找不到它的主仓库"
    main = gitdir.parent.parent.parent
    try:
        proc = subprocess.run(["git", "-C", str(main), "worktree", "remove", str(target)], capture_output=True, text=True,
                              timeout=GIT_SECONDS, check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return f"git 超过 {GIT_SECONDS} 秒没有答复"
    except OSError as exc:
        return f"git 没跑起来（{type(exc).__name__}）"
    if proc.returncode == 0:
        return ""
    detail = (proc.stderr or proc.stdout).strip().splitlines()
    text = detail[-1][:200] if detail else f"git 退出码 {proc.returncode}"
    return "有未提交的改动或被锁住，没删（" + text + "）" if "force" in text or "modified" in text or "untracked" in text or "locked" in text \
        else text
