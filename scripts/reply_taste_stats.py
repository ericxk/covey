#!/usr/bin/env python3
"""Reply AI-taste baseline & trend monitor (standard library only, read-only).

    python3 -B scripts/reply_taste_stats.py --state "$STATE_DIR" [--days 7] [--json]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import sys
from collections import Counter

FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
INLINE_RE = re.compile(r"`[^`\n]+`")
LINK_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)|https?://\S+")
JARGON_RE = re.compile(r"收口|闭环|口径|终态|摸底|墙钟|收官|零缺漏|回读|体检|抓手|赋能|拉齐")
CALQUE_RE = re.compile(
    r"快闸|慢闸|门闸"
    r"|(?:单|双|三|四|五|全量|基线|对照|实验|重构|改动|处理|测试)臂"
    r"|闪断|阻断|落盘|兜底|整体运行平稳|运行平稳"
    r"|零报错|零异常|零失败|零回归|零告警|零冲突"
)
BOLD_LIST_RE = re.compile(r"^\s*[-*]\s+\*\*[^*\n]+\*\*[：:]", re.M)
BOOKKEEPING_RE = re.compile(r"已按规则|未改动其他|零改动|全程未|需要说明的是|仅供参考|特此说明")
OLD_ADDRESS_RE = re.compile(r"(?<![物女男])主人")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
WANT_ENGLISH_RE = re.compile(r"用英文|写英文|英文版|翻译成英|in\s+english|english\s+version", re.I)
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
BLOCK_START_RE = re.compile(r"^\s*(?:[-*]|\d+[.)]|#|>\s|<details|\|)")
FULL_SHA_RE = re.compile(r"(?<![0-9a-f/_=:-])[0-9a-f]{40}(?![0-9a-f/_=:-])")
RAW_ABS_PATH_RE = re.compile(r"(?<![\w.~:/-])/(?:[^\s/'\"|;&<>()`$]+/){3,}[^\s/'\"|;&<>()`$]*")
METRICS = ("jargon", "calque", "bold_list", "bookkeeping", "multi_paren", "old_address", "english_drift",
           "long_para", "long_item", "details", "raw_path_sha")


def epoch(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def archived_names(directory: str) -> list[str]:
    root, found = os.path.join(directory, "archive"), []
    try:
        months = sorted(name for name in os.listdir(root) if re.fullmatch(r"\d{4}-\d{2}", name))
    except OSError:
        return found
    for month in months:
        try:
            found += [os.path.join("archive", month, name) for name in os.listdir(os.path.join(root, month))
                      if name.endswith(".json") and not name.startswith(".")]
        except OSError:
            continue
    return found


def read_jobs(directory: str, since: float, seconds: float) -> tuple[list[dict], int]:
    try:
        names = [name for name in os.listdir(directory) if name.endswith(".json")] + archived_names(directory)
    except OSError:
        return [], 0

    def one(name: str):
        path = os.path.join(directory, name)
        try:
            if os.stat(path).st_mtime < since:
                return None
            with open(path, encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    pool = cf.ThreadPoolExecutor(16)
    futures = [pool.submit(one, name) for name in names]
    done, stuck = cf.wait(futures, timeout=seconds)
    pool.shutdown(wait=False, cancel_futures=True)
    return [record for future in done if (record := future.result())], len(stuck)


def role_of(record: dict) -> str:
    topic = str(record.get("topic_id") or "")
    msg = str(record.get("message_id") or "")
    src = record.get("turn_source")
    kind = src.get("kind") if isinstance(src, dict) else ""
    if topic.startswith("butler-") or topic.startswith("main-"):
        return "butler"
    if topic.startswith("lead-") or msg.startswith("lead-"):
        return "lead_wake" if kind == "wake" or msg.startswith("lead-") else "lead"
    return "topic"


def strip_code(text: str) -> str:
    return LINK_RE.sub(" ", INLINE_RE.sub(" ", FENCE_RE.sub(" ", text)))


def english_drift(request: str, reply: str) -> bool:
    if len(CJK_RE.findall(request)) < 2 or WANT_ENGLISH_RE.search(request):
        return False
    prose = "".join(strip_code(reply).split())
    if len(prose) < 200:
        return False
    return (len(CJK_RE.findall(prose)) / len(prose)) < 0.15 and (len(ASCII_LETTER_RE.findall(prose)) / len(prose)) > 0.50


def measure_reply(record: dict) -> dict:
    reply = str(record.get("final_text") or "")
    request = str(record.get("user_text") or "")
    no_fence = FENCE_RE.sub(" ", reply)
    prose = strip_code(reply)
    multi_paren = any((para.count("（") + para.count("(")) >= 4 for para in prose.split("\n") if para.strip())
    paras = [p.strip() for p in re.split(r"\n\s*\n", no_fence) if p.strip()]
    long_para = any(len(p) > 120 for p in paras if not BLOCK_START_RE.match(p))
    long_item = any(len(line.strip()) > 80 for line in no_fence.splitlines() if LIST_ITEM_RE.match(line))
    no_links = LINK_RE.sub(" ", no_fence)
    has_sha = any(any(c.isdigit() for c in m.group(0)) and any("a" <= c <= "f" for c in m.group(0))
                  for m in FULL_SHA_RE.finditer(no_links))
    has_raw_path = any(len(m.group(0)) >= 45 for m in RAW_ABS_PATH_RE.finditer(no_links))
    return {
        "chars": len(reply),
        "jargon": bool(JARGON_RE.search(prose)),
        "calque": bool(CALQUE_RE.search(prose)),
        "bold_list": bool(BOLD_LIST_RE.search(reply)),
        "bookkeeping": bool(BOOKKEEPING_RE.search(prose)),
        "multi_paren": multi_paren,
        "old_address": bool(OLD_ADDRESS_RE.search(prose)),
        "english_drift": english_drift(request, reply),
        "long_para": long_para,
        "long_item": long_item,
        "details": "<details" in reply.lower(),
        "raw_path_sha": has_sha or has_raw_path,
    }


def summarize(records: list[dict]) -> dict:
    n = len(records)
    if not n:
        return {"replies": 0, "avg_chars": 0, **{f"{key}_pct": 0.0 for key in METRICS}}
    counts = Counter()
    chars = 0
    for rec in records:
        m = measure_reply(rec)
        chars += m["chars"]
        for key in METRICS:
            counts[key] += int(m[key])
    return {
        "replies": n,
        "avg_chars": round(chars / n),
        **{f"{key}_pct": round(100 * counts[key] / n, 1) for key in METRICS},
    }


def analyze(jobs: list[dict], since: float) -> dict:
    kept = []
    for job in jobs:
        if job.get("status") not in ("done", "waiting_user"):
            continue
        text = str(job.get("final_text") or "").strip()
        if not text:
            continue
        at = epoch(job.get("created_at"))
        if at is not None and at < since:
            continue
        kept.append(job)

    by_role: dict[str, list[dict]] = {}
    by_model: dict[str, list[dict]] = {}
    for job in kept:
        by_role.setdefault(role_of(job), []).append(job)
        model = str(job.get("model") or "").strip()
        if not model:
            model = str(job.get("backend") or "unknown").strip() or "unknown"
        by_model.setdefault(model, []).append(job)
    return {
        "overall": summarize(kept),
        "by_role": {k: summarize(v) for k, v in sorted(by_role.items())},
        "by_model": {k: summarize(v) for k, v in sorted(by_model.items(), key=lambda kv: -len(kv[1]))},
    }


def render_table(report: dict, days: int) -> str:
    def row(label: str, s: dict) -> str:
        return (f"  {label:22s} n={s['replies']:4d} avg={s['avg_chars']:4d}字 "
                f"黑话={s['jargon_pct']:4.1f}% 硬译={s['calque_pct']:4.1f}% 粗冒列表={s['bold_list_pct']:4.1f}% "
                f"簿记={s['bookkeeping_pct']:4.1f}% 多括号={s['multi_paren_pct']:4.1f}% "
                f"旧称呼={s['old_address_pct']:4.1f}% 英文漂移={s['english_drift_pct']:4.1f}% "
                f"长段={s['long_para_pct']:4.1f}% 长条={s['long_item_pct']:4.1f}% "
                f"折叠={s['details_pct']:4.1f}% 长径哈希={s['raw_path_sha_pct']:4.1f}%")

    lines = [f"近 {days} 天回复 AI 味观测基线", row("总计", report["overall"])]
    if report["by_role"]:
        lines.append("按角色：")
        for name, s in report["by_role"].items():
            lines.append(row(name, s))
    if report["by_model"]:
        lines.append("按模型：")
        for name, s in list(report["by_model"].items())[:10]:
            shown = name if len(name) <= 22 else name[:21] + "…"
            lines.append(row(shown, s))
        if len(report["by_model"]) > 10:
            lines.append(f"  …另有 {len(report['by_model']) - 10} 个模型")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="统计近期回复的 AI 味指标基线（只读）")
    parser.add_argument("--state", required=True, help="状态目录（含 jobs/）")
    parser.add_argument("--days", type=int, default=7, help="统计最近几天（默认 7）")
    parser.add_argument("--seconds", type=float, default=60.0, help="读记录时限（秒）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    since = (dt.datetime.now() - dt.timedelta(days=max(1, args.days))).timestamp()
    jobs, unread = read_jobs(os.path.join(args.state, "jobs"), since, args.seconds)
    report = analyze(jobs, since)
    report["days"] = args.days
    report["unread"] = unread
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print(render_table(report, args.days))
        if unread:
            print(f"未读（超时）：{unread} 条记录")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
