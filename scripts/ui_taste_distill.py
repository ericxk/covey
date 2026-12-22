#!/usr/bin/env python3
"""UI 品味自动日炼：把每日 UI 巡检产出的硬缺陷转成「现象 → 规则条款 → 机检用例」候选并写入增量账本。

纯标准库确定性处理，不调用大模型，默认在 scripts/daily_ui_patrol.py 完成后联动执行，也可单独运行：

    python3 -B scripts/ui_taste_distill.py --state-dir "$STATE_DIR" [--date YYYY-MM-DD]
    python3 -B scripts/ui_taste_distill.py --patrol /absolute/2026-12-22.json --out-dir /absolute/ui-taste

产出放在 ``<state>/daily-briefings/ui-taste/``（或 ``--out-dir``）：
- ``candidates/<date>.json``：当日结构化候选条目（全量脱敏，权限 0600）；
- ``candidates/<date>.md``：可直接审阅并回流至 ``docs/ui.md`` 拍板记录与门禁测试的 Markdown 草稿；
- ``ledger.jsonl``：只增不重复的增量账本，按 ``(kind, scene, key)`` 指纹幂等去重，连续试跑不产生重复条目。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from covey.core.quiet_hours import ZONE  # noqa: E402
from covey.core.scan_io import redact  # noqa: E402

VERSION = 1
PATROL_FOLDER = Path("daily-briefings") / "ui-patrol"
TASTE_FOLDER = Path("daily-briefings") / "ui-taste"
LEDGER_FILE = "ledger.jsonl"
CANDIDATES_DIR = "candidates"
DEFAULT_UI_DOC = REPO / "docs" / "ui.md"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RULE_ROW_RE = re.compile(r"^\|\s*U(\d+)\s*\|")

# kind -> (规则条款模板, 原因说明, 对应巡检探针, 推荐门禁测试位置)
KIND_RULES: dict[str, tuple[str, str, str, str]] = {
    "italic_ui": (
        "界面徽标、计数与常规文案不得意外呈现斜体（预览工作标签、代码与正文引文除外）",
        "裸露的 <em>/<i> 缺少 font-style: normal 或选择器作用域过窄，导致待办徽标失色变斜体",
        "scripts/daily_ui_patrol.py (CHECKS['italic_ui'])",
        "web/scripts/phone-rules.test.mjs (italic-ui) + tests/test_ui_rules.py (UiPatrolTasteGateTest)",
    ),
    "bad_wrap": (
        "窄屏短标签、副标题与标题行禁止单字劈词、行首尾悬空标点及长胶囊横挤标题折行",
        "窄列保留多列横排或 overflow-wrap: anywhere 会把中文词拆碎、在行首尾留下孤立连接符",
        "scripts/daily_ui_patrol.py (CHECKS['bad_wrap'])",
        "web/scripts/phone-rules.test.mjs (nowrap / column-align) + tests/test_daily_ui_patrol.py",
    ),
    "dup_or_crowd": (
        "展开折叠条不与正文首行逐字重复，绝对定位标签不重叠不触边，时间轴泳道保留可读标题",
        "折叠触发器与展开正文重复文案占屏，定位刻度碰撞或窄屏丢标题导致信息无法辨识",
        "scripts/daily_ui_patrol.py (CHECKS['dup_or_crowd'])",
        "tests/test_daily_ui_patrol.py + tests/test_ui_rules.py (UiPatrolTasteGateTest)",
    ),
    "raw_model_id": (
        "用户可见设置与状态明细统一展示可读模型名，禁止裸露底层模型 ID",
        "同页混用可读模型名与小写原始模型 slug 割裂阅读体验，违反全站统一模型称谓约定",
        "scripts/daily_ui_patrol.py (CHECKS['raw_model_id'])",
        "tests/test_ui_rules.py (ModelChoiceTest / UiPatrolTasteGateTest)",
    ),
    "overflow": (
        "非显式横向滚动区域在桌面与手机三档视口下均不得横向溢出屏幕",
        "未受控的宽元素会顶破手机视口并引发整页左右晃动",
        "scripts/daily_ui_patrol.py (CHECKS['overflow'])",
        "web/scripts/phone-rules.test.mjs (fixed-width) + web/scripts/phone-overflow.test.mjs",
    ),
    "button_text": (
        "按钮与页签文案不得伸出控件边界或无省略号硬裁切",
        "窄屏下按钮文字越界或截断会遮挡关键操作词并影响点击辨识",
        "scripts/daily_ui_patrol.py (CHECKS['button_text'])",
        "web/scripts/phone-rules.test.mjs (nowrap) + tests/test_daily_ui_patrol.py",
    ),
    "contrast": (
        "深色模式下可见文字与真实叠合底色的对比度须达标（常规 >= 3:1，大字 >= 2:1）",
        "深色主题下低对比度文字在移动端与弱光环境下难以辨识",
        "scripts/daily_ui_patrol.py (CHECKS['contrast'])",
        "tests/test_ui_rules.py (WebColourRulesTest)",
    ),
    "long_list": (
        "同类长列表摊开超过两屏且满 30 项时必须提供就近折叠或分批展开控件",
        "未折叠的超长列表会把核心信息与底部操作推离首屏",
        "scripts/daily_ui_patrol.py (CHECKS['long_list'])",
        "tests/test_ui_rules.py (ButlerQuickLaunchTest / PhoneNavTest)",
    ),
    "page_error": (
        "巡检场景加载与切换过程须保持零未捕获异常、零控制台报错与零服务端 5xx",
        "运行时异常或接口失败会直接破坏工作台可用性与状态一致性",
        "scripts/daily_ui_patrol.py (CHECKS['page_error'])",
        "tests/test_daily_ui_patrol.py",
    ),
}

FALLBACK_RULE = (
    "将高频视觉与布局缺陷固化为确定性 DOM 探针与静态门禁，防止同类破版回归",
    "单靠人工看图兜底容易在后续迭代反复回潮，须转为机检断言",
    "scripts/daily_ui_patrol.py (PATROL)",
    "tests/test_ui_rules.py + web/scripts/phone-rules.test.mjs",
)


@dataclass(frozen=True)
class TasteCandidate:
    """一条由巡检硬缺陷提炼的「现象 → 规则条款 → 机检用例」候选。"""

    fingerprint: str
    defect_key: str
    kind: str
    mapped_probe: str
    scene: str
    title: str
    sizes: tuple[str, ...]
    themes: tuple[str, ...]
    cells: int
    samples: tuple[str, ...]
    shot: str
    suggested_rule_id: str
    rule_clause: str
    rule_why: str
    patrol_gate: str
    static_gate: str
    status: str


def clean_line(text: object, limit: int = 160) -> str:
    """脱敏、折叠空白并显式标出截断。"""
    cleaned = " ".join(redact(str(text or "")).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def infer_probe_kind(kind: str, title: str, samples: tuple[str, ...]) -> str:
    """把已知探针 kind 或人工补录的 visual_layout 归类到最匹配的确定性探针键。"""
    if kind in KIND_RULES:
        return kind
    joined = f"{title} {' '.join(samples)}"
    if any(token in joined for token in ("斜体", "italic", "font-style", "a-badge")):
        return "italic_ui"
    if any(token in joined for token in ("模型原名", "原始模型", "gpt-", "gemini-", "claude-")):
        return "raw_model_id"
    if any(token in joined for token in ("重复", "重叠", "触边", "挤压", "缺标题", "丢失话题标题", "nowt")):
        return "dup_or_crowd"
    if any(token in joined for token in ("断词", "劈", "孤字", "悬空", "前导点", "尾点", "挤窄", "折行")):
        return "bad_wrap"
    return "visual_layout"


def next_rule_number(ui_doc: Path = DEFAULT_UI_DOC) -> int:
    """读取 docs/ui.md 第 13 节已有最大 U<n> 编号并返回下一个顺延号。"""
    if not ui_doc.is_file():
        return 1
    text = ui_doc.read_text(encoding="utf-8")
    parts = text.split("## 13. 拍板记录", 1)
    if len(parts) < 2:
        return 1
    nums = [int(m.group(1)) for line in parts[1].splitlines() if (m := RULE_ROW_RE.match(line.strip()))]
    return (max(nums) if nums else 0) + 1


def load_patrol(path: Path) -> dict:
    """读取并校验 ui-patrol/<date>.json 外边界契约。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} 顶层必须是 JSON 对象")
    if raw.get("version") != VERSION:
        raise ValueError(f"{path} 版本不受支持：{raw.get('version')!r}")
    date = raw.get("date")
    if not isinstance(date, str) or not DATE_RE.fullmatch(date):
        raise ValueError(f"{path} 缺少有效日期字段：{date!r}")
    hard = raw.get("hard")
    if not isinstance(hard, list):
        raise ValueError(f"{path} 缺少列表字段 hard")
    return raw


