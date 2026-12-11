"""A topic hears that another topic works in the same git repository.

At the start of an ordinary topic's turn ``note`` finds the repositories the topic is changing (``changing``: its workdir's
repository, found by ``repo_of``, and each ``mode`` write entry of its ``topic.json`` ``repos``, a worktree counting as its
main repository) and the other topics that write one of them now (core/occupancy.py ``snapshot``: a running or queued
task whose record changed within ``WINDOW``, by its workdir, its topic.json, or the ``covey repo use --write`` requests of
a turn not settled yet). With any it is one line naming them (T number and title, the repository and worktree, the first
files their branch changes), then the topic branches of the same repositories not merged yet whose topic is not running
(core/occupancy.py ``unmerged``), then, when this topic's own worktree changes a file one of them changes too, the files
and topics, and the rule for pushing, merging and deploying; without, ''. Never blocks for long (git is waited for
core/occupancy.py BRIDGE_WAIT seconds, the rest is read the next turn) and never fails a turn: a path that cannot be read
is no repository.

``duplicates`` is the butler's topic_start's 可能重复: the topics writing the new topic's repositories with a title like
its; a new topic that names no repository (it started in the home) is compared with every topic writing one now.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from covey.core import occupancy, topic_repos
from covey.core.butler import is_butler_topic
from covey.core.topics import load_topic, proxy_topic
from covey.core.topic_repos import of_topic, repo_of

LOGGER = logging.getLogger(__name__)

TTL, DEPTH = topic_repos.TTL, topic_repos.DEPTH  # Of repo_of (core/topic_repos.py since the overhaul's A0), as named here before.
_cache = topic_repos.cache  # The same dict: the tests clear it between cases.

WINDOW = occupancy.WINDOW
SHOWN = 3
SIMILAR = 0.3  # Of titles, in the same repository.
RULE = ("推送、合并、部署之前先 git fetch，落后就 rebase；rebase 之后只重跑本改动相关的测试，不为追主干重跑全量；"
        "只提交自己改的文件，推送前看 git diff origin/main...HEAD --stat。")


def changing(state_dir, topic_id, workdir, now=None) -> dict[str, tuple[str, str]]:
    """{repository: (name, worktree)} a topic is changing: its workdir's repository (name and worktree '') and each write
    repository of its topic.json (name, worktree as listed). {} for none; a topic.json that cannot be read adds nothing."""
    found = {}
    repo = repo_of(workdir, now)
    if repo:
        found[repo] = ("", "")
    try:
        entries = of_topic(load_topic(Path(state_dir), topic_id)) if topic_id else []
    except (OSError, ValueError):  # A hint: a topic.json that cannot be read adds nothing.
        entries = []
    for entry in entries:
        if entry.mode != "write":
            continue
        git = repo_of(entry.path, now)
        if git:
            found[git] = (entry.name, entry.worktree)
    return found


def _peers(topic_id, mine, snap) -> list:
    """The Write (core/occupancy.py) of each other topic changing one of ``mine``'s repositories, one a topic, newest
    first: the first of its writes that shares one."""
    found, seen = [], set()
    for write in snap.writes:
        if write.topic == topic_id or write.topic in seen or write.place not in mine:
            continue
        seen.add(write.topic)
        found.append(write)
    return found


def _name(write, mine) -> str:
    return write.name or mine.get(write.place, ("", ""))[0]


def others(state_dir, topic_id, workdir, now=None, *, detail=False) -> list[tuple]:
    """(``named``, title) of each other topic with a running or queued task in a repository this topic is changing
    (``changing``), newest first; with ``detail`` also the repository's name and the worktree ('' for unknown)."""
    mine = changing(state_dir, topic_id, workdir, now)
    if not mine:
        return []
    found = _peers(topic_id, mine, occupancy.snapshot(state_dir, now=now))
    if not detail:
        return [(write.named, write.title) for write in found]
    return [(write.named, write.title, _name(write, mine), write.worktree if write.name else "") for write in found]


def _grams(text):
    text = "".join(ch for ch in str(text).lower() if ch.isalnum())
    return {text[i:i + 2] for i in range(len(text) - 1)} or ({text} if text else set())


def similar(a, b) -> float:
    """How alike two titles are, 0 to 1: the share of their character pairs they have in common."""
    left, right = _grams(a), _grams(b)
    return len(left & right) / len(left | right) if left and right else 0.0


def duplicates(state_dir, topic_id, workdir, title, now=None) -> list[str]:
    """``named`` of the topics writing the new topic's repositories (``changing``) with a title like ``title``
    (SIMILAR); when it names none (a topic started in the home with no ``repos``), of every topic writing a repository
    now, said with the repository it writes. For the butler's topic_start to say 可能重复; [] for none and on any failure.
    It only says so, never refuses."""
    try:
        mine = changing(state_dir, topic_id, workdir, now)
        snap = occupancy.snapshot(state_dir, now=now)
        if mine:
            return [write.named for write in _peers(topic_id, mine, snap)
                    if similar(title, write.title) >= SIMILAR][:SHOWN]
        found, seen = [], set()
        for write in snap.writes:
            if write.topic == topic_id or write.topic in seen or similar(title, write.title) < SIMILAR:
                continue
            seen.add(write.topic)
            name = write.name or os.path.basename(write.path.rstrip("/"))
            found.append(write.named + (f"（在改 {name}）" if name else ""))
        return found[:SHOWN]
    except Exception as exc:  # noqa: BLE001 - a hint, never a failed topic_start
        LOGGER.warning("repo peers: duplicates of %s not read: %r", topic_id, exc)
        return []


