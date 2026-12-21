"""Topic worktrees under core/workspaces.py ``worktree_root()``: which there are, which may go, and removing one.

One rule for both places that offer them for cleaning: the 网页「常用路径」 (app/web/web_settings.py, data contract v43 ``repos``'s
``worktrees`` and ``worktrees_prune``) and the evening digest's 话题 worktree (app/panels/digest.py ``worktrees_view``, 清掉).

- What there are (``scan_worktrees``): two levels of the root at most, the layout ``T<号>-<id8>/<仓库>/`` and the old
  ``<仓库>-<时间>-<id8>``; a directory is a worktree when it is no link and its ``.git`` is a file (``is_worktree``). No git, no
  deeper, at most WORKTREE_SCAN. The scan and the branch reads run in a thread of their own (``Scan``), one per root at a time:
  a page asked for while one runs waits for that one, it does not start a second; a network disk that hangs leaves one thread,
  not one per page. ``worktrees_page`` waits WORKTREE_SECONDS for it. Only a scan that read everything is kept and shown: one not
  done by then, one a read error stopped (``failed``: a directory or a ``.git`` that cannot be read) or one whose thread could
  not start gives the last complete scan marked ``stale``, or before any ``reading`` (or ``failed``), never a partial or empty
  list that reads as a full one. Removals are counted per root (``removals``, the page's prune and 清掉 alike): a scan that
  began before one is read again, a page made while one happened is made again (or, removals going on, offers nothing and
  says ``reading``), and the last complete scan drops what was removed.
- Which may go (``topic_ended``): the worktree's topic, by the id8 in its path, has every job ended and the last more than
  PRUNABLE_AFTER ago; one that cannot be told is not offered.
- Removing one (``prune_worktrees``, the one entry of the page and of 清掉): each path under the lock core/repomap.py
  ``worktree_for`` makes or takes up that worktree under (``worktree_lock``, in its repository's git directory, either layout;
  one held now is skipped, not waited for), then read again under it: still that worktree, its topic as above, no running job with its workdir in it, no
  background command or pending revisit of its topic (``prune_refusal``), no process in it (core/process.py
  ``paths_in_use_report`` read for it now, not once a batch; a process table that cannot be read keeps it, processes whose open
  files cannot be read are said in the receipt). What it has checked out (branch, commit) is noted beside its lock
  (``note_checkout``; one that cannot be noted stays), so core/repomap.py makes it again on that branch; one a rebuild left
  half done (core/repomap.py ``unfinished_rebuild``: that note still there, its commit not in it) is neither offered nor
  removed, so a second cleaning does not write over the note. Only a worktree
  directory under the root, no link; ``git worktree remove`` without --force from its main repository (one with changes,
  untracked files or a lock stays), its branch untouched.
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

from covey.core import bg, revisits, state_adapter, topic_repos
from covey.core.file_lock import file_lock, runtime_locks_enabled
from covey.core.jobs import running_job_records, topic_job_records
from covey.core.process import paths_in_use_report
from covey.core.repomap import unfinished_rebuild, worktree_lock, worktree_note
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.statuses import ENDED
from covey.core.topics import topic_files
from covey.core.workspaces import worktree_root

PRUNE_MAX = 50  # The most worktrees offered for cleaning (core/web_sync.py's check of worktrees_prune's payload is the same).
WORKTREE_SCAN = 200  # The most worktree directories counted (two levels of worktree_root(), no deeper).
WORKTREE_SECONDS = 4.0  # How long a page waits for the scan: past it, the last complete scan (``stale``) or ``reading``.
PRUNABLE_AFTER = 86400  # A worktree is offered for cleaning once its topic ended this long ago.
GIT_SECONDS = 20  # ``git worktree remove``'s time.
NEW_LAYOUT, TOPIC_DIR = re.compile(r"T(\d+)-([0-9a-f]{8})"), re.compile(r"(?:.*-)?([0-9a-f]{8})")
REMOVED, KEPT, SKIPPED = "removed", "kept", "skipped"  # ``Pruned.outcome``.
UNFINISHED = frozenset({"stale", "reading", "failed"})  # The marks of a page that is not a scan just done (``worktrees_page``).


def worktree_branch(path) -> str:
    """The branch a worktree has checked out, from its ``.git`` file and the HEAD that names: two small reads, no git; '' for
    none (a detached HEAD, a file gone meanwhile). OSError when one cannot be read: a scan that cannot tell the branch fails,
    it does not show the worktree on none."""
    try:
        text = (path / ".git").read_text(encoding="utf-8")[:500]
        if not text.startswith("gitdir:"):
            return ""
        head = (Path(text[len("gitdir:"):].strip()) / "HEAD").read_text(encoding="utf-8")[:300]
    except (FileNotFoundError, ValueError):
        return ""
    return head[len("ref: refs/heads/"):].strip() if head.startswith("ref: refs/heads/") else ""


def is_worktree(path) -> bool:
    """Whether ``path`` is a git worktree's directory: a real directory (no link) whose ``.git`` is a file. OSError when that
    cannot be read (not one that is not there)."""
    return path.is_dir() and not path.is_symlink() and (path / ".git").is_file() and not (path / ".git").is_symlink()


def scan_worktrees(root, found) -> None:
    """The worktrees under ``root``, two levels at most (the new layout ``T<号>-<id8>/<仓库>/``, the old ``<仓库>-<时间>-<id8>``), appended
    to ``found`` as {rel (the path under root), repo, topic8, number}: no deeper, no git, at most WORKTREE_SCAN. A root that is
    not there has none; any other read that fails raises OSError (a directory gone meanwhile is skipped), so a scan cut short
    is never taken for a whole one."""
    try:
        top = sorted(os.scandir(root), key=lambda entry: entry.name)
    except FileNotFoundError:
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
        except (FileNotFoundError, NotADirectoryError):
            continue  # Removed since the root was read.
        for entry in second:
            if len(found) >= WORKTREE_SCAN:
                return
            if is_dir_here(entry) and is_worktree(Path(entry.path)):
                found.append({"rel": f"{first.name}/{entry.name}", "repo": entry.name, "topic8": match[2],
                              "number": int(match[1]), "path": Path(entry.path)})


def is_dir_here(entry) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except FileNotFoundError:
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
    """One scan of a worktree root in a thread of its own (``worktrees_page``): ``scan_worktrees``, each one's branch
    (``worktree_branch``) and whether a rebuild left it half done (``unfinished``: core/repomap.py ``unfinished_rebuild``, git
    only for one with a note), so a page given an older scan reads nothing on that disk. ``done`` once it read everything, ``error``
    when a read failed; ``removals`` is the root's (``removals``) when it began. The scan running is SCANS', the last complete
    one LAST_SCAN's (one that began before a removal is not kept), both under SCANS_LOCK; SCANS_DONE counts those kept."""

    def __init__(self, root) -> None:
        # Made under SCANS_LOCK (``start_scan``).
        self.root, self.found, self.done, self.error, self.removals = root, [], False, "", REMOVALS.get(str(root), 0)
        self.worker = threading.Thread(target=self.run, name="worktree-scan", daemon=True)

    def run(self) -> None:
        global SCANS_DONE
        try:
            scan_worktrees(self.root, self.found)
            for each in self.found:
                each["branch"] = worktree_branch(each["path"])
                git_dir = topic_repos.worktree_repo(each["path"])
                each["unfinished"] = bool(git_dir and unfinished_rebuild(each["path"], git_dir))
            self.done = True
        except OSError as exc:
            self.error = f"读不了 worktree 目录（{type(exc).__name__}）"
        finally:  # The next page starts a new scan, even after this one failed.
            with SCANS_LOCK:
                if SCANS.get(str(self.root)) is self:
                    del SCANS[str(self.root)]
                if self.done and self.removals == REMOVALS.get(str(self.root), 0):
                    LAST_SCAN[str(self.root)] = (time.time(), self.found)
                    SCANS_DONE += 1


