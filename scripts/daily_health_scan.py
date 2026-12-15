#!/usr/bin/env python3
"""每日健康巡检: scan one machine's state directory read only (covey/core/health_scan.py) and print the daily briefing
built from it, as JSON.

    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR"                         # 近 24 小时，打印日报 JSON
    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR" --repo /absolute/covey --out /absolute/today.json
    python3 -B scripts/daily_health_scan.py --state-dir "$STATE_DIR" --hours 48 --scan-only  # 只要巡检结果

The data home (the automatic release, the memory watchdog) is the one the state directory belongs to unless
``--data-home`` names it. The cooldown and yesterday's briefing are read from ``<state>/daily-briefings/``
(``cooldown.json``, ``<昨天的日期>.json``); nothing there or anywhere else is written but ``--out``. One line on stderr says
what was found and how long it took. Records stuck on a network disk are left after ``--seconds`` and counted as unread.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from covey.core import health_scan, paths  # noqa: E402


def write(path: Path, text: str) -> None:
    """``text`` into ``path`` whole or not at all (a temporary file beside it, renamed), readable by its owner alone."""
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temp, path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", required=True, type=Path, help="the Bridge's state directory")
    parser.add_argument("--data-home", type=Path, help="its data home (default: the one the state directory is in)")
    parser.add_argument("--hours", type=float, default=health_scan.HOURS, help="how far back (default 24)")
    parser.add_argument("--repo", action="append", type=Path, default=[], help="a repository whose commits to sum up")
    parser.add_argument("--out", type=Path, help="write the JSON here instead of printing it")
    parser.add_argument("--scan-only", action="store_true", help="the scan alone, no briefing")
    parser.add_argument("--seconds", type=float, default=health_scan.READ_SECONDS, help="time limit of the record reads")
    args = parser.parse_args(argv)
    if not args.state_dir.is_dir():
        parser.error(f"--state-dir {args.state_dir} is not a directory")
    if args.hours <= 0:
        parser.error("--hours must be above 0")

    now = time.time()
    home = args.data_home or paths.data_home_for(args.state_dir)
    started = time.monotonic()
    report = health_scan.scan(health_scan.Places(state_dir=args.state_dir, data_home=home, repos=tuple(args.repo)),
                              hours=args.hours, now=now, read_seconds=args.seconds)
    found = report
    if not args.scan_only:
        cooldown, notes = health_scan.load_cooldown(args.state_dir / health_scan.BRIEFINGS / health_scan.COOLDOWN)
        report["notes"] += notes
        found = health_scan.briefing(report, cooldown, health_scan.previous_briefing(args.state_dir, now), now)
    text = json.dumps(found, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        write(args.out, text)
    else:
        sys.stdout.write(text)
    jobs, log = report["jobs"], report["log"]
    print(f"daily health scan: {time.monotonic() - started:.1f}s jobs={jobs['seen']} ({jobs['found_by']}) "
          f"wrong={sum(jobs['wrong'].values())} log_errors={log.get('distinct', 0)} "
          f"paused={report['auto_release']['paused']} notes={len(report['notes'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # A thread stuck on a network file must not keep the process.
