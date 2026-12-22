"""返工与重跑 of the 每日健康巡检 (core/health_scan.py ``scan``, its ``repeats`` part): of the DAYS before, why the
群日报's project had work returned, and which test modules passed only when run again.

- ``rework``: the project's rework log (core/project_checklist.py ``rework_log``): how many returns, the TOP reasons with
  how often each (core/rework.py ``top_reasons``), how many named none (``missing``: lines from before the reason was
  asked for, never guessed at), and how many problems the owner named himself (``corrected``).
- ``flaky``: the modules a retry saved OFTEN times or more, each with its times and the topics of the batches it happened
  in. Two kinds of record say so with ``flaky``: a landing's results (scripts/land.py, ``covey-land/results/`` in each
  repository's git directory; every branch of one batch gets the same, which is one run) and an automatic release's
  ``result.json`` (``deploy-runs/*-autorelease/``). A module counts once a run, however many of its tests were retried.

The 日报 goes to a group: only reasons, counts, test modules and topic numbers leave here, no entry and none of the
owner's words. Nothing is written; what could not be read is said in ``notes``."""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from covey.core import paths, project_checklist, rework
from covey.core.delivery_pipeline import LAND
from covey.core.scan_io import Reads, epoch, read_json

DAYS = 7
TOP = 3
OFTEN = 5
RUN_DIR = re.compile(r"\d{8}-\d{6}-.*autorelease\Z")
# "ERROR: test_x (test_mod.Class.test_x)", "test_mod.Class.test_x" or a module that could not start, by its name alone.
MODULE = re.compile(r"(?<![A-Za-z0-9_])(test_[A-Za-z0-9_]+)\.[A-Z]")
ALONE = re.compile(r"(?:tests\.)?(test_[A-Za-z0-9_]+)\Z")
TOPIC = re.compile(r"(?<![A-Za-z0-9])topic[-/](T\d+)(?![A-Za-z0-9])")


def module_of(line) -> str:
    """The test module a ``flaky`` line names, '' for none."""
    text = str(line or "").strip()
    found = MODULE.search(text) or ALONE.match(text)
    return found[1] if found else ""


def _retried(raw, at, batch, since) -> tuple | None:
    """(when, the batch, its modules a retry saved) of one run's record; None when none was, or before ``since``."""
    lines = raw.get("flaky") if isinstance(raw.get("flaky"), list) else []
    modules = frozenset(filter(None, map(module_of, lines)))
    return (at, batch, modules) if modules and at is not None and at >= since else None


def landings(repo: Path, since: float, reads: Reads) -> list:
    """The landing runs of ``repo`` since ``since`` with a retry in them, one a batch."""
    folder = paths.main_checkout(repo) / ".git" / LAND / "results"
    try:
        found = [Path(entry.path) for entry in os.scandir(folder) if entry.name.endswith(".json")]
    except FileNotFoundError:  # A repository no branch was landed in.
        return []

    def one(path):
        if path.stat().st_mtime < since:
            return None
        raw = read_json(path) or {}
        names = raw.get("batch") if isinstance(raw.get("batch"), list) else [raw.get("name")]
        return _retried(raw, epoch(raw.get("at")), ",".join(sorted(map(str, names))), since)
    # A branch's result is written over when it is handed in again: the runs of one batch differ by their time alone, and
    # its branches' by seconds, so one batch of one set of retried modules is one run.
    return list({(batch, modules): (at, batch, modules) for at, batch, modules in reads.run(found, one)}.values())


def releases(home: Path, since: float, reads: Reads) -> list:
    """The automatic releases since ``since`` with a retry in them."""
    folder = home / "deploy-runs"
    try:
        names = [name for name in os.listdir(folder) if RUN_DIR.match(name)]
    except FileNotFoundError:
        return []

    def one(name):
        path = folder / name / "result.json"
        try:
            at = path.stat().st_mtime
        except FileNotFoundError:  # Still running, or stopped before it wrote one.
            return None
        if at < since:
            return None
        raw = read_json(path) or {}
        request = raw.get("request") if isinstance(raw.get("request"), dict) else {}
        return _retried(raw, at, str(request.get("batch") or ""), since)
    return reads.run(names, one)


def flaky_part(runs) -> list:
    """[{module, times, topics}] of the modules retried in OFTEN of ``runs`` or more, the most often first; a module's
    topics the newest first."""
    times, topics = Counter(), defaultdict(dict)
    for _, batch, modules in sorted(runs, key=lambda run: -run[0]):
        for module in modules:
            times[module] += 1
            topics[module].update(dict.fromkeys(TOPIC.findall(batch)))
    often = [(module, count) for module, count in times.items() if count >= OFTEN]
    return [{"module": module, "times": count, "topics": list(topics[module])}
            for module, count in sorted(often, key=lambda pair: (-pair[1], pair[0]))]


def rework_part(state_dir: Path, project_id: str, since: float) -> dict:
    rows = project_checklist.rework_log(state_dir, project_id, since)
    top, missing = rework.top_reasons(rows, TOP)
    return {"returns": sum(1 for row in rows if rework.is_return(row)), "missing": missing,
            "corrected": sum(1 for row in rows if row.source == rework.OWNER),
            "top": [{"reason": reason, "times": count} for reason, count in top]}


def part(state_dir: Path, project_id: str, home: Path | None, repos, now: float, reads: Reads) -> dict:
    since, notes, runs = now - DAYS * 86400, [], []
    reading = [(landings, Path(repo)) for repo in repos] + ([(releases, Path(home))] if home is not None else [])
    for read, place in reading:
        try:
            runs += read(place, since, reads)
        except OSError as exc:
            notes.append(f"合入或上线记录列不出（{type(exc).__name__}），重跑次数偏少")
    if reads.unread or reads.failed:
        notes.append(f"{reads.unread + reads.failed} 份合入或上线记录没读出来，重跑次数偏少")
    return {"days": DAYS, "rework": rework_part(state_dir, project_id, since), "flaky": flaky_part(runs), "notes": notes}