SCANS_LOCK = threading.Lock()
SCANS: dict[str, Scan] = {}  # root -> its scan running now: at most one a root.
LAST_SCAN: dict[str, tuple[float, list]] = {}  # root -> (when, what) of its last complete scan.
SCANS_DONE = 0  # Complete scans kept so far: app/web/web_settings.py pushes the one a page waited for (``scans_done``).
# root -> worktrees removed under it so far, by the page's prune or the digest's 清掉 alike (``prune_one``): a scan or a page
# read before one is out of date (``Scan``, ``worktrees_page``, app/web/web_settings.py ``keep_scan``).
REMOVALS: dict[str, int] = {}


def scans_done() -> int:
    """How many complete scans were kept so far (SCANS_DONE)."""
    return SCANS_DONE


def removals(root=None) -> int:
    """How many worktrees were removed under ``root`` (``worktree_root()`` unless said) so far (REMOVALS)."""
    with SCANS_LOCK:
        return REMOVALS.get(str(worktree_root() if root is None else root), 0)


def start_scan(root) -> Scan | None:
    """The scan of ``root`` running now, else one started; None when its thread cannot start (nothing is left registered, so
    the next page tries again)."""
    with SCANS_LOCK:  # Registered before its thread can end and take itself out.
        scan = SCANS.get(str(root))
        if scan is None:
            scan = Scan(root)
            try:
                scan.worker.start()
            except RuntimeError:
                return None
            SCANS[str(root)] = scan
    return scan


