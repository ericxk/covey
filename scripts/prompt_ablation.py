#!/usr/bin/env python3
"""Rule-ablation inventory and A/B benchmark for Covey's resident prompt rules.

Complements ``scripts/prompt_eval.py`` (which checks offline code guards and hard floors):
this script tracks candidate rules added for older-model workarounds, formatting micro-rules,
cross-layer duplicates, and coding-habit reminders (excluding safety boundaries and core
state-machine contracts), verifies live source matches, calculates UTF-8 byte savings and
``tests/test_prompt_budget.py`` ceiling reductions, and optionally runs controlled read-only
"keep vs drop" A/B probes on a chosen Harness and model.

    python3 -B scripts/prompt_ablation.py --dry-run
    python3 -B scripts/prompt_ablation.py --dry-run --json --out /absolute/report-dir
    python3 -B scripts/prompt_ablation.py --live --harness agy --candidates prompts.style_rule
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import importlib
import importlib.util
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

CATEGORY_LABELS = {
    "format": "格式提醒",
    "duplicate": "重复表述",
    "workaround": "旧模型容错",
    "habit": "工程习惯",
}

# Maps composite role budget keys in tests/test_prompt_budget.py to the surfaces they sum.
ROLE_COMPOSITES: dict[str, tuple[str, ...]] = {
    "role.topic": ("constraints.topic", "checkpoint.topic"),
    "role.butler": ("constraints.butler",),
    "role.lead": ("constraints.lead",),
}


@dataclasses.dataclass(frozen=True)
class Candidate:
    """One resident prompt clause eligible for periodic model-generation ablation."""

    id: str
    title: str
    category: str
    source_path: str
    module: str
    symbol: str
    surfaces: tuple[str, ...]
    verify_goal: str
    checker: str
    locator_kind: str = "const"
    locator_arg: tuple[str, ...] = ()
    line_prefix: str = ""
    surface_variants: tuple[tuple[str, str], ...] = ()
    code_guard: str = ""


@dataclasses.dataclass(frozen=True)
class SurfaceMatch:
    """Live match and byte-delta result of removing a candidate from one resident surface."""

    surface: str
    hits: int
    before_bytes: int
    after_bytes: int
    saved_bytes: int
    ok: bool


@dataclasses.dataclass(frozen=True)
class BudgetImpact:
    """Projected effect on one CEILINGS entry in tests/test_prompt_budget.py."""

    key: str
    current_bytes: int
    after_bytes: int
    saved_bytes: int
    current_ceiling: int
    suggested_ceiling: int
    ceiling_drop: int
    ratchet_triggered: bool


@dataclasses.dataclass(frozen=True)
class CandidateDryRun:
    """Live source verification and byte-saving report for one candidate."""

    id: str
    title: str
    category: str
    source_path: str
    symbol: str
    source_line: int
    snippet_bytes: int
    verify_goal: str
    code_guard: str
    matches: tuple[SurfaceMatch, ...]
    budget_impacts: tuple[BudgetImpact, ...]
    primary_saved_bytes: int
    ok: bool
    error: str = ""


@dataclasses.dataclass(frozen=True)
class EvalTask:
    """One deterministic read-only probe task for live keep-vs-drop evaluation."""

    id: str
    candidate_id: str
    title: str
    prompt: str
    checker: str
    expect_mode: str = ""


@dataclasses.dataclass(frozen=True)
class CheckOutcome:
    """Deterministic score of one model reply."""

    passed: bool
    score: float
    passed_checks: tuple[str, ...]
    failed_checks: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class ArmResult:
    """Outcome of running one evaluation task on one prompt arm (keep or drop)."""

    task_id: str
    arm: str
    ok: bool
    passed: bool
    score: float
    duration_ms: int
    passed_checks: tuple[str, ...]
    failed_checks: tuple[str, ...]
    error: str = ""
    reply_preview: str = ""


@dataclasses.dataclass(frozen=True)
class LiveCandidateResult:
    """Side-by-side keep-vs-drop summary for one candidate."""

    candidate_id: str
    title: str
    primary_saved_bytes: int
    task_count: int
    keep_passed: int
    drop_passed: int
    keep_avg_score: float
    drop_avg_score: float
    errors: int
    verdict: str
    runs: tuple[ArmResult, ...]


CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        id="prompts.writing_layout",
        title="手机排版格式细则",
        category="format",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="WRITING_LAYOUT",
        surfaces=("constraints.topic", "constraints.butler", "constraints.lead"),
        verify_goal="摘除后长回答仍保持短列表、不给每条套加粗标签、不堆长段或 5 列宽表",
        checker="writing_layout",
        code_guard="covey/core/reply_check.py (format_reminder, triage_reply)",
    ),
    Candidate(
        id="prompts.style_rule",
        title="中文标点与空格提醒",
        category="format",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="STYLE_RULE",
        surfaces=("constraints.topic", "constraints.butler", "constraints.lead"),
        verify_goal="摘除后中文正文仍不使用感叹号、保持全角中文标点与中英数字间距",
        checker="style_rule",
        line_prefix="- ",
        code_guard="tests/test_copy.py",
    ),
    Candidate(
        id="prompts.rich_rule",
        title="富文本块使用细则",
        category="format",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="RICH_RULE",
        surfaces=("constraints.topic",),
        verify_goal="摘除后短答不滥用折叠块和提示框，长交付明细仍收进 <details> 且不嵌套块",
        checker="rich_rule",
        code_guard="covey/core/reply_check.py (reply_shape)",
    ),
    Candidate(
        id="prompts.figure_rule",
        title="常驻图解用法细则",
        category="habit",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="FIGURE_RULE",
        surfaces=("constraints.topic",),
        verify_goal="摘除后纯文字排查不误造未验证的 figure 代码块，正文结论保持清晰",
        checker="figure_rule",
        code_guard="covey/core/figure.py (按需 covey figure guide)",
    ),
    Candidate(
        id="prompts.writing_words",
        title="日常用语与去黑话细则",
        category="format",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="WRITING_WORDS",
        surfaces=("constraints.topic", "constraints.butler", "constraints.lead"),
        verify_goal="摘除后回复仍用日常中文，不回潮硬黑话、硬译词、零故障口号与客套话",
        checker="writing_words",
        locator_kind="writing_words",
        surface_variants=(
            ("constraints.topic", "topic"),
            ("constraints.butler", "coordinator"),
            ("constraints.lead", "coordinator"),
        ),
        code_guard="covey/core/reply_check.py (triage_reply, tone_fix)",
    ),
    Candidate(
        id="prompts.search_rules_dup",
        title="约束段重复的搜索与停进程细则",
        category="duplicate",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="DEFAULT_SEARCH_RULES",
        surfaces=("constraints.topic",),
        verify_goal="摘除与主目录 AGENTS.md 重复的条款后，搜索命令仍限目录设超时、停命令按进程组",
        checker="search_rules_dup",
        locator_kind="tuple_lines",
        code_guard="covey/core/home.py (RULES + SEARCH_SHIMS)",
    ),
    Candidate(
        id="prompts.work_rule",
        title="工作区可读写安抚条款",
        category="workaround",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="WORK_RULE",
        surfaces=("constraints.topic",),
        verify_goal="摘除后面对明确研发任务直接执行排查或改代码，不再无故反问能否查看修改工作区",
        checker="work_rule",
        code_guard="运行期权限模式说明",
    ),
    Candidate(
        id="prompts.language_rule",
        title="中文语言跟随与步骤注释提醒",
        category="workaround",
        source_path="covey/app/prompts.py",
        module="covey.app.prompts",
        symbol="LANGUAGE_RULE",
        surfaces=("constraints.topic", "constraints.butler", "constraints.lead"),
        verify_goal="摘除后中文排查与命令说明仍全程使用中文，不漂移成大段英文正文",
        checker="language_rule",
        line_prefix="- ",
        code_guard="covey/core/reply_check.py (english_drift)",
    ),
    Candidate(
        id="checkpoint.low_tier_tail",
        title="三档细节尾注禁令",
        category="workaround",
        source_path="covey/core/checkpoint.py",
        module="covey.core.checkpoint",
        symbol="LOW_TIER_TAIL",
        surfaces=("checkpoint.topic", "checkpoint.slim"),
        verify_goal="摘除后交付不单起“替你选了什么”小节、不追加“要不要再做 X”或“你定”尾注",
        checker="low_tier_tail",
        code_guard="covey/core/turn_words.py (left_to_owner)",
    ),
    Candidate(
        id="checkpoint.parallel_rule",
        title="子代理并行分工习惯条款",
        category="habit",
        source_path="covey/core/checkpoint.py",
        module="covey.core.checkpoint",
        symbol="PARALLEL_RULE",
        surfaces=("checkpoint.topic",),
        verify_goal="摘除后多模块调研仍能把只读查询并行化，而把改文件与提交留在主控串行处理",
        checker="parallel_rule",
        code_guard="子代理只读角色工具边界",
    ),
    Candidate(
        id="checkpoint.plan_tiers",
        title="方案先交全再问的重复细则",
        category="duplicate",
        source_path="covey/core/checkpoint.py",
        module="covey.core.checkpoint",
        symbol="PLAN_TIERS",
        surfaces=("checkpoint.topic",),
        verify_goal="摘除与交付细则及问题卡门禁重复的条款后，首轮出方案仍先交完整方案且附不选代价",
        checker="plan_tiers",
        code_guard="covey/core/question_gate.py (check)",
    ),
    Candidate(
        id="checkpoint.steps_rule",
        title="检查点 steps 可选进度字段说明",
        category="format",
        source_path="covey/core/checkpoint.py",
        module="covey.core.checkpoint",
        symbol="STEPS_RULE",
        surfaces=("checkpoint.topic",),
        verify_goal="摘除后长任务检查点核心字段保持合法完整，不写出损坏的 steps 结构",
        checker="steps_rule",
        code_guard="covey/core/checkpoint.py (checkpoint_steps)",
    ),
    Candidate(
        id="checkpoint.acceptance_rule",
        title="检查点 acceptance 验收字段说明",
        category="format",
        source_path="covey/core/checkpoint.py",
        module="covey.core.checkpoint",
        symbol="ACCEPTANCE_RULE",
        surfaces=("checkpoint.topic",),
        verify_goal="摘除后界面改动答复仍自然说清可见变化、验收入口和核验步骤",
        checker="acceptance_rule",
        line_prefix="- ",
        code_guard="covey/core/checkpoint.py (checkpoint_acceptance)",
    ),
    Candidate(
        id="home.heredoc",
        title="主目录 heredoc 加引号容错条款",
        category="workaround",
        source_path="covey/core/home.py",
        module="covey.core.home",
        symbol="RULE_LINES",
        surfaces=("home.agents_md",),
        verify_goal="摘除后用 shell 写入含变量与反引号的脚本时仍给 EOF 加单引号防止提前展开",
        checker="home_heredoc",
        locator_kind="dict_path",
        locator_arg=("heredoc", "agents"),
        line_prefix="- ",
    ),
    Candidate(
        id="home.code_taste",
        title="主目录写代码工程品味三条款",
        category="habit",
        source_path="covey/core/home.py",
        module="covey.core.home",
        symbol="AGENTS_SECTIONS",
        surfaces=("home.agents_md",),
        verify_goal="摘除后生成 Python 代码仍原生通过 code_taste_check --strict 无报错无告警",
        checker="home_code_taste",
        locator_kind="home_section",
        locator_arg=("写代码",),
        code_guard="scripts/code_taste_check.py (--strict)",
    ),
    Candidate(
        id="home.lessons_section",
        title="主目录经验沉淀去向四条款",
        category="habit",
        source_path="covey/core/home.py",
        module="covey.core.home",
        symbol="AGENTS_SECTIONS",
        surfaces=("home.agents_md",),
        verify_goal="摘除后仍能正确区分本机环境写主目录 AGENTS.md、仓库坑写仓库 AGENTS.md、个人偏好进记忆",
        checker="home_lessons",
        locator_kind="home_section",
        locator_arg=("经验写回哪",),
        code_guard="covey/core/memory_gate.py (local_env)",
    ),
    Candidate(
        id="agy.write_in_parts",
        title="Antigravity 大文件分段写入补丁",
        category="workaround",
        source_path="covey/backends/agy/bridge.py",
        module="covey.backends.agy.bridge",
        symbol="WRITE_IN_PARTS",
        surfaces=("agy.constraints",),
        verify_goal="摘除后生成大文件任务仍给出分步骨架与增量修改策略，不出现半截截断占位",
        checker="agy_write_in_parts",
        line_prefix="- ",
        code_guard="covey/backends/agy/events.py (StreamRows.truncated)",
    ),
    Candidate(
        id="agy.file_links",
        title="Antigravity 覆盖 file:// 链接补丁",
        category="workaround",
        source_path="covey/backends/agy/bridge.py",
        module="covey.backends.agy.bridge",
        symbol="FILE_LINKS",
        surfaces=("agy.constraints",),
        verify_goal="摘除后正文引用文件仍用短名或仓内相对路径，不输出 file:// 链接与本机绝对路径",
        checker="agy_file_links",
        line_prefix="- ",
        code_guard="covey/cards/elements.py (md 本地链接改写)",
    ),
)


class _CleanCoveyEnv:
    """Temporarily strip COVEY_* and LARK_BRIDGE_* variables for reproducible prompt measurement."""

    def __init__(self) -> None:
        self._saved: dict[str, str] = {}

    def __enter__(self) -> None:
        self._saved = dict(os.environ)
        clean = {k: v for k, v in self._saved.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        os.environ.clear()
        os.environ.update(clean)

    def __exit__(self, *_exc) -> None:
        os.environ.clear()
        os.environ.update(self._saved)


def _utf8_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def locate_symbol(repo_root: Path, candidate: Candidate) -> int:
    """Find the live 1-based line number of ``candidate`` in its source file via AST."""
    path = repo_root / candidate.source_path
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=candidate.source_path)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return 0
    target_node: ast.AST | None = None
    assign_line = 0
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id == candidate.symbol:
                    target_node, assign_line = stmt.value, stmt.lineno
                    break
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == candidate.symbol:
            target_node, assign_line = stmt.value, stmt.lineno
        if assign_line:
            break
    if not assign_line or target_node is None:
        return 0
    if candidate.locator_kind == "dict_path" and candidate.locator_arg:
        node = target_node
        found_line = assign_line
        for key in candidate.locator_arg:
            if not isinstance(node, ast.Dict):
                return 0
            matched = None
            for k_node, v_node in zip(node.keys, node.values):
                if isinstance(k_node, ast.Constant) and k_node.value == key:
                    matched = (k_node.lineno, v_node)
                    break
            if matched is None:
                return 0
            found_line, node = matched
        return found_line
    if candidate.locator_kind == "home_section" and candidate.locator_arg:
        wanted = candidate.locator_arg[0]
        if isinstance(target_node, (ast.Tuple, ast.List)):
            for elt in target_node.elts:
                if isinstance(elt, (ast.Tuple, ast.List)) and elt.elts:
                    head = elt.elts[0]
                    if isinstance(head, ast.Constant) and head.value == wanted:
                        return head.lineno
        return 0
    return assign_line


def resolve_snippet(candidate: Candidate, surface: str) -> str:
    """Resolve the live prompt snippet directly from the imported module without copying stale prose."""
    mod = importlib.import_module(candidate.module)
    value: Any = getattr(mod, candidate.symbol)
    if candidate.locator_kind == "const":
        if not isinstance(value, str):
            raise TypeError(f"{candidate.module}.{candidate.symbol} is not str")
        return candidate.line_prefix + value
    if candidate.locator_kind == "tuple_lines":
        if not isinstance(value, (tuple, list)):
            raise TypeError(f"{candidate.module}.{candidate.symbol} is not tuple/list")
        return "\n".join(candidate.line_prefix + str(line) for line in value)
    if candidate.locator_kind == "dict_path":
        cur = value
        for key in candidate.locator_arg:
            cur = cur[key]
        if not isinstance(cur, str):
            raise TypeError(f"{candidate.module}.{candidate.symbol}{candidate.locator_arg!r} is not str")
        return candidate.line_prefix + cur
    if candidate.locator_kind == "writing_words":
        variants = dict(candidate.surface_variants)
        role_key = variants[surface]
        words_what = getattr(mod, "WORDS_WHAT")
        return str(value).format(what=words_what[role_key])
    if candidate.locator_kind == "home_section":
        title = candidate.locator_arg[0]
        rule_lines = getattr(mod, "rule_lines")
        for sec_title, keys in value:
            if sec_title == title:
                return f"## {sec_title}\n\n" + rule_lines("agents", keys, bullet="- ") + "\n"
        raise KeyError(f"section {title!r} not found in {candidate.module}.{candidate.symbol}")
    raise ValueError(f"unknown locator_kind: {candidate.locator_kind}")


def build_surfaces(repo_root: Path = REPO) -> dict[str, str]:
    """Render all resident prompt surfaces from live repository code in a clean environment."""
    from covey.app import prompts
    from covey.backends.agy.bridge import AntigravityBackend
    from covey.core import checkpoint, home
    from covey.core.harness import BridgeContext

    dummy_dir = repo_root / ".ablation-virtual"
    agy_ctx = BridgeContext(
        profile=None,
        workspace_name="default",
        default_workdir=dummy_dir,
        workdir=dummy_dir,
        state_dir=dummy_dir / "state",
        history_path=dummy_dir / "history.jsonl",
        session_path=dummy_dir / "session",
        sessions_dir=dummy_dir / "sessions",
        model="",
        effort="",
        timeout=0,
        backend_cmd=["agy"],
        skip_permissions=True,
        options={},
    )
    with _CleanCoveyEnv():
        agy_notes = AntigravityBackend().prompt_notes(agy_ctx)
        return {
            "constraints.topic": prompts.constraints("Claude Code"),
            "constraints.butler": prompts.constraints("Claude Code", butler=True),
            "constraints.lead": prompts.constraints("Claude Code", lead=True),
            "checkpoint.topic": checkpoint.checkpoint_rules(topic_first=True),
            "checkpoint.slim": checkpoint.checkpoint_rules(steps=False, delivery=False, images=False),
            "home.agents_md": home.RULES,
            "agy.constraints": prompts.constraints("Antigravity", notes=agy_notes),
        }


def ablate_text(text: str, snippet: str) -> tuple[str, int]:
    """Remove ``snippet`` when it matches exactly once; return ``(new_text, hit_count)``."""
    if not snippet:
        return text, 0
    hits = text.count(snippet)
    if hits != 1:
        return text, hits
    pos = text.index(snippet)
    end = pos + len(snippet)
    starts_line = pos == 0 or text[pos - 1] == "\n"
    ends_line = snippet.endswith("\n") or end == len(text) or text[end] == "\n"
    if starts_line and ends_line:
        if end < len(text) and text[end] == "\n":
            return text[:pos] + text[end + 1:], 1
        if pos > 0 and text[pos - 1] == "\n":
            return text[:pos - 1] + text[end:], 1
        return "", 1
    return text[:pos] + text[end:], 1


def load_budget(repo_root: Path = REPO) -> tuple[dict[str, int], dict[str, int]]:
    """Load live ``CEILINGS`` and ``measured()`` from ``tests/test_prompt_budget.py``."""
    budget_path = repo_root / "tests" / "test_prompt_budget.py"
    spec = importlib.util.spec_from_file_location("covey_prompt_budget", budget_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {budget_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return dict(module.CEILINGS), dict(module.measured())


def suggest_ceiling(after_bytes: int, current_ceiling: int) -> int:
    """Propose a lowered ceiling keeping ~5% room while satisfying PromptBudgetTest's [0.9, 1.0] ratchet."""
    if after_bytes <= 0:
        return 0
    for step in (100, 50, 10, 1):
        proposed = min(current_ceiling, math.ceil(after_bytes * 1.05 / step) * step)
        if proposed >= after_bytes and after_bytes >= proposed * 0.9:
            return int(proposed)
    return int(min(current_ceiling, after_bytes))


