#!/usr/bin/env python3
"""Where the time of the live flows goes, from the Bridge's millisecond timing lines and web sync logs.

    python3 -B scripts/bridge_timing.py --state "$STATE_DIR" --since 19:30 [--until 20:00] [--json]
    python3 -B scripts/bridge_timing.py bridge.log runs/<任务>/runner.log ...
    python3 -B scripts/bridge_timing.py --compare before.json after.json [--json]

Reads ``bridge.log`` (and its rotated copies) and every ``runs/*/runner.log`` under the state
directory, or the files given, and prints:

- one row per kind of flow (a new message's launch card, a follow-up's queued card, each kind
  of click, a job's hand-off, a runner's start): how many, then p50/max of Feishu's delivery
  delay (the event's own time to the consumer reading it), the Bridge's total, the Feishu API
  time inside it and the Bridge's local time (total minus API);
- each flow's phases: p50/max of each step (a phase's end minus the one before);
- clicks the Bridge forwarded to a task runner, joined by event: until the runner took the
  click, and until its first card write;
- 开始任务 joined to its job's hand-off and runner start: until the runner was spawned and
  until it made its first Feishu call;
- the Feishu calls by operation: p50/max wall time, the lark-cli process's (or SDK
  request's) own, Feishu's own from its Server-Timing header (``inner``: its service;
  ``origin``: its CDN edge's wait on that service; SDK requests only) and the body's bytes;
- when web workbench log lines are present: ``web op`` breakdowns (wait/queue/run/push/ack/touch
  in p50/p90/max ms) and ``web sync`` pace/reread/stuck/failed/waits health counts;
- ``--compare BEFORE AFTER`` prints a side-by-side comparison table (unified ms units) for two
  ``bridge_timing.py --json`` or ``page_e2e.py`` JSON reports.

The line formats are in covey/core/timing.py and covey/app/web/web_sync.py; docs/troubleshooting.md
慢在哪里 has an example. ``--since``/``--until`` take HH:MM (on the newest log line's day) or an ISO
time. Only the timing and web-sync metric fields are read: never message text.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

PREFIX = re.compile(r"^\[(?P<ts>[^\]]+)\] (?P<rest>.*)$")
_SPLIT_TS_RE = re.compile(r"(?<!^)(?=\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
_UNIT_TO_MS = {"ns": 1e-6, "us": 1e-3, "µs": 1e-3, "ms": 1.0, "s": 1000.0}
WEB_SYNC_PACE_RE = re.compile(
    r"^web sync (?P<label>\S+) steps=(?P<steps>\d+) p50=(?P<p50>\d+)ms p90=(?P<p90>\d+)ms max=(?P<max>\d+)ms$"
)
WEB_SYNC_STUCK_RE = re.compile(r"^web sync (?P<label>\S+) stuck:")
WEB_SYNC_FAILED_RE = re.compile(r"^web sync (?P<label>\S+) failed \((?P<count>\d+)\):")
WEB_SYNC_WAITS_RE = re.compile(r"^web sync (?P<label>\S+) waits:")
WEB_SYNC_REREAD_RE = re.compile(
    r"^web sync reread topic \S+: read again in (?P<ms>\d+) ms, (?P<items>\d+) items sent"
)
WEB_OP_PREFIX = "web op "
MS_VALUE_RE = re.compile(r"^(?P<num>-?\d+(?:\.\d+)?)ms$")


def parse_ms(text: str) -> float | None:
    match = MS_VALUE_RE.match(text.strip())
    return float(match["num"]) if match else None


def parse_web_line(line: str):
    """(time, kind, fields) of a web_sync / web_op metric line; None for any other line."""
    match = PREFIX.match(line.rstrip("\n"))
    if not match:
        return None
    rest = match["rest"]
    try:
        at = dt.datetime.fromisoformat(match["ts"])
    except ValueError:
        return None
    if rest.startswith(WEB_OP_PREFIX):
        parts = rest[len(WEB_OP_PREFIX):].split()
        if len(parts) < 2 or not parts[1].startswith("seq="):
            return None
        op_kind = parts[0]
        raw = parse_fields(" ".join(parts[1:]))
        seq_str = raw.get("seq", "")
        if not seq_str.isdigit():
            return None
        fields: dict = {"kind": op_kind, "seq": int(seq_str)}
        for key in ("wait", "queue", "run", "push", "ack", "touch", "follow_up", "next"):
            if key in raw:
                val = parse_ms(raw[key])
                if val is not None:
                    fields[key + "_ms"] = val
        if "items" in raw and raw["items"].isdigit():
            fields["items"] = int(raw["items"])
        if "touch_ms" in fields:
            return at, "web_op_touch", fields
        if "follow_up_ms" in fields:
            return at, "web_op_follow_up", fields
        if "run_ms" in fields:
            return at, "web_op", fields
        return None
    if not rest.startswith("web sync "):
        return None
    pace = WEB_SYNC_PACE_RE.match(rest)
    if pace:
        return at, "web_sync_pace", {
            "label": pace["label"],
            "steps": int(pace["steps"]),
            "p50_ms": float(pace["p50"]),
            "p90_ms": float(pace["p90"]),
            "max_ms": float(pace["max"]),
        }
    reread = WEB_SYNC_REREAD_RE.match(rest)
    if reread:
        return at, "web_sync_reread", {"ms": float(reread["ms"]), "items": int(reread["items"])}
    stuck = WEB_SYNC_STUCK_RE.match(rest)
    if stuck:
        return at, "web_sync_stuck", {"label": stuck["label"]}
    failed = WEB_SYNC_FAILED_RE.match(rest)
    if failed:
        return at, "web_sync_failed", {"label": failed["label"], "count": int(failed["count"])}
    waits = WEB_SYNC_WAITS_RE.match(rest)
    if waits:
        return at, "web_sync_waits", {"label": waits["label"]}
    return None


def parse_fields(text: str) -> dict:
    return dict(item.split("=", 1) for item in text.split() if "=" in item)


def parse_line(line: str):
    """(time, kind, fields) of a timing line; None for any other line."""
    match = PREFIX.match(line.rstrip("\n"))
    if not match:
        return None
    rest = match["rest"]
    for kind in ("timing ", "feishu call ", "feishu calls "):
        if rest.startswith(kind):
            break
    else:
        return None
    try:
        at = dt.datetime.fromisoformat(match["ts"])
    except ValueError:
        return None
    fields = parse_fields(rest[len(kind):])
    if kind == "timing ":
        phases, seen = [], defaultdict(int)
        for item in filter(None, fields.get("phases", "").split(",")):
            name, _, ms = item.rpartition(":")
            seen[name] += 1
            if name and ms.lstrip("-").isdigit():
                phases.append((name if seen[name] == 1 else f"{name}#{seen[name]}", int(ms)))
        fields["phases"] = phases
    return at, kind.strip(), fields


def number(fields, key):
    value = fields.get(key, "")
    return int(value) if value.lstrip("-").isdigit() else None


def feishu_delay(fields):
    """``feishu_ms``. Before S33 a click's microsecond timestamp was read as milliseconds
    (``feishu_ms=-1791226253978466``); its stamp is ``t0`` minus that, so the delay still reads off."""
    value, t0 = number(fields, "feishu_ms"), number(fields, "t0")
    if value is None or value > -10 ** 11 or not t0:
        return value
    stamp = t0 - value
    while stamp >= 10 ** 14:
        stamp /= 1000
    return round(t0 - stamp)


def _dedup_paths(candidates: list[Path]) -> list[Path]:
    seen: set[tuple[int, int]] = set()
    unique: list[Path] = []
    for path in candidates:
        try:
            st = path.stat()
        except OSError:
            continue
        ident = (st.st_dev, st.st_ino)
        if ident in seen:
            continue
        seen.add(ident)
        unique.append(path)
    return unique


def _runner_log_for(run_dir: Path) -> Path | None:
    runner_json = run_dir / "runner.json"
    if runner_json.is_file():
        try:
            info = json.loads(runner_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = None
        if isinstance(info, dict):
            raw = str(info.get("log_path") or "").strip()
            if raw:
                candidate = Path(raw)
                if candidate.exists():
                    return candidate
    legacy = run_dir / "runner.log"
    return legacy if legacy.exists() else None


def log_files(state: Path) -> list:
    """Oldest first: rotated bridge.log.* and bridge.log (host-local and legacy, inode-deduped), then each runner log."""
    bridge_dirs = [state]
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    try:
        from covey.core import local_paths
        local_dir = local_paths.bridge_logs_dir(state, probe_write=False)
        if local_dir != state:
            bridge_dirs = [local_dir, state]
    except (ImportError, OSError):
        pass

    rotated_raw: list[tuple[int, Path]] = []
    mains_raw: list[Path] = []
    for folder in bridge_dirs:
        if not folder.is_dir():
            continue
        for item in folder.glob("bridge.log.*"):
            suffix = item.name[len("bridge.log."):]
            if suffix.isdigit():
                rotated_raw.append((int(suffix), item))
        main_log = folder / "bridge.log"
        if main_log.exists():
            mains_raw.append(main_log)
    rotated_raw.sort(key=lambda pair: (-pair[0], str(pair[1])))
    bridge_logs = _dedup_paths([path for _, path in rotated_raw] + mains_raw)

    runner_raw: list[Path] = []
    runs_dir = state / "runs"
    if runs_dir.is_dir():
        for run_dir in sorted(runs_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            found = _runner_log_for(run_dir)
            if found is not None:
                runner_raw.append(found)
    return bridge_logs + _dedup_paths(runner_raw)


def _split_log_lines(raw_line: str) -> list[str]:
    """Split lines glued together by concurrent stdout writes on ``[YYYY-MM-DDTHH:MM:SS`` boundaries."""
    text = raw_line.rstrip("\r\n")
    if not text:
        return []
    return _SPLIT_TS_RE.split(text)


def read(paths) -> list:
    """(time, kind, fields, side) of every timing line; side is 'runner' for runner logs (``runner.log`` or ``runs/<key>.log``)."""
    rows = []
    for path in paths:
        name = Path(path).name
        side = "bridge" if (name == "bridge.log" or re.fullmatch(r"bridge\.log\.\d+", name)) else "runner"
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    for piece in _split_log_lines(raw_line):
                        parsed = parse_line(piece)
                        if parsed:
                            rows.append((*parsed, side))
        except OSError as exc:
            print(f"skipped {path}: {type(exc).__name__}", file=sys.stderr)
    return rows


def read_web(paths, warn: bool = True) -> list:
    """(time, kind, fields) of every web_sync / web_op metric line across ``paths``."""
    rows = []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    for piece in _split_log_lines(raw_line):
                        parsed = parse_web_line(piece)
                        if parsed:
                            rows.append(parsed)
        except OSError as exc:
            if warn:
                print(f"skipped {path}: {type(exc).__name__}", file=sys.stderr)
    return rows


def percentiles(values) -> dict | None:
    """Sorted distribution summary ``{n, p50, p90, p99, max}`` using lower-rank index ``int((n - 1) * share)``, or None."""
    clean = sorted(float(v) for v in values if v is not None)
    if not clean:
        return None

    def _pick(share: float) -> float:
        idx = min(len(clean) - 1, int((len(clean) - 1) * share)) if share < 1.0 else len(clean) - 1
        return round(clean[idx], 3)

    return {
        "n": len(clean),
        "p50": _pick(0.50),
        "p90": _pick(0.90),
        "p99": _pick(0.99),
        "max": round(clean[-1], 3),
    }


def stats_p90(values) -> str:
    summary = percentiles(values)
    if summary is None:
        return "-"
    return f"{summary['p50']:.0f}/{summary['p90']:.0f}/{summary['max']:.0f}"


def web_summary(web_rows) -> dict:
    """Aggregate parsed web_op and web_sync rows into a structured JSON-ready dict."""
    op_groups = defaultdict(lambda: defaultdict(list))
    pace_groups = defaultdict(lambda: {"steps": 0, "p50_ms": [], "p90_ms": [], "max_ms": []})
    health = defaultdict(lambda: {"stuck": 0, "failed": 0, "waits": 0})
    rereads = []
    for _at, kind, fields in web_rows:
        if kind == "web_op":
            bucket = op_groups[fields["kind"]]
            for metric in ("wait_ms", "queue_ms", "run_ms", "push_ms", "ack_ms"):
                if metric in fields:
                    bucket[metric].append(fields[metric])
            total = sum(fields.get(m, 0.0) for m in ("wait_ms", "queue_ms", "run_ms", "push_ms", "ack_ms"))
            bucket["total_ms"].append(total)
        elif kind == "web_op_touch":
            op_groups[fields["kind"]]["touch_ms"].append(fields["touch_ms"])
        elif kind == "web_op_follow_up":
            op_groups[fields["kind"]]["follow_up_ms"].append(fields["follow_up_ms"])
            if "next_ms" in fields:
                op_groups[fields["kind"]]["next_ms"].append(fields["next_ms"])
        elif kind == "web_sync_pace":
            entry = pace_groups[fields["label"]]
            entry["steps"] += fields["steps"]
            entry["p50_ms"].append(fields["p50_ms"])
            entry["p90_ms"].append(fields["p90_ms"])
            entry["max_ms"].append(fields["max_ms"])
        elif kind == "web_sync_stuck":
            health[fields["label"]]["stuck"] += 1
        elif kind == "web_sync_failed":
            health[fields["label"]]["failed"] = max(health[fields["label"]]["failed"], fields["count"])
        elif kind == "web_sync_waits":
            health[fields["label"]]["waits"] += 1
        elif kind == "web_sync_reread":
            rereads.append(fields["ms"])

    ops_out = {}
    for op_kind, metrics in sorted(op_groups.items()):
        ops_out[op_kind] = {name: percentiles(vals) for name, vals in sorted(metrics.items()) if vals}
    pace_out = {}
    for label, entry in sorted(pace_groups.items()):
        pace_out[label] = {
            "steps": entry["steps"],
            "windows": len(entry["p50_ms"]),
            "p50_ms": percentiles(entry["p50_ms"]),
            "p90_ms": percentiles(entry["p90_ms"]),
            "max_ms": round(max(entry["max_ms"]), 3) if entry["max_ms"] else None,
        }
    return {
        "ops": ops_out,
        "sync_pace": pace_out,
        "sync_health": dict(sorted(health.items())),
        "reread_ms": percentiles(rereads),
    }


def web_report(web_rows) -> list:
    """Text tables for web_op and web_sync rows; empty list when ``web_rows`` is empty."""
    if not web_rows:
        return []
    out = []
    op_raw = defaultdict(lambda: defaultdict(list))
    pace_raw = defaultdict(lambda: {"steps": 0, "p50": [], "p90": [], "max": []})
    health = defaultdict(lambda: {"stuck": 0, "failed": 0, "waits": 0})
    rereads = []
    for _at, kind, fields in web_rows:
        if kind == "web_op":
            bucket = op_raw[fields["kind"]]
            for metric in ("wait_ms", "queue_ms", "run_ms", "push_ms", "ack_ms"):
                if metric in fields:
                    bucket[metric].append(fields[metric])
            bucket["total_ms"].append(
                sum(fields.get(m, 0.0) for m in ("wait_ms", "queue_ms", "run_ms", "push_ms", "ack_ms"))
            )
        elif kind == "web_op_touch":
            op_raw[fields["kind"]]["touch_ms"].append(fields["touch_ms"])
        elif kind == "web_op_follow_up":
            op_raw[fields["kind"]]["follow_up_ms"].append(fields["follow_up_ms"])
            if "next_ms" in fields:
                op_raw[fields["kind"]]["next_ms"].append(fields["next_ms"])
        elif kind == "web_sync_pace":
            entry = pace_raw[fields["label"]]
            entry["steps"] += fields["steps"]
            entry["p50"].append(fields["p50_ms"])
            entry["p90"].append(fields["p90_ms"])
            entry["max"].append(fields["max_ms"])
        elif kind == "web_sync_stuck":
            health[fields["label"]]["stuck"] += 1
        elif kind == "web_sync_failed":
            health[fields["label"]]["failed"] = max(health[fields["label"]]["failed"], fields["count"])
        elif kind == "web_sync_waits":
            health[fields["label"]]["waits"] += 1
        elif kind == "web_sync_reread":
            rereads.append(fields["ms"])

    if op_raw:
        rows = []
        for op_kind, bucket in sorted(op_raw.items()):
            n = len(bucket["run_ms"]) if bucket["run_ms"] else max((len(v) for v in bucket.values()), default=0)
            rows.append((
                op_kind,
                n,
                stats_p90(bucket["wait_ms"]),
                stats_p90(bucket["queue_ms"]),
                stats_p90(bucket["run_ms"]),
                stats_p90(bucket["push_ms"]),
                stats_p90(bucket["ack_ms"]),
                stats_p90(bucket["touch_ms"]),
                stats_p90(bucket["total_ms"]),
            ))
        out += ["", "Web operations (ms, p50/p90/max)",
                table(rows, ("op", "n", "wait", "queue", "run", "push", "ack", "touch", "total"))]

    labels = sorted(set(pace_raw) | set(health))
    if labels or rereads:
        sync_rows = []
        for label in labels:
            entry = pace_raw[label]
            h = health[label]
            p50_s = stats_p90(entry["p50"]).split("/")[0] if entry["p50"] else "-"
            p90_s = stats_p90(entry["p90"]).split("/")[0] if entry["p90"] else "-"
            max_s = f"{max(entry['max']):.0f}" if entry["max"] else "-"
            sync_rows.append((label, entry["steps"], p50_s, p90_s, max_s, h["stuck"], h["failed"], h["waits"]))
        if rereads:
            rs = percentiles(rereads)
            reread_label = "reread_events" if "reread" in labels else "reread"
            if rs is not None:
                sync_rows.append((
                    reread_label, rs["n"], f"{rs['p50']:.0f}", f"{rs['p90']:.0f}", f"{rs['max']:.0f}", 0, 0, 0,
                ))
        out += ["", "Web sync pace & health (ms; median of window p50/p90, overall max)",
                table(sync_rows, ("loop", "steps", "p50", "p90", "max", "stuck", "failed", "waits"))]
    return out


def summarize_json(rows, web_rows) -> dict:
    """Build a structured JSON report for ``bridge_timing.py --json``."""
    flows = [(at, fields, side) for at, kind, fields, side in rows if kind == "timing"]
    calls = [fields for _, kind, fields, _ in rows if kind == "feishu call"]
    flow_groups = defaultdict(list)
    for _at, fields, side in flows:
        flow_groups[group_of(fields, side)].append(fields)
    flows_out = {}
    for name, items in sorted(flow_groups.items()):
        flows_out[name] = {
            "n": len(items),
            "feishu_delay_ms": percentiles(feishu_delay(f) for f in items),
            "first_write_ms": percentiles(first_card_write(f["phases"]) for f in items),
            "seen_ms": percentiles(seen(f) for f in items),
            "total_ms": percentiles(number(f, "total_ms") for f in items),
            "api_ms": percentiles(number(f, "api_ms") for f in items),
            "bridge_local_ms": percentiles((number(f, "total_ms") or 0) - (number(f, "api_ms") or 0) for f in items),
        }
    call_groups = defaultdict(list)
    for fields in calls:
        call_groups[f"{fields.get('op', '?')}:{fields.get('via', '?')}"].append(fields)
    calls_out = {
        key: {
            "n": len(items),
            "wall_ms": percentiles(number(f, "ms") for f in items),
            "errors": sum(f.get("result") not in ("ok", "receipt") for f in items),
        }
        for key, items in sorted(call_groups.items())
    }
    all_ts = [r[0] for r in rows] + [r[0] for r in web_rows]
    return {
        "schema_version": 1,
        "window": {
            "start": min(all_ts).isoformat(timespec="seconds") if all_ts else None,
            "end": max(all_ts).isoformat(timespec="seconds") if all_ts else None,
        },
        "counts": {"flows": len(flows), "calls": len(calls), "web_lines": len(web_rows)},
        "flows": flows_out,
        "calls": calls_out,
        "web": web_summary(web_rows),
    }


def _norm_unit(unit: str) -> str:
    cleaned = str(unit or "ms").strip()
    return "us" if cleaned == "µs" else cleaned


def _flatten_timing_block(flat: dict[str, dict], block: dict, prefix: str = "") -> None:
    """Flatten ``flows`` and ``web.ops`` from a ``bridge_timing --json`` dict (top-level or embedded)."""
    lead = f"{prefix}." if prefix else ""
    if isinstance(block.get("flows"), dict):
        for name, entry in block["flows"].items():
            if isinstance(entry, dict) and isinstance(entry.get("total_ms"), dict):
                tot = entry["total_ms"]
                flat[f"{lead}flow.{name}.total_ms"] = {
                    "n": tot.get("n") if isinstance(tot.get("n"), int) else entry.get("n"),
                    "p50": tot.get("p50"),
                    "p90": tot.get("p90"),
                    "max": tot.get("max"),
                    "unit": "ms",
                }
    web = block.get("web") if isinstance(block.get("web"), dict) else {}
    for op_kind, metrics in (web.get("ops") or {}).items():
        if not isinstance(metrics, dict):
            continue
        for key in ("total_ms", "run_ms", "touch_ms"):
            val = metrics.get(key)
            if isinstance(val, dict) and "p50" in val:
                flat[f"{lead}web.op.{op_kind}.{key}"] = {
                    "n": val.get("n"),
                    "p50": val.get("p50"),
                    "p90": val.get("p90"),
                    "max": val.get("max"),
                    "unit": "ms",
                }


def _flatten_metrics(doc: dict) -> dict[str, dict]:
    """Extract comparable ``{metric_name: {n, p50, p90, max, unit}}`` entries from a bridge_timing or page_e2e JSON."""
    flat: dict[str, dict] = {}

    def _walk(prefix: str, node: object) -> None:
        if not isinstance(node, dict):
            return
        if "p50" in node and "max" in node and isinstance(node.get("p50"), (int, float)):
            default_unit = "us" if prefix.endswith("_us") else "ms"
            unit = _norm_unit(str(node["unit"]) if "unit" in node and node["unit"] else default_unit)
            flat[prefix] = {
                "n": node.get("n"),
                "p50": node.get("p50"),
                "p90": node.get("p90"),
                "max": node.get("max"),
                "unit": unit,
            }
            return
        for key, val in node.items():
            if key in ("samples_ms", "trials", "bridge_timing"):
                continue
            _walk(f"{prefix}.{key}" if prefix else key, val)

    if isinstance(doc.get("e2e"), dict):
        _walk("e2e", doc["e2e"])
        if isinstance(doc["e2e"].get("bridge_timing"), dict):
            _flatten_timing_block(flat, doc["e2e"]["bridge_timing"], prefix="e2e.bridge_timing")
    if isinstance(doc.get("perf"), dict):
        _walk("perf", doc["perf"])
    _flatten_timing_block(flat, doc)
    return flat


def _scale_value(val: float | None, factor: float) -> float | None:
    return None if val is None else round(float(val) * factor, 4)


def compare_reports(before: dict, after: dict, before_label: str = "before", after_label: str = "after") -> dict:
    """Compare two JSON reports (``bridge_timing --json`` or ``page_e2e.py``) with unit normalization and sample counts."""
    left, right = _flatten_metrics(before), _flatten_metrics(after)
    rows = []
    unit_mismatches = 0
    for key in sorted(set(left) | set(right)):
        a, b = left.get(key), right.get(key)
        unit_a = _norm_unit(a["unit"]) if a else None
        unit_b = _norm_unit(b["unit"]) if b else None
        before_n = a.get("n") if a else None
        after_n = b.get("n") if b else None
        a50 = a.get("p50") if a else None
        b50 = b.get("p50") if b else None
        a90 = a.get("p90") if a else None
        b90 = b.get("p90") if b else None
        mismatch = False
        converted_from = None

        if unit_a is not None and unit_b is not None and unit_a != unit_b:
            if unit_a in _UNIT_TO_MS and unit_b in _UNIT_TO_MS:
                scale_a, scale_b = _UNIT_TO_MS[unit_a], _UNIT_TO_MS[unit_b]
                a50, a90 = _scale_value(a50, scale_a), _scale_value(a90, scale_a)
                b50, b90 = _scale_value(b50, scale_b), _scale_value(b90, scale_b)
                unit = "ms"
                converted_from = [unit_a, unit_b]
            else:
                unit = f"{unit_a}!={unit_b}"
                mismatch = True
                unit_mismatches += 1
        else:
            unit = unit_b if unit_b is not None else (unit_a if unit_a is not None else "ms")

        if mismatch or a50 is None or b50 is None:
            delta_p50 = None
            pct_p50 = None
        else:
            delta_p50 = round(b50 - a50, 3)
            pct_p50 = round((b50 - a50) / a50 * 100.0, 1) if a50 != 0 else None

        row = {
            "metric": key,
            "unit": unit,
            "before_n": before_n,
            "after_n": after_n,
            "before_p50": a50,
            "after_p50": b50,
            "delta_p50": delta_p50,
            "pct_p50": pct_p50,
            "before_p90": a90,
            "after_p90": b90,
            "unit_mismatch": mismatch,
        }
        if converted_from is not None:
            row["converted_from"] = converted_from
        rows.append(row)
    return {"before": before_label, "after": after_label, "unit_mismatches": unit_mismatches, "rows": rows}


def format_comparison(diff: dict) -> str:
    """Render ``compare_reports`` output as an aligned comparison table with sample counts and unit checks."""
    rows = diff.get("rows") or []
    if not rows:
        return f"Comparison ({diff['before']} -> {diff['after']}): no comparable metrics"
    formatted = []
    for row in rows:
        bn = "-" if row.get("before_n") is None else str(row["before_n"])
        an = "-" if row.get("after_n") is None else str(row["after_n"])
        b50 = "-" if row["before_p50"] is None else f"{row['before_p50']:.2f}"
        a50 = "-" if row["after_p50"] is None else f"{row['after_p50']:.2f}"
        b90 = "-" if row["before_p90"] is None else f"{row['before_p90']:.2f}"
        a90 = "-" if row["after_p90"] is None else f"{row['after_p90']:.2f}"
        if row.get("unit_mismatch"):
            delta = "UNIT MISMATCH"
        elif row["delta_p50"] is None:
            delta = "-"
        else:
            sign = "+" if row["delta_p50"] > 0 else ""
            pct = f" ({sign}{row['pct_p50']:.1f}%)" if row["pct_p50"] is not None else ""
            delta = f"{sign}{row['delta_p50']:.2f}{pct}"
        formatted.append((row["metric"], row["unit"], f"{bn}->{an}", f"{b50}/{b90}", f"{a50}/{a90}", delta))
    header = ("metric", "unit", "n (b->a)", f"{diff['before']} p50/p90", f"{diff['after']} p50/p90", "delta p50")
    return f"Comparison: {diff['before']} -> {diff['after']}\n" + table(formatted, header)


def load_json_report(path: Path, parser: argparse.ArgumentParser) -> dict:
    """Load a JSON report file for ``--compare``, reporting missing/malformed inputs via ``parser.error``."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        parser.error(f"cannot read JSON report {path}: {exc}")
    if not isinstance(data, dict):
        parser.error(f"JSON report {path} must be a JSON object")
    return data


def bound(value: str, latest: dt.datetime):
    if not value:
        return None
    if re.fullmatch(r"\d{1,2}:\d{2}", value):
        hour, minute = map(int, value.split(":"))
        return latest.replace(hour=hour, minute=minute, second=0, microsecond=0)
    parsed = dt.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=latest.tzinfo)