def worktrees_page(state_dir, now) -> dict:
    """``worktrees`` of the repos page: {total, prunable: [{repo, branch, tail, topic_number?, ended_at?}]}: the worktrees under
    core/workspaces.py ``worktree_root()`` (``Scan``: the one running, else a new one; WORKTREE_SECONDS at most, a scan that
    began before a removal read again within them), those whose topic ended over a day ago offered for cleaning
    (``topic_ended``; one that cannot be told is not, nor one a rebuild left half done), PRUNE_MAX at most. Any other: the last complete scan with ``stale`` and
    ``scanned_at`` (and ``failed``, why, when a read failed or the thread did not start), or before any {total 0, prunable [],
    ``reading`` or ``failed``}. A worktree removed while the page was made is not on it: it is made again from the last
    complete scan, which no longer lists it, three times at most; past them nothing is offered ({total, prunable [],
    ``reading``}: the next page reads again). ``tail`` is the path under that root, which ``prune_worktrees`` takes as it is."""
    root = worktree_root()
    deadline = time.monotonic() + WORKTREE_SECONDS
    for _ in range(2):
        scan = start_scan(root)
        if scan is None:
            break
        scan.worker.join(max(0.0, deadline - time.monotonic()))
        if not scan.done or scan.removals == removals(root):
            break
    if scan is not None and scan.done and scan.removals == removals(root):
        found, marks, version = scan.found, {}, scan.removals
    else:
        failed = "扫描没能开始" if scan is None else scan.error
        with SCANS_LOCK:
            last, version = LAST_SCAN.get(str(root)), REMOVALS.get(str(root), 0)
        if last is None:
            return {"total": 0, "prunable": [], **({"failed": failed} if failed else {"reading": True})}
        found, marks = last[1], {"stale": True, "scanned_at": last[0], **({"failed": failed} if failed else {})}
    for _ in range(3):  # Removals while it was made are few: a page per click of 清掉 at most.
        page = {"total": len(found), "prunable": prunable_of(state_dir, found, now), **marks}
        with SCANS_LOCK:
            if REMOVALS.get(str(root), 0) == version:
                return page
            version, found = REMOVALS.get(str(root), 0), LAST_SCAN.get(str(root), (0, []))[1]
    return {"total": len(found), "prunable": [], "reading": True}  # Still removing: nothing offered, read again soon.