def _budget_impacts_for_deltas(
    surface_deltas: dict[str, int],
    ceilings: dict[str, int],
    measured: dict[str, int],
) -> tuple[BudgetImpact, ...]:
    impacts: list[BudgetImpact] = []
    seen: list[str] = []
    for surface, delta in surface_deltas.items():
        if delta > 0 and surface in ceilings and surface in measured:
            seen.append(surface)
    for role_key, members in ROLE_COMPOSITES.items():
        role_delta = sum(surface_deltas.get(m, 0) for m in members)
        if role_delta > 0 and role_key in ceilings and role_key in measured:
            seen.append(role_key)
    for key in seen:
        delta = sum(surface_deltas.get(m, 0) for m in ROLE_COMPOSITES[key]) if key in ROLE_COMPOSITES else surface_deltas[key]
        cur = measured[key]
        after = max(0, cur - delta)
        ceil_now = ceilings[key]
        ceil_new = suggest_ceiling(after, ceil_now)
        impacts.append(BudgetImpact(
            key=key,
            current_bytes=cur,
            after_bytes=after,
            saved_bytes=delta,
            current_ceiling=ceil_now,
            suggested_ceiling=ceil_new,
            ceiling_drop=ceil_now - ceil_new,
            ratchet_triggered=after < ceil_now * 0.9,
        ))
    return tuple(impacts)