def writing(state_dir, topic_id, workdir, now=None) -> list[tuple[str, str]]:
    """(``named``, ``T<号>《标题》（仓库）``) of each other topic writing a repository the new topic is changing
    (``others``), for the butler's topic_start to say 同仓在写 (``named`` as ``duplicates`` gives it, to leave those out);
    [] for none and on any failure. It only says so, never refuses."""
    try:
        return [(named, f"{named}（{name}）" if name else named)
                for named, _, name, _ in others(state_dir, topic_id, workdir, now, detail=True)]
    except Exception as exc:  # noqa: BLE001 - a hint, never a failed topic_start
        LOGGER.warning("repo peers: writers of %s not read: %r", topic_id, exc)
        return []


def mine_worktrees(state_dir, topic_id, mine) -> dict:
    """{worktree: base} of this topic's own worktrees of the repositories it is changing (its topic.json)."""
    try:
        entries = of_topic(load_topic(Path(state_dir), topic_id))
    except (OSError, ValueError):
        return {}
    return {entry.worktree: entry.base for entry in entries
            if entry.mode == "write" and entry.worktree and repo_of(entry.path) in mine
            and os.path.normpath(entry.worktree) != os.path.normpath(entry.path)}


def overlap_line(rows) -> str:
    """The loud part (撞文件) of a line: the topics of ``rows`` (core/occupancy.py Neighbour) changing a file this topic's
    own worktree changes too, and the files; '' when none does."""
    hits = [f"{row.write.label or row.write.named} 也改了 " + "、".join(row.overlap[:occupancy.FILES_SHOWN])
            + (f" 等 {len(row.overlap)} 个" if len(row.overlap) > occupancy.FILES_SHOWN else "") for row in rows if row.overlap]
    if not hits:
        return ""
    return ("【撞文件】你这边改的文件别的话题也在改：" + "；".join(hits)
            + "。先看它合进主干没有，改到同一处先和它对齐，别各改各的。")


def peer_words(row, mine) -> str:
    """``T<号>《标题》 也在改 <仓库>（worktree …；改了 a、b 等 7 个文件）`` of a running neighbour."""
    write, files = row.write, row.changed
    name = _name(write, mine)
    inner = [f"worktree {write.worktree}" if name and write.worktree else "",
             f"改了 {files.shown()}" if files and files.total else ""]
    inner = "；".join(part for part in inner if part)
    head = f"{write.named} 也在改 {name}" if name else write.named
    return head + (f"（{inner}）" if inner else "")


def line(state_dir, topic_id, mine, *, now=None, wait=None) -> str:
    """The words of ``note`` for a topic changing ``mine`` (``changing``), '' when no one else writes them; git is
    waited for ``wait`` seconds (core/occupancy.py BRIDGE_WAIT unless given)."""
    wait = occupancy.BRIDGE_WAIT if wait is None else wait
    places = {place: (name or os.path.basename(occupancy.repo_path_of(place)), occupancy.repo_path_of(place))
              for place, (name, _) in mine.items()}
    rows, _ = occupancy.neighbours(state_dir, places, mine=topic_id, own=mine_worktrees(state_dir, topic_id, mine),
                                   now=now, wait=wait)
    peers = [row for row in rows if row.write.status != occupancy.UNMERGED]
    behind = [row for row in rows if row.write.status == occupancy.UNMERGED]
    if not rows:
        return ""
    parts = []
    if peers:
        more = f"等 {len(peers)} 个话题" if len(peers) > SHOWN else ""
        shown = [peer_words(row, mine) for row in peers[:SHOWN]]
        named = any(_name(row.write, mine) for row in peers[:SHOWN])
        parts.append("同一个仓库里还有话题在做：" + ("；" if named else "、").join(shown) + more + "。")
    if behind:
        parts.append("同仓还没合进主干的分支：" + "、".join(
            f"{row.write.label}（改了 {row.changed.shown()}）" for row in behind) + "。")
    return "".join(parts) + overlap_line(rows) + RULE


def note(ctx, job, now=None) -> str:
    """The turn's line about the topics working in the same repository, '' for none; an ordinary topic's own turn, not a
    device's, a 代答 topic's or the butler's."""
    try:
        topic = job.topic_id or ctx.topic_id
        if (not topic or ctx.device or proxy_topic(ctx) or is_butler_topic(topic, job.chat_id)
                or getattr(job, "read_only", False)):
            return ""
        mine = changing(ctx.state_dir, topic, ctx.workdir, now)
        return line(ctx.state_dir, topic, mine, now=now) if mine else ""
    except Exception as exc:  # noqa: BLE001 - a hint, never a failed turn
        LOGGER.warning("repo peers: the turn's line not made: %r", exc)
        return ""