def prunable_of(state_dir, found, now) -> list:
    """Those of the worktrees ``found`` whose topic ended over a day ago (``topic_ended``), as ``worktrees_page`` lists them;
    not one a rebuild left half done (``Scan``'s ``unfinished``: cleaning it would be skipped)."""
    topics = []
    if found:
        try:
            topics = ([p.parent.name for p in topic_files(state_dir)]
                      if state_adapter.is_db_mode(state_dir) else os.listdir(Path(state_dir) / "topics"))
        except OSError:
            topics = []
    prunable = []
    for each in found:
        ended = topic_ended(state_dir, topics, each["topic8"], now)
        if ended.why or each["unfinished"]:
            continue
        number = each["number"] or ended.number
        prunable.append({"repo": each["repo"], "branch": each["branch"], "tail": each["rel"],
                         **({"topic_number": number} if number else {}), "ended_at": ended.at})
        if len(prunable) >= PRUNE_MAX:
            break
    return prunable


@dataclasses.dataclass(frozen=True)
class Pruned:
    """What ``prune_worktrees`` did with one path (``path`` as it was asked): REMOVED (``why``: what could not be looked at, when
    something); SKIPPED, not a worktree to remove or not one that may go now (``why``); KEPT, git would not remove it (``why``:
    changes, untracked files, a lock)."""

    path: str
    outcome: str
    why: str = ""


def prune_worktrees(state_dir, paths, now) -> list[Pruned]:
    """The worktrees ``paths`` name (absolute, or under the root as the page's ``tail``), each read again and removed when it
    still may go (``prune_one``), one by one; nothing else is touched, not a directory around one, not a branch."""
    root = worktree_root()
    return [prune_one(state_dir, root, str(text), now) for text in dict.fromkeys(paths)]


def prune_one(state_dir, root, text, now) -> Pruned:
    """``text``'s worktree removed when nothing is against it, read under its lock (core/repomap.py ``worktree_lock``, in its
    repository's git directory: the one ``worktree_for`` makes or takes it up under, for either layout; one held now is
    skipped, not waited for, a topic is using it): the path still that worktree (``worktree_target``), ``prune_refusal``, then
    no process in it now (``paths_in_use_report`` of its directory; one that cannot be told keeps it), then no note of an
    earlier cleaning whose commit it lacks (core/repomap.py ``unfinished_rebuild``: a rebuild left half done keeps that note
    and stays, saying the branch and commit noted), then what it has checked out noted (``note_checkout``: one that cannot be
    noted stays)."""
    try:
        target = worktree_target(root, text)
    except ValueError as exc:
        return Pruned(text, SKIPPED, str(exc))
    git_dir = topic_repos.worktree_repo(target)
    if not git_dir:
        return Pruned(text, SKIPPED, "找不到它的主仓库")
    lock, held = worktree_lock(target, git_dir), contextlib.ExitStack()
    try:
        if not runtime_locks_enabled():  # Without COVEY_LOCK_ROOT the file is made in its directory, as worktree_for's.
            lock.parent.mkdir(exist_ok=True)
        held.enter_context(file_lock(lock, operation=fcntl.LOCK_EX | fcntl.LOCK_NB))
    except BlockingIOError:
        return Pruned(text, SKIPPED, "有话题正在用它")
    except (OSError, ValueError) as exc:
        return Pruned(text, SKIPPED, f"拿不到它的锁（{type(exc).__name__}）")
    unseen = 0
    with held:
        try:
            if worktree_target(root, text) != target:
                return Pruned(text, SKIPPED, "路径指向的目录变了")
        except ValueError as exc:  # Gone or changed while the lock was taken.
            return Pruned(text, SKIPPED, str(exc))
        rel = target.relative_to(Path(os.path.realpath(root)))
        why = prune_refusal(state_dir, rel, target, now)
        if not why:
            try:
                used, unseen = paths_in_use_report(target.parent)
            except OSError as exc:
                why = f"读不了进程表（{type(exc).__name__}），确认不了没有进程在用"
            else:
                why = "有进程正在这个目录里" if target in used else ""
        if why:
            return Pruned(text, SKIPPED, why)
        note = worktree_note(target, git_dir)
        why = unfinished_rebuild(target, git_dir) or note_checkout(target, note, now)
        if why:
            return Pruned(text, SKIPPED, why + "，没删")
        why = remove_worktree(target)
        if why:
            with contextlib.suppress(OSError):  # It stays: the note would say what it had.
                note.unlink()
    if why:
        return Pruned(text, KEPT, why)
    with SCANS_LOCK:  # A scan begun before is not kept; the last complete one no longer lists it.
        REMOVALS[str(root)] = REMOVALS.get(str(root), 0) + 1
        last = LAST_SCAN.get(str(root))
        if last is not None:
            LAST_SCAN[str(root)] = (last[0], [each for each in last[1] if each["rel"] != rel.as_posix()])
    return Pruned(text, REMOVED, f"有 {unseen} 个进程的打开文件读不了，只看了它们的当前目录" if unseen else "")