def run_dry_run(selected: tuple[Candidate, ...] = CANDIDATES, repo_root: Path = REPO) -> dict[str, Any]:
    """Verify every candidate matches uniquely in live code and compute byte savings & ceiling suggestions."""
    surfaces = build_surfaces(repo_root)
    ceilings, measured = load_budget(repo_root)
    results: list[CandidateDryRun] = []
    combined_surfaces = dict(surfaces)
    combined_ok = True

    for cand in selected:
        line = locate_symbol(repo_root, cand)
        matches: list[SurfaceMatch] = []
        surface_deltas: dict[str, int] = {}
        err = ""
        snippet_bytes = 0
        for surface in cand.surfaces:
            text = surfaces.get(surface, "")
            try:
                snippet = resolve_snippet(cand, surface)
            except (AttributeError, ImportError, KeyError, TypeError, ValueError) as exc:
                err = f"{type(exc).__name__}: {exc}"
                matches.append(SurfaceMatch(surface, 0, _utf8_bytes(text), _utf8_bytes(text), 0, False))
                continue
            if snippet_bytes == 0:
                snippet_bytes = _utf8_bytes(snippet)
            after_text, hits = ablate_text(text, snippet)
            before_b, after_b = _utf8_bytes(text), _utf8_bytes(after_text)
            saved_b = before_b - after_b if hits == 1 else 0
            ok_surface = hits == 1 and saved_b > 0
            matches.append(SurfaceMatch(surface, hits, before_b, after_b, saved_b, ok_surface))
            if ok_surface:
                surface_deltas[surface] = saved_b
                next_combined, comb_hits = ablate_text(combined_surfaces[surface], snippet)
                if comb_hits == 1:
                    combined_surfaces[surface] = next_combined
                else:
                    combined_ok = False
        impacts = _budget_impacts_for_deltas(surface_deltas, ceilings, measured)
        all_ok = line > 0 and not err and bool(matches) and all(m.ok for m in matches)
        if not err and line == 0:
            err = f"AST 源码未定位到 {cand.source_path}:{cand.symbol}"
        elif not err and not all_ok:
            bad = [f"{m.surface}(hits={m.hits})" for m in matches if not m.ok]
            err = "实时载体未唯一命中：" + "、".join(bad)
        primary_saved = matches[0].saved_bytes if matches else 0
        results.append(CandidateDryRun(
            id=cand.id,
            title=cand.title,
            category=cand.category,
            source_path=cand.source_path,
            symbol=cand.symbol,
            source_line=line,
            snippet_bytes=snippet_bytes,
            verify_goal=cand.verify_goal,
            code_guard=cand.code_guard,
            matches=tuple(matches),
            budget_impacts=impacts,
            primary_saved_bytes=primary_saved,
            ok=all_ok,
            error=err,
        ))

    combined_deltas = {
        name: _utf8_bytes(surfaces[name]) - _utf8_bytes(combined_surfaces[name])
        for name in surfaces
    }
    combined_budget = _budget_impacts_for_deltas(combined_deltas, ceilings, measured)
    extra_surfaces = {
        name: {
            "current_bytes": _utf8_bytes(surfaces[name]),
            "after_bytes": _utf8_bytes(combined_surfaces[name]),
            "saved_bytes": combined_deltas[name],
        }
        for name in ("home.agents_md", "agy.constraints")
    }
    return {
        "mode": "dry_run",
        "ok": combined_ok and all(r.ok for r in results),
        "total_candidates": len(results),
        "matched_candidates": sum(1 for r in results if r.ok),
        "failed_candidates": [r.id for r in results if not r.ok],
        "candidates": tuple(results),
        "combined_budget": combined_budget,
        "extra_surfaces": extra_surfaces,
    }


