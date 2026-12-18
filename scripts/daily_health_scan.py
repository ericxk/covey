#!/usr/bin/env python3
"""每日健康巡检: scan one machine's state directory read only (covey/core/health_scan.py) and print the daily briefing
built from it, as JSON.

    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR"                         # 近 24 小时，打印日报 JSON
    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR" --repo /absolute/covey --out /absolute/today.json
    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR" --hours 48 --scan-only  # 只要巡检结果
    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR" --attention-only --json # 只要人参与率，一行 JSON

The data home (the automatic release, the memory watchdog) is the folder the state directory sits in when it looks like
one (install.json, harnesses.json or bridge-services/ in it, two levels up at most), whatever COVEY_DATA_HOME says:
the scan may look at another machine's state directory. ``--data-home`` names it. The settings, the cooldown and
yesterday's briefing are read from ``<state>/daily-briefings/`` (``config.json``, ``cooldown.json``,
``<昨天的日期>.json``); nothing there or anywhere else is written but ``--out``. One line on stderr says what was found
and how long it took. Records stuck on a network disk are left after ``--seconds`` and counted as unread.
The scan carries 人参与率 (``attention``) among its parts, its reads under the same time limit, its notes in the
report's; ``--attention-only`` prints that part alone, under a time limit of its own (covey/core/attention_scan.py:
counts, shares and names of a known set, no id and no text), which another machine's probe reads; ``--json`` prints
any of them as one compact line. The briefing adds to this machine's 人参与率 the other machines' the 多机总览 probe
archived under the data home today, makes the proposals they call for and looks back on those approved
(covey/core/attention_briefing.py), reading the briefings of the days they were approved on. The scan counts the
Covey 自驱账 of the project config.json names (covey/core/self_drive.py), and the briefing takes in the day's UI 巡检,
``<state>/daily-briefings/ui-patrol/<今天的日期>.json`` when scripts/daily_ui_patrol.py wrote one (its hard defects on the
card, its first candidate among the features, the others in ``ui_candidates``).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from covey.core import attention_briefing, attention_scan, health_scan  # noqa: E402

HOME_MARKS = ("install.json", "harnesses.json", "bridge-services")  # core/paths.py data_home_for's marks.


def data_home_of(state_dir: Path) -> Path | None:
    """The data home ``state_dir`` sits in by its marks (core/paths.py data_home_for without COVEY_DATA_HOME, which
    names this machine's); None when no folder above it has one."""
    for folder in Path(state_dir).resolve().parents[:2]:
        if any(os.path.exists(folder / mark) for mark in HOME_MARKS):  # A mark it may not look at is not one.
            return folder
    return None


def write(path: Path, text: str) -> None:
    """``text`` into ``path`` whole or not at all (a temporary file beside it, renamed), readable by its owner alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def emit(found: dict, args) -> None:
    """``found`` as JSON (one line with ``--json``) into ``--out``, else on stdout."""
    text = json.dumps(found, ensure_ascii=False, **({"separators": (",", ":")} if args.json else {"indent": 2})) + "\n"
    if args.out:
        write(args.out, text)
    else:
        sys.stdout.write(text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", required=True, type=Path, help="the Bridge's state directory")
    parser.add_argument("--data-home", type=Path, help="its data home (default: the folder it sits in, by its marks)")
    parser.add_argument("--hours", type=float, default=health_scan.HOURS, help="how far back (default 24)")
    parser.add_argument("--repo", action="append", type=Path, default=[], help="a repository whose commits to sum up")
    parser.add_argument("--out", type=Path, help="write the JSON here instead of printing it")
    parser.add_argument("--scan-only", action="store_true", help="the scan alone, no briefing")
    parser.add_argument("--attention-only", action="store_true",
                        help="the share of tasks the owner stepped into alone (yesterday, last 7 days, 7 before)")
    parser.add_argument("--json", action="store_true", help="one compact line of JSON instead of indented JSON")
    parser.add_argument("--seconds", type=float, default=health_scan.READ_SECONDS, help="time limit of the record reads")
    parser.add_argument("--fixed-today", type=int, default=0, help="hard bugs already fixed without asking today")
    args = parser.parse_args(argv)
    if not args.state_dir.is_dir():
        parser.error(f"--state-dir {args.state_dir} is not a directory")
    if not math.isfinite(args.hours) or args.hours <= 0:
        parser.error("--hours must be a number above 0")
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be a number above 0")
    if args.fixed_today < 0:
        parser.error("--fixed-today must be 0 or more")

    now = time.time()
    started = time.monotonic()
    if args.attention_only:
        found = attention_scan.scan(args.state_dir, now, args.seconds)
        emit(found, args)
        windows, read = found["windows"], found["read"]
        print(f"daily health scan: attention {time.monotonic() - started:.1f}s turns={read['turns']} "
              f"({read['found_by']}) yesterday={windows['yesterday']['touched']}/{windows['yesterday']['active']} "
              f"last7={windows['last7']['touched']}/{windows['last7']['active']} notes={len(found['notes'])}",
              file=sys.stderr)
        return 0
    home = args.data_home or data_home_of(args.state_dir)
    places = health_scan.Places(state_dir=args.state_dir, data_home=home, repos=tuple(args.repo),
                                project_id=health_scan.project_of(args.state_dir))
    report = health_scan.scan(places, hours=args.hours, now=now, read_seconds=args.seconds)
    found = report
    if not args.scan_only:
        settings, notes = health_scan.load_settings(args.state_dir)
        ledger = health_scan.load_cooldown(args.state_dir / health_scan.BRIEFINGS / health_scan.COOLDOWN,
                                           settings["cooldown_days"])
        patrol, wrong = health_scan.ui_patrol(args.state_dir, health_scan.day_of(now))
        report["notes"] += notes + list(ledger.notes) + wrong
        found = health_scan.briefing(report, ledger, health_scan.previous_briefing(args.state_dir, now), now,
                                     args.fixed_today, settings,
                                     attention_briefing.read_fleet(home, health_scan.day_of(now)),
                                     health_scan.approval_briefings(args.state_dir, ledger, now), patrol)
    emit(found, args)
    jobs, log = report["jobs"], report["log"]
    print(f"daily health scan: {time.monotonic() - started:.1f}s jobs={jobs['seen']} ({jobs['found_by']}) "
          f"wrong={sum(jobs['wrong'].values())} log_errors={log['distinct']} "
          f"paused={report['auto_release']['paused']} notes={len(report['notes'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # A thread stuck on a network file must not keep the process.