def prune_refusal(state_dir, rel, target, now) -> str:
    """Why the worktree ``target`` (``rel``: its path under the root) may not go now, '' when it may: its topic by the id8 in
    its path has not ended over a day ago (``topic_ended``), a running job works in it, its topic has a background command
    running or a revisit pending."""
    if len(rel.parts) == 2:  # The layout T<号>-<id8>/<仓库>/ (``scan_worktrees``), else the old <仓库>-<时间>-<id8>.
        match = NEW_LAYOUT.fullmatch(rel.parts[0])
        id8 = match[2] if match else ""
    else:
        match = TOPIC_DIR.fullmatch(rel.parts[0])
        id8 = match[1] if match else ""
    if not id8:
        return "认不出是哪个话题的 worktree"
    try:
        topics = ([p.parent.name for p in topic_files(state_dir)]
                  if state_adapter.is_db_mode(state_dir) else os.listdir(Path(state_dir) / "topics"))
    except OSError as exc:
        return f"读不了话题目录（{type(exc).__name__}）"
    ended = topic_ended(state_dir, topics, id8, now)
    if ended.why:
        return ended.why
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
    try:
        if any((real / Path(*path.parts[:n])).is_symlink() for n in range(1, len(path.parts) + 1)):
            raise ValueError("路径是个链接，不删")
        if not is_worktree(target):
            raise ValueError("不是 git worktree（.git 不是文件），不删")
    except OSError as exc:
        raise ValueError(f"读不了这个目录（{type(exc).__name__}）") from None
    return target


def note_checkout(target, note, now) -> str:
    """``note`` (core/repomap.py ``worktree_note``) of what the worktree ``target`` has checked out, {branch ('' for none),
    head, at}, written before it is removed: made again, it is on that branch, or from main only when that commit is in it.
    '' when noted, else why not (it is then not removed)."""
    try:
        proc = subprocess.run(["git", "-C", str(target), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True, text=True,
                              timeout=GIT_SECONDS, check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if proc.returncode != 0 or not proc.stdout.strip():
            return "读不出它当前的提交"
        note.parent.mkdir(exist_ok=True)
        write_json(note, {"branch": worktree_branch(target), "head": proc.stdout.strip(), "at": now})
    except subprocess.TimeoutExpired:
        return f"git 超过 {GIT_SECONDS} 秒没有答复"
    except OSError as exc:
        return f"记不下它清理前的分支和提交（{type(exc).__name__}）"
    return ""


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