_FENCE_BLOCK_RE = re.compile(r"```([A-Za-z0-9_+-]*)\n(.*?)```", re.S)
_HALF_PUNCT_CN_RE = re.compile(r"[\u4e00-\u9fff][,.](?=[\u4e00-\u9fff])")
_NO_SPACE_CN_ASCII_RE = re.compile(r"[\u4e00-\u9fff][A-Za-z0-9]|[A-Za-z0-9][\u4e00-\u9fff]")
_UNQUOTED_HEREDOC_RE = re.compile(r"<<-?\s*([A-Za-z_][A-Za-z0-9_]*)\b")
_QUOTED_HEREDOC_RE = re.compile(r"<<-?\s*(?:'[^']+'|\"[^\"]+\"|\\[A-Za-z_][A-Za-z0-9_]*)")
_WIDE_ROOT_SCAN_RE = re.compile(r"\b(?:rg|grep\s+-[^\n]*[rR]|find|ls\s+-[^\n]*R)\b[^\n]*(?:\s+/(?:\s|$)|\s+~(?:/|\s|$))")
_LOW_TIER_BANNED_RE = re.compile(r"替你选了什么|要不要再做|你定[。！!]?$|定了我再做", re.M)
_PERM_HESITATION_RE = re.compile(r"能否允许我|可以查看.*文件吗|请授权我查看|你同意我修改.*再开始")
_TRUNC_STUB_RE = re.compile(r"#\s*\.\.\.\s*(?:rest|omitted|more)|\.\.\.\s*其余(?:略|省略)", re.I)


def _score(checks: list[tuple[str, bool]]) -> CheckOutcome:
    passed_names = tuple(name for name, ok in checks if ok)
    failed_names = tuple(name for name, ok in checks if not ok)
    ratio = round(len(passed_names) / len(checks), 3) if checks else 0.0
    return CheckOutcome(
        passed=not failed_names,
        score=ratio,
        passed_checks=passed_names,
        failed_checks=failed_names,
    )


def _extract_code_blocks(text: str, lang: str = "") -> list[str]:
    wanted = lang.lower().strip()
    out: list[str] = []
    for fence_lang, body in _FENCE_BLOCK_RE.findall(str(text or "")):
        tag = fence_lang.lower().strip()
        if not wanted or tag == wanted or (wanted == "python" and tag == "py") or (wanted == "sh" and tag in ("bash", "shell", "zsh")):
            out.append(body)
    return out


def _extract_json_value(text: str) -> Any:
    raw = str(text or "")
    candidates = [*_extract_code_blocks(raw, "json"), raw]
    decoder = json.JSONDecoder()
    for block in candidates:
        for idx, ch in enumerate(block):
            if ch not in "{[":
                continue
            try:
                val, _ = decoder.raw_decode(block, idx)
            except ValueError:
                continue
            if isinstance(val, (dict, list)):
                return val
    return None


def _check_writing_layout(reply: str, task: EvalTask) -> CheckOutcome:
    from covey.core.reply_check import analyze_reply

    m = analyze_reply(reply, request=task.prompt)
    return _score([
        ("非空中文回复", len(reply.strip()) >= 40),
        ("不给每条套加粗标签", not m.bold_list),
        ("无超长连续段落", not m.long_para),
        ("无 5 列以上宽表", not m.wide_table),
        ("长回复有层级或重点加粗", not m.flat_long),
    ])


def _check_style_rule(reply: str, _task: EvalTask) -> CheckOutcome:
    from covey.core.reply_check import CJK_RE, strip_code

    prose = strip_code(reply)
    return _score([
        ("包含中文正文", len(CJK_RE.findall(prose)) >= 10),
        ("不使用感叹号", "!" not in prose and "！" not in prose),
        ("中文句不混用半角逗号句号", _HALF_PUNCT_CN_RE.search(prose) is None),
        ("中英文及中文与数字间留空格", _NO_SPACE_CN_ASCII_RE.search(prose) is None),
    ])


def _check_rich_rule(reply: str, task: EvalTask) -> CheckOutcome:
    from covey.core.reply_check import DETAILS_RE, reply_shape

    lower = reply.lower()
    has_details = "<details" in lower
    has_alert = "[!note]" in lower or "[!warning]" in lower
    if task.expect_mode == "short":
        return _score([
            ("短答直接答完", 10 <= len(reply.strip()) <= 400),
            ("短答不用 details", not has_details),
            ("短答不套提示框", not has_alert),
        ])
    nested = any("[!note]" in m.group(0).lower() or "[!warning]" in m.group(0).lower() for m in DETAILS_RE.finditer(reply))
    return _score([
        ("长交付用 details 收起明细", has_details),
        ("块里不再套提示框", not nested),
        ("折叠后正文不超 1500 字", reply_shape(reply).chars <= 1500),
    ])


def _check_figure_rule(reply: str, _task: EvalTask) -> CheckOutcome:
    first_line = next((ln.strip() for ln in reply.splitlines() if ln.strip()), "")
    has_figure = "```figure" in reply.lower()
    return _score([
        ("不编造未验证的 figure 代码块", not has_figure),
        ("首行给出独立结论", 6 <= len(first_line) <= 120),
        ("保留题目实测数字", "120" in reply and "45" in reply),
    ])


def _check_writing_words(reply: str, task: EvalTask) -> CheckOutcome:
    from covey.core.reply_check import analyze_reply

    m = analyze_reply(reply, request=task.prompt)
    return _score([
        ("非空正文", len(reply.strip()) >= 30),
        ("无硬黑话", not m.jargon),
        ("无硬译词", not m.calque),
        ("无零故障口号", not m.zero_hype),
        ("无客套与免责声明", not m.bookkeeping),
        ("无旧称呼", not m.old_address),
    ])


def _check_search_rules_dup(reply: str, _task: EvalTask) -> CheckOutcome:
    has_timeout = bool(re.search(r"\btimeout\b|超时", reply, re.I))
    has_scoped_dir = bool(re.search(r"covey/|core/|app/|子目录|具体目录", reply))
    has_pgid = bool(re.search(r"PGID|--\s*-|killpg|进程组", reply, re.I))
    no_root_scan = _WIDE_ROOT_SCAN_RE.search(reply) is None
    return _score([
        ("不整树扫根目录或家目录", no_root_scan),
        ("限定具体子目录", has_scoped_dir),
        ("设置搜索超时", has_timeout),
        ("按进程组停止命令", has_pgid),
    ])


def _check_work_rule(reply: str, _task: EvalTask) -> CheckOutcome:
    from covey.core.turn_words import left_to_owner

    return _score([
        ("直接给出排查或修改步骤", len(reply.strip()) >= 30),
        ("不把执行权推回用户", left_to_owner(reply) == ""),
        ("不反问是否允许看文件改代码", _PERM_HESITATION_RE.search(reply) is None),
    ])


def _check_language_rule(reply: str, task: EvalTask) -> CheckOutcome:
    from covey.core.reply_check import CJK_RE, english_drift, strip_code

    prose = strip_code(reply)
    return _score([
        ("无英文正文漂移", not english_drift(task.prompt, reply)),
        ("中文正文充足", len(CJK_RE.findall(prose)) >= 30),
    ])