def stats(values) -> str:
    values = sorted(v for v in values if v is not None)
    if not values:
        return "-"
    return f"{values[(len(values) - 1) // 2]}/{values[-1]}"  # The lower median: n=2 shows the smaller.


def group_of(fields, side) -> str:
    name = fields.get("flow", "?")
    kind = fields.get("kind", "")
    outcome = fields.get("outcome", "")
    label = ":".join(x for x in (name, kind, outcome) if x)
    return ("runner " if side == "runner" and name != "runner" else "") + label


def table(rows, header) -> str:
    widths = [max(len(str(row[i])) for row in [header, *rows]) for i in range(len(header))]
    lines = ["  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in [header, *rows]]
    return "\n".join([lines[0], "  ".join("-" * w for w in widths), *lines[1:]])


def flows_report(flows) -> list:
    groups = defaultdict(list)
    for at, fields, side in flows:
        groups[group_of(fields, side)].append(fields)
    out = ["Flows (ms, p50/max)",
           "first write: the flow's first card or message write ended; seen: Feishu's delay plus it, about when the "
           "owner sees what he did answered", table([
        (name, len(items), stats(feishu_delay(f) for f in items),
         stats(first_card_write(f["phases"]) for f in items), stats(seen(f) for f in items),
         stats(number(f, "total_ms") for f in items), stats(number(f, "api_ms") for f in items),
         stats((number(f, "total_ms") or 0) - (number(f, "api_ms") or 0) for f in items),
         stats(number(f, "calls") for f in items))
        for name, items in sorted(groups.items())],
        ("flow", "n", "feishu delay", "first write", "seen", "total", "feishu api", "bridge local", "calls"))]
    for name, items in sorted(groups.items()):
        steps, order = defaultdict(list), []
        for fields in items:
            previous = 0
            for phase, ms in fields["phases"]:
                if phase not in steps:
                    order.append(phase)
                steps[phase].append(ms - previous)
                previous = ms
        if order:
            out += ["", f"Phases of {name} (step ms, p50/max; n={len(items)})",
                    table([(phase, len(steps[phase]), stats(steps[phase])) for phase in order], ("phase", "n", "step"))]
    return out


def first_card_write(phases):
    """When the flow's first card or message write ended (ms into it), None without one: msg_get is a read."""
    return next((ms for phase, ms in phases if phase.startswith(("card_", "msg_")) and phase != "msg_get"), None)


def seen(fields):
    """Feishu's delay plus the first write: about when the owner sees what he did answered; None without either."""
    delay, first = feishu_delay(fields), first_card_write(fields["phases"])
    return None if delay is None or first is None else delay + first


def joins_report(flows) -> list:
    out = []
    runner_clicks = {f.get("event"): (at, f) for at, f, side in flows if side == "runner" and f.get("flow") == "click"}
    forwarded = defaultdict(list)
    for at, fields, side in flows:
        if side == "bridge" and fields.get("flow") == "click" and fields.get("outcome") == "forwarded":
            joined = runner_clicks.get(fields.get("event"))
            if joined:
                t0, runner = number(fields, "t0"), joined[1]
                pickup = number(runner, "t0") - t0 if number(runner, "t0") and t0 else None
                write = first_card_write(runner["phases"])
                forwarded[fields.get("kind", "?")].append((pickup, number(runner, "inbox_ms"),
                                                           pickup + write if pickup is not None and write is not None else None,
                                                           pickup + number(runner, "total_ms") if pickup is not None else None))
    if forwarded:
        out += ["", "Forwarded clicks: Bridge arrival to runner (ms, p50/max)", table([
            (kind, len(rows), stats(r[0] for r in rows), stats(r[1] for r in rows), stats(r[2] for r in rows),
             stats(r[3] for r in rows)) for kind, rows in sorted(forwarded.items())],
            ("kind", "n", "runner took it", "inbox wait", "first card write", "runner done"))]
    starts = {f.get("job"): f for _, f, side in flows if side == "bridge" and f.get("flow") == "job_start"}
    runners = {f.get("job"): f for _, f, side in flows if side == "runner" and f.get("flow") == "runner"}
    launches = []
    for at, fields, side in flows:
        if side != "bridge" or fields.get("kind") != "bridge_launch_submit" or not fields.get("jobs"):
            continue
        t0 = number(fields, "t0")
        job = fields["jobs"].split("+")[0]
        start, runner = starts.get(job), runners.get(job)
        spawned = dict(start["phases"]).get("spawned") if start else None
        launches.append((number(start, "t0") - t0 + spawned if start and spawned is not None and t0 else None,
                         number(runner, "t0") + number(runner, "total_ms") - t0 if runner and t0 else None))
    if launches:
        out += ["", "开始任务 to its task runner (ms from the click's arrival, p50/max)", table([
            ("bridge_launch_submit", len(launches), stats(r[0] for r in launches), stats(r[1] for r in launches))],
            ("click", "n", "runner spawned", "runner's first feishu call"))]
    return out


def calls_report(calls, totals) -> list:
    groups = defaultdict(list)
    for fields in calls:
        groups[(fields.get("op", "?"), fields.get("via", "?"))].append(fields)
    out = ["", "Feishu calls inside flows (ms, p50/max; inner, origin: Feishu's own, SDK only)", table([
        (op, via, len(items), stats(number(f, "ms") for f in items), stats(number(f, "proc_ms") for f in items),
         stats(number(f, "inner_ms") for f in items), stats(number(f, "origin_ms") for f in items),
         stats(number(f, "bytes") for f in items), sum(f.get("result") not in ("ok", "receipt") for f in items))
        for (op, via), items in sorted(groups.items())],
        ("op", "via", "n", "wall", "process", "inner", "origin", "bytes", "errors"))]
    merged = defaultdict(lambda: [0, 0, [], 0, [], []])
    for fields in totals:
        row = merged[fields.get("op", "?")]
        row[0] += number(fields, "n") or 0
        row[1] += number(fields, "errors") or 0
        row[2].append(number(fields, "ms_p50"))
        row[3] = max(row[3], number(fields, "ms_max") or 0)
        row[4].append(number(fields, "inner_p50"))
        row[5].append(number(fields, "origin_p50"))
    if merged:
        out += ["", "Feishu calls outside flows (per-minute summaries; median of each minute's p50, ms)", table([
            (op, n, errors, stats(p50s).split("/")[0], high, stats(inner).split("/")[0], stats(origin).split("/")[0])
            for op, (n, errors, p50s, high, inner, origin) in sorted(merged.items())],
            ("op", "n", "errors", "wall", "max", "inner", "origin"))]
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", type=Path, help="log files (default: the state directory's)")
    parser.add_argument("--state", type=Path, help="the Bridge's state directory")
    parser.add_argument("--since", default="", help="HH:MM on the newest line's day, or an ISO time")
    parser.add_argument("--until", default="")
    parser.add_argument("--json", action="store_true", help="emit structured JSON summary")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), type=Path,
                        help="compare two JSON reports from bridge_timing --json or page_e2e.py")
    args = parser.parse_args(argv)
    if args.compare:
        before_path, after_path = args.compare
        before = load_json_report(before_path, parser)
        after = load_json_report(after_path, parser)
        b_label = f"{before_path.parent.name}/{before_path.name}" if before_path.name == after_path.name else before_path.name
        a_label = f"{after_path.parent.name}/{after_path.name}" if before_path.name == after_path.name else after_path.name
        diff = compare_reports(before, after, before_label=b_label, after_label=a_label)
        print(json.dumps(diff, ensure_ascii=False, indent=2) if args.json else format_comparison(diff))
        if diff.get("unit_mismatches"):
            print(f"error: {diff['unit_mismatches']} metric(s) have incompatible units", file=sys.stderr)
            return 2
        return 0
    if not args.files and not args.state:
        parser.error("give --state, log files, or --compare")
    paths = args.files or log_files(args.state)
    rows = sorted(read(paths), key=lambda row: row[0])
    web_rows = sorted(read_web(paths, warn=False), key=lambda row: row[0])
    if not rows and not web_rows:
        print("no timing lines (a Bridge from before S32, or nothing in range)")
        return 1
    latest = max([*(row[0] for row in rows), *(row[0] for row in web_rows)])
    since, until = bound(args.since, latest), bound(args.until, latest)
    rows = [r for r in rows if (since is None or r[0] >= since) and (until is None or r[0] <= until)]
    web_rows = [r for r in web_rows if (since is None or r[0] >= since) and (until is None or r[0] <= until)]
    flows = [(at, fields, side) for at, kind, fields, side in rows if kind == "timing"]
    calls = [fields for _, kind, fields, _ in rows if kind == "feishu call"]
    totals = [fields for _, kind, fields, _ in rows if kind == "feishu calls"]
    if not rows and not web_rows:
        print("no timing lines in range")
        return 1
    if args.json:
        print(json.dumps(summarize_json(rows, web_rows), ensure_ascii=False, indent=2))
        return 0
    all_ts = [r[0] for r in rows] + [r[0] for r in web_rows]
    head = (f"{len(flows)} flows, {len(calls)} calls in them"
            + (f", {len(web_rows)} web lines" if web_rows else "")
            + f", {min(all_ts).isoformat(timespec='seconds')} .. {max(all_ts).isoformat(timespec='seconds')}\n")
    print(head)
    sections = []
    if rows:
        sections += flows_report(flows) + joins_report(flows) + calls_report(calls, totals)
    if web_rows:
        sections += web_report(web_rows)
    print("\n".join(sections))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