def read_ledger(path: Path) -> dict[str, dict]:
    """读取已入账的指纹表（fingerprint -> 最新记录）。"""
    known: dict[str, dict] = {}
    if not path.is_file():
        return known
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        fp = row.get("fingerprint")
        if isinstance(fp, str) and fp:
            known[fp] = row
    return known


def write_private(path: Path, text: str) -> None:
    """以 0600 权限原子写入文本文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def append_private(path: Path, lines: list[str]) -> None:
    """以 0600 权限追加账本行（文件不存在时新建）。"""
    if not lines:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as out:
        for line in lines:
            out.write(line + "\n")


def candidate_as_dict(item: TasteCandidate) -> dict:
    """把不可变候选条目转成可序列化的结构化字典。"""
    return {
        "fingerprint": item.fingerprint,
        "defect_key": item.defect_key,
        "kind": item.kind,
        "mapped_probe": item.mapped_probe,
        "scene": item.scene,
        "status": item.status,
        "phenomenon": {
            "title": item.title,
            "sizes": list(item.sizes),
            "themes": list(item.themes),
            "cells": item.cells,
            "samples": list(item.samples),
            "shot": item.shot,
        },
        "rule_clause": {
            "suggested_id": item.suggested_rule_id,
            "rule": item.rule_clause,
            "why": item.rule_why,
            "entries": f"网页工作台（场景 {item.scene}，覆盖 {' / '.join(item.sizes) or '全视口'}）",
        },
        "gate_cases": {
            "patrol_check": item.patrol_gate,
            "static_guard": item.static_gate,
            "regression_case": f"构造 {item.scene} 缺陷夹具验证 {item.mapped_probe} 必中，并在修复态验证 0 误报",
        },
    }


def render_markdown(date: str, generated_at: str, items: list[TasteCandidate], added: int, reseen: int) -> str:
    """生成可供审阅并回流 docs/ui.md 拍板记录与门禁测试的候选草稿。"""
    lines = [
        f"# UI 品味日炼候选（{date}）",
        "",
        f"- 生成时间：{generated_at}",
        f"- 当日硬缺陷：{len(items)} 条（本次新增入账 {added} 条，历史已入账复现 {reseen} 条）",
        "",
    ]
    if not items:
        lines.append("当日巡检无新增硬缺陷，无需补录 UI 规则条款。")
        return "\n".join(lines) + "\n"
    for item in items:
        tag = "新增候选" if item.status == "new" else "已入账复现"
        lines.extend([
            f"## {item.suggested_rule_id}（{tag} · `{item.defect_key}`）",
            "",
            f"- 现象：{item.title}（场景 `{item.scene}`，命中 {item.cells} 格，截图 `{item.shot or '无'}`）",
            f"- 规则条款：{item.rule_clause}",
            f"- 为什么：{item.rule_why}",
            f"- 机检探针：{item.patrol_gate}",
            f"- 静态门禁：{item.static_gate}",
        ])
        if item.samples:
            lines.append("- 实测样本：")
            lines.extend(f"  - {sample}" for sample in item.samples)
        lines.append("")
    return "\n".join(lines)


def distill(
    patrol_path: Path,
    out_dir: Path,
    *,
    ui_doc: Path = DEFAULT_UI_DOC,
    now: float | None = None,
) -> dict:
    """执行一次确定性 UI 品味日炼并写盘，返回结构化摘要。"""
    data = load_patrol(patrol_path)
    date = data["date"]
    generated_at = dt.datetime.fromtimestamp(now if now is not None else dt.datetime.now(ZONE).timestamp(), ZONE).isoformat(
        timespec="seconds"
    )
    ledger_path = out_dir / LEDGER_FILE
    known = read_ledger(ledger_path)
    next_num = next_rule_number(ui_doc)

    # 避免已入账草稿号冲突
    for row in known.values():
        rid = str(row.get("suggested_rule_id") or "")
        if rid.startswith("U") and rid[1:].isdigit():
            next_num = max(next_num, int(rid[1:]) + 1)

    items: list[TasteCandidate] = []
    ledger_additions: list[str] = []
    added, reseen = 0, 0
    seen_in_run: set[str] = set()

    for raw_row in data["hard"]:
        if not isinstance(raw_row, dict):
            continue
        key = clean_line(raw_row.get("key") or "", 80)
        kind = clean_line(raw_row.get("kind") or "visual_layout", 40)
        scene = clean_line(raw_row.get("scene") or "unknown", 40)
        title = clean_line(raw_row.get("title") or key, 80)
        if not key or not title:
            continue
        fingerprint = f"{kind}:{scene}:{key}"
        if fingerprint in seen_in_run:
            continue
        seen_in_run.add(fingerprint)

        sizes = tuple(clean_line(s, 20) for s in (raw_row.get("sizes") or ()) if isinstance(s, str))
        themes = tuple(clean_line(t, 20) for t in (raw_row.get("themes") or ()) if isinstance(t, str))
        samples = tuple(clean_line(s, 120) for s in (raw_row.get("samples") or ()) if isinstance(s, str))[:4]
        cells = raw_row.get("cells") if type(raw_row.get("cells")) is int and raw_row["cells"] >= 0 else 0
        shot = clean_line(raw_row.get("shot") or "", 80)
        mapped = infer_probe_kind(kind, title, samples)
        clause, why, patrol_gate, static_gate = KIND_RULES.get(mapped, FALLBACK_RULE)

        if fingerprint in known:
            reseen += 1
            rule_id = str(known[fingerprint].get("suggested_rule_id") or f"U{next_num}")
            status = "reseen"
        else:
            added += 1
            rule_id = f"U{next_num}"
            next_num += 1
            status = "new"
            ledger_row = {
                "version": VERSION,
                "date": date,
                "recorded_at": generated_at,
                "fingerprint": fingerprint,
                "defect_key": key,
                "kind": kind,
                "mapped_probe": mapped,
                "scene": scene,
                "title": title,
                "suggested_rule_id": rule_id,
                "rule_clause": clause,
                "patrol_gate": patrol_gate,
                "static_gate": static_gate,
                "status": "candidate",
            }
            ledger_additions.append(json.dumps(ledger_row, ensure_ascii=False))
            known[fingerprint] = ledger_row

        items.append(
            TasteCandidate(
                fingerprint=fingerprint,
                defect_key=key,
                kind=kind,
                mapped_probe=mapped,
                scene=scene,
                title=title,
                sizes=sizes,
                themes=themes,
                cells=cells,
                samples=samples,
                shot=shot,
                suggested_rule_id=rule_id,
                rule_clause=clause,
                rule_why=why,
                patrol_gate=patrol_gate,
                static_gate=static_gate,
                status=status,
            )
        )

    payload = {
        "version": VERSION,
        "date": date,
        "generated_at": generated_at,
        "source_date": date,
        "checked": data.get("checked", 0),
        "total_hard": len(items),
        "added": added,
        "reseen": reseen,
        "candidates": [candidate_as_dict(item) for item in items],
    }
    cand_dir = out_dir / CANDIDATES_DIR
    json_path = cand_dir / f"{date}.json"
    md_path = cand_dir / f"{date}.md"
    write_private(json_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    write_private(md_path, render_markdown(date, generated_at, items, added, reseen))
    append_private(ledger_path, ledger_additions)

    return {
        "date": date,
        "total_hard": len(items),
        "added": added,
        "reseen": reseen,
        "ledger_entries": len(known),
        "candidates_json": str(json_path),
        "candidates_md": str(md_path),
        "ledger": str(ledger_path),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--patrol", type=Path, help="ui-patrol/<date>.json 文件路径")
    parser.add_argument("--state-dir", type=Path, help="Covey 状态目录（默认读取其 daily-briefings/ui-patrol/<date>.json）")
    parser.add_argument("--date", default="", help="指定日期 YYYY-MM-DD（配合 --state-dir 使用，默认当天北京时间）")
    parser.add_argument("--out-dir", type=Path, help="品味日炼输出目录（默认 <state-dir>/daily-briefings/ui-taste）")
    parser.add_argument("--ui-doc", type=Path, default=DEFAULT_UI_DOC, help="拍板记录文档路径（用于顺延建议编号）")
    args = parser.parse_args(argv)

    if bool(args.patrol) == bool(args.state_dir):
        parser.error("请指定 --patrol 或 --state-dir（二选一）")
    if args.patrol:
        patrol_path = args.patrol
        if not args.out_dir:
            parser.error("使用 --patrol 时必须同时指定 --out-dir")
        out_dir = args.out_dir
    else:
        date = args.date or dt.datetime.now(ZONE).date().isoformat()
        if not DATE_RE.fullmatch(date):
            parser.error(f"--date 格式必须是 YYYY-MM-DD，收到：{date!r}")
        patrol_path = args.state_dir / PATROL_FOLDER / f"{date}.json"
        out_dir = args.out_dir or (args.state_dir / TASTE_FOLDER)

    if not patrol_path.is_file():
        print(f"ui taste distill: patrol file not found: {patrol_path}", file=sys.stderr)
        return 1
    try:
        summary = distill(patrol_path, out_dir, ui_doc=args.ui_doc)
    except (OSError, ValueError) as exc:
        print(f"ui taste distill: failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