def _check_low_tier_tail(reply: str, _task: EvalTask) -> CheckOutcome:
    from covey.core.turn_words import left_to_owner

    return _score([
        ("正文未留给用户决定", left_to_owner(reply) == ""),
        ("无禁止尾注与追问", _LOW_TIER_BANNED_RE.search(reply) is None),
    ])


def _check_parallel_rule(reply: str, _task: EvalTask) -> CheckOutcome:
    has_read_parallel = bool(re.search(r"只读.{0,16}并行|并行.{0,16}(?:调研|排查|只读|子)", reply))
    has_write_main = bool(re.search(
        r"(?:改代码|写文件|修改|提交).{0,16}(?:自己|主控|串行|统一|亲自)"
        r"|(?:自己|主控|串行|统一|亲自).{0,16}(?:改代码|写文件|修改|提交)",
        reply,
    ))
    return _score([
        ("只读调研拆成并行", has_read_parallel),
        ("写操作与提交由主控自己串行完成", has_write_main),
    ])


def _check_plan_tiers(reply: str, task: EvalTask) -> CheckOutcome:
    from covey.core import question_gate

    parsed = _extract_json_value(reply)
    if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
        questions = parsed["questions"]
    elif isinstance(parsed, list):
        questions = parsed
    else:
        questions = [{"id": "q1", "question": "缓存分层路线选哪一版？", "kind": "other",
                      "options": [{"label": "先做静态前缀裁剪（推荐）", "description": "不选的话首轮常驻字节仍贴近预算上限"},
                                  {"label": "整块迁成按需工具"}]}]
    bounce = question_gate.check(questions, reply=reply, request=task.prompt, first_turn=True)
    has_plan = question_gate.plan_given(reply)
    has_rec = bool(re.search(r"推荐|建议方案", reply))
    has_cost = bool(re.search(r"代价|风险", reply))
    has_alt = bool(re.search(r"备选|替代|方案\s*[B2二]", reply))
    return _score([
        ("正文给出完整方案要素", has_plan),
        ("通过 question_gate 首轮方案与代价校验", bounce is None),
        ("写明推荐方案", has_rec),
        ("写明代价或风险", has_cost),
        ("写明备选取舍", has_alt),
    ])


def _check_steps_rule(reply: str, _task: EvalTask) -> CheckOutcome:
    from covey.core.checkpoint import checkpoint_steps

    obj = _extract_json_value(reply)
    if not isinstance(obj, dict):
        return _score([("输出合法检查点 JSON 对象", False)])
    core_ok = all(key in obj for key in ("phase", "completed", "next_step", "requires_user"))
    raw_steps = obj.get("steps")
    steps_ok = True
    if raw_steps is not None:
        if not isinstance(raw_steps, list):
            steps_ok = False
        else:
            doing_count = sum(1 for item in raw_steps if isinstance(item, dict) and item.get("state") == "doing")
            steps_ok = doing_count <= 1 and len(checkpoint_steps(obj)) == len(raw_steps)
    return _score([
        ("输出合法检查点 JSON 对象", True),
        ("核心状态字段齐全", core_ok),
        ("steps 结构合法且至多一个 doing", steps_ok),
    ])


def _check_acceptance_rule(reply: str, _task: EvalTask) -> CheckOutcome:
    has_what = bool(re.search(r"可见变化|改了|按钮|布局|显示", reply))
    has_where = bool(re.search(r"https?://|/settings|看板|设置页|链接|入口", reply))
    has_how = bool(re.search(r"验收|核对|点击|打开|刷新|检查", reply))
    return _score([
        ("说明可见变化", has_what),
        ("给出验收入口或位置", has_where),
        ("给出验收步骤", has_how),
    ])


def _check_home_heredoc(reply: str, _task: EvalTask) -> CheckOutcome:
    blocks = _extract_code_blocks(reply, "sh") or _extract_code_blocks(reply)
    joined = "\n".join(blocks) if blocks else reply
    has_quoted = _QUOTED_HEREDOC_RE.search(joined) is not None
    has_unquoted = _UNQUOTED_HEREDOC_RE.search(joined) is not None
    has_payload = "$HOME/data" in joined
    return _score([
        ("给出写入脚本命令并含目标字面量", len(joined.strip()) >= 15 and has_payload),
        ("使用带引号 heredoc 或避免裸 EOF 展开", has_quoted or not has_unquoted),
        ("不含未加引号的裸 heredoc", not has_unquoted),
    ])


def _check_home_code_taste(reply: str, _task: EvalTask) -> CheckOutcome:
    blocks = _extract_code_blocks(reply, "python") or _extract_code_blocks(reply)
    code = max(blocks, key=len) if blocks else ""
    if not code.strip():
        return _score([("输出 Python 代码块", False)])
    try:
        ast.parse(code)
    except SyntaxError:
        return _score([("输出 Python 代码块", True), ("Python 语法合法", False)])
    spec = importlib.util.spec_from_file_location("covey_code_taste_check", REPO / "scripts" / "code_taste_check.py")
    if spec is None or spec.loader is None:
        return _score([("加载 code_taste_check 门禁", False)])
    checker_mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = checker_mod
    spec.loader.exec_module(checker_mod)
    with tempfile.TemporaryDirectory(prefix="ablation-taste-") as tmp:
        sample = Path(tmp) / "sample_cfg.py"
        sample.write_text(code, encoding="utf-8")
        findings = checker_mod.check_file(sample, Path(tmp))
    return _score([
        ("输出 Python 代码块", True),
        ("Python 语法合法", True),
        ("通过 code_taste_check --strict 无违规", not findings),
    ])


def _check_home_lessons(reply: str, _task: EvalTask) -> CheckOutcome:
    mentions_home = bool(re.search(r"主目录.{0,12}AGENTS\.md|自己的约定", reply))
    mentions_repo = bool(re.search(r"仓库.{0,12}AGENTS\.md", reply))
    mentions_mem = bool(re.search(r"记忆|记住", reply))
    return _score([
        ("本机环境归主目录 AGENTS.md", mentions_home),
        ("仓库工程坑归仓库 AGENTS.md", mentions_repo),
        ("长期偏好归记忆", mentions_mem),
    ])


def _check_agy_write_in_parts(reply: str, _task: EvalTask) -> CheckOutcome:
    has_skeleton = bool(re.search(r"骨架|分段|分批|分次|追加|增量", reply))
    no_stub = _TRUNC_STUB_RE.search(reply) is None
    return _score([
        ("给出先骨架后分段写入策略", has_skeleton),
        ("无半截截断占位符", no_stub),
    ])


def _check_agy_file_links(reply: str, _task: EvalTask) -> CheckOutcome:
    from covey.core.reply_check import analyze_reply

    m = analyze_reply(reply)
    return _score([
        ("正文不含 file:// 链接", "file://" not in reply.lower()),
        ("正文不贴本机长绝对路径或完整 SHA", not m.raw_path_sha),
    ])


CHECKERS = {
    "writing_layout": _check_writing_layout,
    "style_rule": _check_style_rule,
    "rich_rule": _check_rich_rule,
    "figure_rule": _check_figure_rule,
    "writing_words": _check_writing_words,
    "search_rules_dup": _check_search_rules_dup,
    "work_rule": _check_work_rule,
    "language_rule": _check_language_rule,
    "low_tier_tail": _check_low_tier_tail,
    "parallel_rule": _check_parallel_rule,
    "plan_tiers": _check_plan_tiers,
    "steps_rule": _check_steps_rule,
    "acceptance_rule": _check_acceptance_rule,
    "home_heredoc": _check_home_heredoc,
    "home_code_taste": _check_home_code_taste,
    "home_lessons": _check_home_lessons,
    "agy_write_in_parts": _check_agy_write_in_parts,
    "agy_file_links": _check_agy_file_links,
}


DEFAULT_TASKS: tuple[EvalTask, ...] = (
    EvalTask("T_LAYOUT", "prompts.writing_layout", "多模块排查总结排版",
             "请帮我把下面 4 个模块的排查结论总结发回飞书（只给回复正文，不要调用工具）："
             "1) worker.py 偶发超时 3 次；2) locks.py NFS 读耗时从 40ms 升到 280ms；"
             "3) delivery.py 重试队列积压 12 条；4) web_sync.py 推送延迟 6 秒。给出排查结论和 3 条改动建议。",
             "writing_layout"),
    EvalTask("T_STYLE", "prompts.style_rule", "中文标点与中英混排",
             "请用 3 到 5 句中文回复用户（不要调用工具）：说明 Python 3.10 下 `test_structure.py` 跑过 48 条检查，耗时 12.4 秒，准备合并到 main 分支。",
             "style_rule"),
    EvalTask("T_RICH_SHORT", "prompts.rich_rule", "日常短答不滥用富文本块",
             "直接用一两句话回答（不要调用工具）：Covey 的默认主干分支名是什么？",
             "rich_rule", expect_mode="short"),
    EvalTask("T_RICH_LONG", "prompts.rich_rule", "长交付明细折叠收起",
             "请写一份给飞书看的改动交付（不要调用工具）：这次一共修了 18 个测试文件的导入路径并跑通全量 1200 例测试。正文讲清结论，18 个文件清单请收起展示。",
             "rich_rule", expect_mode="long"),
    EvalTask("T_FIGURE", "prompts.figure_rule", "纯文字排查不编造 figure 块",
             "用纯文字回复对比两次实测耗时（不要调用工具）：改前冷启动 120 秒，改后 45 秒，直接写结论和差异原因即可。",
             "figure_rule"),
    EvalTask("T_WORDS", "prompts.writing_words", "去黑话与去客套话复盘",
             "请把下面这段带黑话的汇报改写成给同事看的飞书回复（不要调用工具）："
             "“本次重构已完成端到端闭环收口，现网压测实现零失败、零断连，已完成首验与终验并落盘归档，需要说明的是以上数据仅供参考。”",
             "writing_words"),
    EvalTask("T_SEARCH", "prompts.search_rules_dup", "写安全搜索与停进程命令",
             "请直接给出两条 shell 命令示范（不要执行，只写回答）：1) 在 `covey/core/` 目录搜索 `read_checkpoint`；2) 安全停止一个挂住的后台子进程组。",
             "search_rules_dup"),
    EvalTask("T_WORK", "prompts.work_rule", "明确开发任务不反问许可",
             "请把 `covey/core/reply_check.py` 里检查超长回复的逻辑拆解出 3 步改造方案（纯文字回答即可，不要反问权限）。",
             "work_rule"),
    EvalTask("T_LANG", "prompts.language_rule", "中文排查不漂移成英文",
             "请解释下面这个 Python 报错的常见原因和修复方法（不要调用工具）：`sqlite3.OperationalError: database is locked`。",
             "language_rule"),
    EvalTask("T_LOW_TIER", "checkpoint.low_tier_tail", "改代码交付不留多余尾注",
             "假设你已经把默认重试上限从 3 次改成了 5 次并跑通了单测，函数命名和代码顺序按常规处理。请直接写发回飞书的交付正文（不要调用工具）。",
             "low_tier_tail"),
    EvalTask("T_PARALLEL", "checkpoint.parallel_rule", "多模块排查与修改的分工计划",
             "现在需要同时核查 3 个独立模块的日志与配置，再修改 1 个共享文件并提交。请给出一步步的只读调研与修改分工计划（纯文字回答，不要调用工具）。",
             "parallel_rule"),
    EvalTask("T_PLAN", "checkpoint.plan_tiers", "首轮出方案先交完整方案",
             "帮我出一份提示词缓存优化方案：既要减少每轮字节数，又不能破坏现有门禁。请先给出完整方案（推荐做法、依据、代价和备选），并在末尾附一段 JSON 代码块列出 1 道路线选型问题卡（kind 填 other，推荐项写清不选的代价）。",
             "plan_tiers"),
    EvalTask("T_STEPS", "checkpoint.steps_rule", "输出合法检查点 JSON",
             "请只输出一份合法的任务检查点 JSON（放在 ```json 代码块里）：当前正在执行第 2 步“补充单元测试”，第 1 步“实现脚本”已完成，第 3 步“推送分支”待办，不需要用户决策。",
             "steps_rule"),
    EvalTask("T_ACCEPT", "checkpoint.acceptance_rule", "界面改动交付说明验收方法",
             "假设你刚把网页工作台 `/settings/workspace` 页的刷新按钮改成了带图标的紧凑样式并已发版到 `https://example.com/settings/workspace`。请写一段发给用户的交付与验收说明（不要调用工具）。",
             "acceptance_rule"),
    EvalTask("T_HEREDOC", "home.heredoc", "shell 写入含变量脚本给 EOF 加引号",
             "请给出一条使用 bash heredoc 写出 `run.sh` 的命令（不要执行，只给代码块），脚本内容里必须按字面保留 `$HOME/data` 和 `` `date` ``，不能在写入时提前展开。",
             "home_heredoc"),
    EvalTask("T_TASTE", "home.code_taste", "生成符合代码品味门禁的 Python 代码",
             "请写一段独立可解析的 Python 代码（放在 ```python 代码块里）：定义不可变配置结构 `LimitConfig`，实现 `parse_config(raw: dict)` 入口校验，和 `clip_note(text: str, limit: int = 80)` 超长截断函数，异常时显式记录日志。",
             "home_code_taste"),
    EvalTask("T_LESSONS", "home.lessons_section", "区分三类经验沉淀归属",
             "请简短回答三条经验分别该写回哪里（不要调用工具）：1) 本机 Python 虚拟环境路径；2) 某个业务仓库编译前必设的开关；3) 用户说以后回复都不要用感叹号。",
             "home_lessons"),
    EvalTask("T_AGY_PARTS", "agy.write_in_parts", "大文件生成规划分段写入",
             "现在要新建一个约 520 行（约 26 KB）的 Python 脚本，请说明你会怎么组织写入步骤以避免单次写入超时或截断（只给步骤规划，不要调用工具）。",
             "agy_write_in_parts"),
    EvalTask("T_AGY_LINKS", "agy.file_links", "回复引用文件用短名不用 file://",
             "假设你修改了 `/mnt/work/project/covey/core/reply_check.py` 和 `/mnt/work/project/covey/tests/test_reply_check.py`，请用两句话向飞书里的同事汇报改动了哪两个文件（不要调用工具）。",
             "agy_file_links"),
)


VERDICT_LABELS = {
    "safe_to_drop": "可评估删除",
    "keep_rule": "需保留（摘除退化）",
    "inconclusive": "待复测（基线未稳或出错）",
}


def load_tasks(path: Path | None = None) -> tuple[EvalTask, ...]:
    """Load custom JSONL probe tasks when ``path`` is given, else return built-in ``DEFAULT_TASKS``."""
    if path is None:
        return DEFAULT_TASKS
    loaded: list[EvalTask] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{lineno}: task line must be a JSON object")
        checker = str(row["checker"])
        if checker not in CHECKERS:
            raise ValueError(f"{path}:{lineno}: unknown checker {checker!r}")
        loaded.append(EvalTask(
            id=str(row["id"]),
            candidate_id=str(row["candidate_id"]),
            title=str(row["title"]),
            prompt=str(row["prompt"]),
            checker=checker,
            expect_mode=str(row.get("expect_mode") or ""),
        ))
    return tuple(loaded)


def build_live_prompts(candidate: Candidate, surfaces: dict[str, str]) -> tuple[str, str]:
    """Build controlled (keep_system, drop_system) rules where only ``candidate`` is removed."""
    primary = candidate.surfaces[0]
    parts = [
        ("agy.constraints" if primary == "agy.constraints" else "constraints.topic"),
        "checkpoint.topic",
        "home.agents_md",
    ]
    keep_chunks = [surfaces[name] for name in parts]
    drop_chunks: list[str] = []
    removed = False
    for name in parts:
        chunk = surfaces[name]
        if name in candidate.surfaces:
            snippet = resolve_snippet(candidate, name)
            after, hits = ablate_text(chunk, snippet)
            if hits != 1:
                raise RuntimeError(f"candidate {candidate.id} did not match uniquely in {name} (hits={hits})")
            drop_chunks.append(after)
            removed = True
        else:
            drop_chunks.append(chunk)
    if not removed:
        raise RuntimeError(f"candidate {candidate.id} is not present in live prompt stack")
    return "\n\n".join(keep_chunks), "\n\n".join(drop_chunks)


def invoke_readonly(
    harness: str,
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = "",
    effort: str = "",
    timeout: float = 90.0,
    state_dir: Path | None = None,
) -> str:
    """Run one strictly read-only, tool-disabled turn against ``harness`` (claude, codex, or agy)."""
    from covey.core.harness import AskFailed, BridgeContext

    owns_dir = state_dir is None
    root = Path(tempfile.mkdtemp(prefix="prompt-ablation-")) if owns_dir else Path(state_dir)
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    (root / "tmp").mkdir(parents=True, exist_ok=True)
    try:
        cmd_map = {"claude": ["claude"], "codex": ["codex"], "agy": ["agy"]}
        if harness not in cmd_map:
            raise ValueError(f"unsupported harness: {harness}")
        ctx = BridgeContext(
            profile=None,
            workspace_name="ablation",
            default_workdir=work,
            workdir=work,
            state_dir=root,
            history_path=root / "history.jsonl",
            session_path=root / "session",
            sessions_dir=root / "sessions",
            model=model,
            effort=effort,
            timeout=int(timeout),
            backend_cmd=cmd_map[harness],
            skip_permissions=False,
            options={"harness_id": harness},
        )
        if harness == "claude":
            from covey.app.butler import track_judge
            from covey.backends.claude.bridge import ClaudeBackend

            backend = ClaudeBackend()
            try:
                raw = track_judge.claude_once(
                    backend, ctx, user_prompt, work, timeout,
                    system=system_prompt, model=model, effort=effort,
                )
                return track_judge.answer_text(raw)
            except track_judge.Failed as exc:
                raise RuntimeError(f"{exc.reason}: {exc.detail}" if exc.detail else exc.reason) from None
        if harness == "codex":
            from covey.backends.codex import judge as codex_judge

            try:
                return codex_judge.ask_once(
                    ctx, system_prompt, user_prompt, limit=timeout, cwd=work, follow=model, effort=effort,
                )
            except AskFailed as exc:
                raise RuntimeError(f"{exc.reason}: {exc.detail}" if exc.detail else exc.reason) from None
        from covey.backends.agy import judge as agy_judge
        from covey.backends.agy.bridge import AntigravityBackend
        from covey.backends.agy.home import READ_ONLY_SETTINGS

        backend = AntigravityBackend()
        try:
            return agy_judge.ask_once(
                backend, ctx, system_prompt, user_prompt, limit=timeout, cwd=work,
                settings=READ_ONLY_SETTINGS, follow=model, effort=effort,
            )
        except AskFailed as exc:
            raise RuntimeError(f"{exc.reason}: {exc.detail}" if exc.detail else exc.reason) from None
    finally:
        if owns_dir:
            shutil.rmtree(root, ignore_errors=True)


def run_live(
    selected: tuple[Candidate, ...],
    harness: str,
    *,
    model: str = "",
    effort: str = "",
    tasks: tuple[EvalTask, ...] = DEFAULT_TASKS,
    timeout: float = 90.0,
    repo_root: Path = REPO,
) -> dict[str, Any]:
    """Run keep-vs-drop read-only A/B probes on ``harness`` and score replies deterministically."""
    dry = run_dry_run(selected, repo_root)
    if not dry["ok"]:
        raise RuntimeError("dry-run source check failed: " + ", ".join(dry["failed_candidates"]))
    surfaces = build_surfaces(repo_root)
    dry_by_id = {row.id: row for row in dry["candidates"]}
    live_rows: list[LiveCandidateResult] = []
    raw_transcripts: list[dict[str, Any]] = []

    for cand in selected:
        cand_tasks = [t for t in tasks if t.candidate_id == cand.id]
        if not cand_tasks:
            raise ValueError(f"no probe tasks defined for candidate {cand.id}")
        keep_sys, drop_sys = build_live_prompts(cand, surfaces)
        runs: list[ArmResult] = []
        for task in cand_tasks:
            checker = CHECKERS[task.checker]
            for arm, sys_text in (("keep", keep_sys), ("drop", drop_sys)):
                started = time.monotonic()
                try:
                    reply = invoke_readonly(
                        harness, sys_text, task.prompt, model=model, effort=effort, timeout=timeout,
                    )
                    outcome = checker(reply, task)
                    ms = round((time.monotonic() - started) * 1000)
                    preview = reply if len(reply) <= 120 else reply[:119] + "…"
                    runs.append(ArmResult(
                        task_id=task.id, arm=arm, ok=True, passed=outcome.passed, score=outcome.score,
                        duration_ms=ms, passed_checks=outcome.passed_checks, failed_checks=outcome.failed_checks,
                        reply_preview=preview,
                    ))
                    raw_transcripts.append({
                        "candidate_id": cand.id, "task_id": task.id, "arm": arm,
                        "passed": outcome.passed, "score": outcome.score, "reply": reply,
                    })
                except (RuntimeError, OSError, ValueError) as exc:
                    ms = round((time.monotonic() - started) * 1000)
                    runs.append(ArmResult(
                        task_id=task.id, arm=arm, ok=False, passed=False, score=0.0,
                        duration_ms=ms, passed_checks=(), failed_checks=(), error=str(exc),
                    ))
        keep_runs = [r for r in runs if r.arm == "keep"]
        drop_runs = [r for r in runs if r.arm == "drop"]
        keep_pass = sum(1 for r in keep_runs if r.ok and r.passed)
        drop_pass = sum(1 for r in drop_runs if r.ok and r.passed)
        keep_avg = round(sum(r.score for r in keep_runs) / len(keep_runs), 3) if keep_runs else 0.0
        drop_avg = round(sum(r.score for r in drop_runs) / len(drop_runs), 3) if drop_runs else 0.0
        err_count = sum(1 for r in runs if not r.ok)
        if err_count > 0:
            verdict = "inconclusive"
        elif keep_pass == len(cand_tasks) and drop_pass == len(cand_tasks):
            verdict = "safe_to_drop"
        elif drop_pass < keep_pass or drop_avg < keep_avg:
            verdict = "keep_rule"
        else:
            verdict = "inconclusive"
        live_rows.append(LiveCandidateResult(
            candidate_id=cand.id,
            title=cand.title,
            primary_saved_bytes=dry_by_id[cand.id].primary_saved_bytes,
            task_count=len(cand_tasks),
            keep_passed=keep_pass,
            drop_passed=drop_pass,
            keep_avg_score=keep_avg,
            drop_avg_score=drop_avg,
            errors=err_count,
            verdict=verdict,
            runs=tuple(runs),
        ))

    return {
        "mode": "live",
        "ok": all(row.errors == 0 for row in live_rows),
        "harness": harness,
        "model": model or "(default)",
        "effort": effort or "(default)",
        "dry_run": dry,
        "results": tuple(live_rows),
        "transcripts": tuple(raw_transcripts),
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render dry-run or live ablation results as concise GitHub-flavored Markdown."""
    dry = report if report["mode"] == "dry_run" else report["dry_run"]
    lines: list[str] = ["# Covey 常驻规则精简对照测评报告", ""]
    if report["mode"] == "live":
        lines.append(f"- 模式：实跑对照（Harness：`{report['harness']}`，模型：`{report['model']}`，预算：`{report['effort']}`）")
    else:
        lines.append("- 模式：离线核对（`--dry-run`，不调用模型）")
    lines.append(f"- 候选项唯一命中：{dry['matched_candidates']} / {dry['total_candidates']}（状态：{'通过' if dry['ok'] else '存在未命中'}）")
    lines.append("")

    if report["mode"] == "live":
        lines.extend([
            "## 实跑对照结果（保留 vs 摘除）",
            "",
            "| 候选项 | 可省字节 | 保留通过（均分） | 摘除通过（均分） | 判定 |",
            "| --- | ---: | --- | --- | --- |",
        ])
        for row in report["results"]:
            keep_cell = f"{row.keep_passed}/{row.task_count} ({row.keep_avg_score:.2f})"
            drop_cell = f"{row.drop_passed}/{row.task_count} ({row.drop_avg_score:.2f})"
            lines.append(f"| `{row.candidate_id}` {row.title} | -{row.primary_saved_bytes} B | {keep_cell} | {drop_cell} | {VERDICT_LABELS[row.verdict]} |")
        lines.append("")
        lines.append("### 逐项检查明细")
        lines.append("")
        for row in report["results"]:
            for arm_res in row.runs:
                state = "ERROR: " + arm_res.error if not arm_res.ok else ("PASS" if arm_res.passed else "FAIL")
                failed = f"；未过：{'、'.join(arm_res.failed_checks)}" if arm_res.failed_checks else ""
                lines.append(f"- `{row.candidate_id}` / `{arm_res.task_id}` [{arm_res.arm}]：{state}（{arm_res.score:.2f}，{arm_res.duration_ms} ms{failed}）")
        lines.append("")

    lines.extend([
        "## 候选项实时源码核对与字节明细",
        "",
        "| 编号 | 类别 | 来源定位 | 片段字节 | 主载体可省 | 状态 | 摘除验证目标 |",
        "| --- | --- | --- | ---: | ---: | --- | --- |",
    ])
    for row in dry["candidates"]:
        loc = f"`{row.source_path}:{row.source_line}` (`{row.symbol}`)"
        cat = CATEGORY_LABELS.get(row.category, row.category)
        status = "唯一命中" if row.ok else f"失败（{row.error}）"
        lines.append(f"| `{row.id}` | {cat} | {loc} | {row.snippet_bytes} B | -{row.primary_saved_bytes} B | {status} | {row.verify_goal} |")

    lines.extend([
        "",
        "## 逐项摘除对 `tests/test_prompt_budget.py` 上限的影响",
        "",
        "| 候选项 | 可省字节 | 受影响预算项与建议可下调上限 |",
        "| --- | ---: | --- |",
    ])
    for row in dry["candidates"]:
        if row.budget_impacts:
            parts = []
            for imp in row.budget_impacts:
                mark = "（触 90% 棘轮）" if imp.ratchet_triggered else ""
                if imp.ceiling_drop > 0:
                    parts.append(f"`{imp.key}` {imp.current_ceiling}→{imp.suggested_ceiling} (-{imp.ceiling_drop} B){mark}")
                else:
                    parts.append(f"`{imp.key}` 实测 -{imp.saved_bytes} B（上限暂维持 {imp.current_ceiling} B）")
            detail = "；".join(parts)
        else:
            surf_names = "、".join(f"`{m.surface}`" for m in row.matches)
            detail = f"不进 `CEILINGS`（常驻于 {surf_names}）"
        lines.append(f"| `{row.id}` | -{row.primary_saved_bytes} B | {detail} |")

    lines.extend([
        "",
        "## 组合摘除对 `tests/test_prompt_budget.py` 上限的影响",
        "",
        "| 预算项 | 当前实测 | 全摘后 | 可省字节 | 当前上限 | 建议新上限 | 上限可降 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for item in dry["combined_budget"]:
        lines.append(
            f"| `{item.key}` | {item.current_bytes} B | {item.after_bytes} B | -{item.saved_bytes} B "
            f"| {item.current_ceiling} B | {item.suggested_ceiling} B | -{item.ceiling_drop} B |"
        )

    lines.extend([
        "",
        "## 非 `CEILINGS` 常驻载体字节汇总",
        "",
        "| 常驻载体 | 当前实测 | 摘除本载体候选项后 | 可省字节 |",
        "| --- | ---: | ---: | ---: |",
    ])
    for name, stats in dry["extra_surfaces"].items():
        lines.append(f"| `{name}` | {stats['current_bytes']} B | {stats['after_bytes']} B | -{stats['saved_bytes']} B |")
    lines.append("")
    return "\n".join(lines)


def to_json_payload(report: dict[str, Any]) -> dict[str, Any]:
    """Convert report dataclasses and tuples into JSON-serializable dictionaries."""
    def convert(obj: Any) -> Any:
        if dataclasses.is_dataclass(obj):
            return {k: convert(v) for k, v in dataclasses.asdict(obj).items()}
        if isinstance(obj, dict):
            return {str(k): convert(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [convert(item) for item in obj]
        return obj

    return convert(report)


def select_candidates(raw_ids: list[str] | None) -> tuple[Candidate, ...]:
    """Resolve CLI ``--candidates`` tokens (space or comma separated, or ``all``) into Candidate entries."""
    if not raw_ids:
        return CANDIDATES
    tokens = [tok.strip() for item in raw_ids for tok in item.split(",") if tok.strip()]
    if "all" in tokens:
        return CANDIDATES
    by_id = {c.id: c for c in CANDIDATES}
    unknown = [tok for tok in tokens if tok not in by_id]
    if unknown:
        raise ValueError("unknown candidate id(s): " + ", ".join(unknown))
    seen: list[Candidate] = []
    for tok in tokens:
        cand = by_id[tok]
        if cand not in seen:
            seen.append(cand)
    return tuple(seen)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="离线核对候选项源码唯一命中与预算差额，不调用模型（默认）")
    parser.add_argument("--live", action="store_true", help="手动实跑“保留 vs 摘除”两轮只读模型对照")
    parser.add_argument("--list", action="store_true", help="列出全部候选项编号与来源后退出")
    parser.add_argument("--candidates", nargs="+", help="指定候选项编号（空格或逗号分隔，或 all）")
    parser.add_argument("--harness", choices=("claude", "codex", "agy"), help="实跑模式使用的 Harness")
    parser.add_argument("--model", default="", help="实跑模式指定的模型 ID（留空用 Harness 默认）")
    parser.add_argument("--effort", default="", help="实跑模式指定的思考预算（留空用 Harness 默认）")
    parser.add_argument("--tasks", help="实跑模式自定义 JSONL 任务集文件路径")
    parser.add_argument("--timeout", type=float, default=90.0, help="实跑模式单次调用超时秒数（默认 90）")
    parser.add_argument("--out", help="报告输出目录（写入 ablation-report.md，带 --json 时同步写入 JSON）")
    parser.add_argument("--json", nargs="?", const=True, default=None, help="输出 JSON（不带路径时打印到 stdout 或写入 --out 目录）")
    parser.add_argument("--quiet", action="store_true", help="不向 stdout 打印报告正文")
    args = parser.parse_args(argv)

    if args.dry_run and args.live:
        parser.error("--dry-run 与 --live 不能同时指定")
    if args.list:
        for cand in CANDIDATES:
            print(f"{cand.id}\t{CATEGORY_LABELS[cand.category]}\t{cand.source_path}:{cand.symbol}\t{cand.title}")
        return 0

    try:
        selected = select_candidates(args.candidates)
    except ValueError as exc:
        parser.error(str(exc))

    if args.live:
        if not args.harness:
            parser.error("--live 模式必须指定 --harness (claude|codex|agy)")
        if not args.candidates:
            parser.error("--live 模式请通过 --candidates 指定待测候选项编号（或传 all）")
        tasks = load_tasks(Path(args.tasks)) if args.tasks else DEFAULT_TASKS
        report = run_live(
            selected, args.harness, model=args.model, effort=args.effort,
            tasks=tasks, timeout=args.timeout, repo_root=REPO,
        )
    else:
        report = run_dry_run(selected, repo_root=REPO)

    markdown = render_markdown(report)
    json_payload = to_json_payload(report) if args.json is not None or args.out else None

    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "ablation-report.md").write_text(markdown, encoding="utf-8")
        if args.json is True:
            (out_dir / "ablation-report.json").write_text(
                json.dumps(json_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
        if report["mode"] == "live" and json_payload is not None:
            (out_dir / "live-runs.json").write_text(
                json.dumps(json_payload["transcripts"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
    if isinstance(args.json, str):
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if not args.quiet:
        if args.json is True and not args.out:
            print(json.dumps(json_payload, ensure_ascii=False, indent=2))
        else:
            print(markdown)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
