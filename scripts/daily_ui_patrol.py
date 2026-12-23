#!/usr/bin/env python3
"""每日 UI 巡检: open the web workbench's 15 key scenes in a headless Chromium at a computer's and two phones' sizes,
light and dark (90 cells), write what is broken on them, cleaned, for the 群日报 to take in (covey/core/health_scan.py
``ui_patrol``; docs/usage.md 群日报), and feed hard defects into UI 品味日炼 (scripts/ui_taste_distill.py).

    <python with Playwright> -B scripts/daily_ui_patrol.py --build /absolute/covey-web --state-dir "$STATE_DIR"
    <python with Playwright> -B scripts/daily_ui_patrol.py --build /absolute/covey-web --out /absolute/patrol.json --shots /absolute/shots

Only the self-hosted page of ``--build`` (web/deploy/selfhost/build.sh's directory, or its dist-selfhost) started on
127.0.0.1 with a throwaway database and made-up data (scripts/web_shots.py: its demo story, its stress fixtures, and
here a question card of long options, forty topics in the long project, stalled mainlines, cross-project ask and plugin
forms): never a page logged in to Feishu or to the hosted app, and nothing of the state directory is pushed or read.
The browser is Playwright's, or the one ./install found (core/browser_env.py), or ``--browser``. Each scene of SCENES
at each of SIZES and THEMES is opened once, measured once it holds still and shot (``<scene>-<size>-<theme>.png``),
and checked for (CHECKS):

- ``page_error``: an uncaught error, a console error, a request to the page's own server that failed or answered 5xx;
- ``overflow``: the page or a part of it scrolls sideways without being marked to, or sticks out of the screen
  (scripts/web_shots.py PROBE's 越界);
- ``button_text``: a button's words stick out of it or are cut without an ellipsis;
- ``contrast``: dark only, words whose contrast with what is under them is below MIN_CONTRAST (MIN_LARGE for large words);
- ``long_list``: a list of LONG_LIST or more items of one kind laid out whole over more than two screens, with no
  control near it to fold it;
- ``italic_ui``: non-code, non-prose UI text rendered with italic or oblique font-style (except preview work tabs);
- ``bad_wrap``: dangling separators at line ends/starts, single-Hanzi split/orphan wraps, mid-word splits, or a narrow
  phone heading squeezed into multiple lines beside a wide nowrap pill;
- ``dup_or_crowd``: verbatim duplication between an expanded disclosure button and its first body line, overlapping or
  edge-crowded positioned labels (e.g. timeline ``nowt`` vs ticks), or timeline topic lanes missing titles;
- ``raw_model_id``: unformatted lowercase model slugs (e.g. ``gpt-6-astra``, ``gemini-4-neon``) leaked in UI copy.

What is kept is cleaned (core/scan_io.py ``redact``) and cut. ``report`` makes the JSON: per (check, scene) one hard
defect with the sizes and themes it showed at, and per check one candidate fix ranked by how much it touches
(``candidates``). It goes to ``<state>/daily-briefings/ui-patrol/<date>.json`` (China's date) with the screenshots in
``ui-patrol/<date>/``, old screenshot folders pruned after KEEP_DAYS, and triggers scripts/ui_taste_distill.py to emit
incremental taste candidates under ``<state>/daily-briefings/ui-taste/``. Exit 0 when it ran, whatever it found; 1 when
the page or the browser did not start (the JSON says so, with nothing checked).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import multiprocessing
import multiprocessing.connection
import os
import re
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

import ui_taste_distill as td  # noqa: E402
import web_shots as ws  # noqa: E402

from covey.core import browser_env, model_names, model_policy, web_sync  # noqa: E402
from covey.core import env as cenv  # noqa: E402
from covey.core.quiet_hours import ZONE  # noqa: E402
from covey.core.scan_io import redact  # noqa: E402

VERSION = 1
FOLDER = Path("daily-briefings") / "ui-patrol"  # Under the state directory; core/health_scan.py UI_PATROL reads it.
KEEP_DAYS = 14  # Screenshot folders older than this are removed; the JSON stays.
LONG_ASK = "b" * 32  # The topic of the question card of long options (``demo_long_question``).
CROWD = 34  # Finished topics added to the long project (``crowd``): with its six, past LONG_LIST on its topics page.
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")  # A screenshot folder's name.
SCENES = {  # name -> (path, what it is called on the card, a conversation page: wait for its turns too)
    "board": ("/", "看板", False),
    "lead": (f"/projects/{ws.STRESS_PID}/chat", "长专项的负责人对话", True),
    "brief": (f"/projects/{ws.STRESS_PID}/brief", "专项简报", False),
    "timeline": (f"/projects/{ws.STRESS_PID}/brief#bo-timeline", "简报脉络图", False),
    "topics": (f"/projects/{ws.STRESS_PID}/topics", "四十个话题的专项", False),
    "question": (f"/topics/{LONG_ASK}", "长选项问题卡", True),
    "answer": (f"/topics/{ws.STRESS_ANSWER}", "宽表回答", True),
    "running": (f"/topics/{ws.STRESS_LONG}", "两百步长命令", True),
    "hall": ("/butler", "管家对话", True),
    "projects": ("/projects", "专项列表", False),
    "search": ("/search?q=%E6%89%8B%E6%9C%BA", "全库搜索", False),
    "config": ("/settings/config", "模型配置", False),
    "autonomy": ("/settings/autonomy", "托管与等待", False),
    "quota": ("/settings/quota", "账号额度", False),
    "plugins": ("/settings/plugins", "插件中心", False),
}
# 场景打开后的确定性交互准备（展开默认折叠的典型态再量），返回是否点中目标按钮
SCENE_PREPARE = {
    "quota": (
        "() => { for (const sec of document.querySelectorAll('[data-testid=quota-source], .mq-sec')) { "
        "if (!sec.textContent.includes('Claude 网关')) continue; "
        "const btn = sec.querySelector('.mq-fold-btn, .mq-sh-trigger'); "
        "if (!btn) continue; "
        "if (btn.getAttribute('aria-expanded') !== 'true') btn.click(); "
        "return true; } return false; }"
    ),
    "lead": "() => { const el = document.querySelector('[data-testid=cross-project-toggle]'); if (!el) return false; el.click(); return true; }",
}
# 准备动作执行后的 DOM 核验：确保目标展开区真的出现，未出现则记入备注且不把该格算作已查
SCENE_PREPARE_CHECK = {
    "quota": (
        "() => [...document.querySelectorAll('[data-testid=quota-source], .mq-sec')].some((sec) => "
        "sec.textContent.includes('Claude 网关') && "
        "Boolean(sec.querySelector('.mq-fold-btn[aria-expanded=\"true\"], .mq-sh-trigger[aria-expanded=\"true\"]')))",
        "Claude 网关明细未展开",
    ),
    "lead": (
        "() => Boolean(document.querySelector('.cross-turn-expanded'))",
        "跨专项征询未展开",
    ),
}
# 全站占位骨架屏与异步载入态：任一可见（排除 KeepAlivePool 隐藏页 .kp-off）都视为页面仍在加载
LOADING_SELECTORS = (
    ".cv.cv-boot, [data-testid=boot-sync-bar], .cv .sync-wait, "
    ".cv .st-skel, .cv .bo-skel-st, .cv .bl-skel-sec, .cv .pj-skel, .cv .pj-skelbox, "
    ".cv .pj-wait, .cv .pg-wait, .cv .wf-wait, .cv .mc-skel, .cv .ws-skel, "
    ".cv .us-skel, .cv .ur-skel, .cv .ad-skeleton, .cv .feed.wait, .cv .feed-wait, "
    ".cv [aria-busy='true']"
)
# 每个主场景必须等到真实内容渲染出来再点击准备动作并量测（桌面 1440 与手机 390/375 双端均成立）
SCENE_READY = {
    "board": ".nb-sec .nb-act, .nb-sec .nb-rows > *, [data-testid=board-decide-section], [data-testid=mobile-lobby] .m-home-sec",
    "lead": "[data-testid=cross-project-toggle]",
    "brief": "[data-testid=brief-status-line]",
    "timeline": "[data-testid=timeline-tracks] .rtl-row, .rtl-tracks .rtl-row",
    "topics": ".m-pjt-card, [data-testid^='project-topic-row-']",
    "question": "[data-testid=question-summary], [data-testid=question-step-tabs], .qc",
    "answer": ".mdt table",
    "running": ".feed .msg, .feed .ps-done-fold, .feed .ps-line",
    "hall": ".feed .msg, .feed .um",
    "projects": ".pl-card, [data-testid=projects-butler-card]",
    "search": "[data-testid=search-hit]",
    "config": ".st-run-v",
    "autonomy": "[data-testid=autonomy-default-level-seg]",
    "quota": "[data-testid=quota-source], .mq-sec",
    "plugins": "[data-testid=plugins-page] .plg-li",
}
# 紧耦合子页按标签核对真实内容渲染完成（若子页地址失效如 no-such-plugin 会因等不到内容而被拦截）
SUBPAGE_READY = {
    "插件详情": "[data-testid=plugin-detail] [data-field-path], [data-testid=plugin-detail] [data-testid=plugin-detail-rows]",
    "设置首页": "[data-testid=settings-home-plugins]",
}
READY_TIMEOUT_MS = 20000
READY_CHECK = """(o) => {
  const shown = (e) => !e.closest('.kp-off') && e.getClientRects().length > 0
    && e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  if ([...document.querySelectorAll(o.loading)].some(shown)) return false;
  if (!o.ready) return true;
  return [...document.querySelectorAll(o.ready)].some(shown);
}"""
# 模型家族保底表，与仓库已有模型定义合并后生成裸模型原名正则，减少新版本发布后的手写漏网
BASE_MODEL_FAMILIES = (
    "claude", "gpt", "gemini", "deepseek", "qwen", "kimi", "glm", "minimax", "grok", "seed", "doubao",
)


def build_raw_model_pattern(repo: Path = REPO) -> tuple[str, list[str]]:
    """合并仓库模型表与内置家族前缀生成裸模型原名正则；任一模型表读失败时退回内置名单并返回备注，不阻断启动。"""
    families = set(BASE_MODEL_FAMILIES)
    notes: list[str] = []
    families.update(k.lower() for k in model_names.BRANDS if k.isascii() and k.isalpha())
    for model_id, _ in model_policy.FALLBACK_MODELS.values():
        head = str(model_id).split("-", 1)[0].lower()
        if head.isalpha() and len(head) >= 3:
            families.add(head)
    ts_path = repo / "web" / "client" / "src" / "cv" / "modelName.ts"
    if ts_path.is_file():
        try:
            ts_text = ts_path.read_text(encoding="utf-8")
            brands_block = re.search(r"const\s+BRANDS\b[^{]*\{([^}]*)\}", ts_text)
            if brands_block:
                families.update(m.lower() for m in re.findall(r"\b([a-z][a-z0-9]{1,15})\s*:", brands_block.group(1)))
        except (OSError, UnicodeDecodeError) as exc:
            notes.append(f"模型表 web/client/src/cv/modelName.ts 读取失败，已退回内置名单：{type(exc).__name__}")
    report_path = repo / "covey" / "app" / "panels" / "report_data.py"
    if report_path.is_file():
        try:
            rep_text = report_path.read_text(encoding="utf-8")
            for token in re.findall(r"\b(GPT|Gemini|DeepSeek|Qwen|Kimi|GLM|MiniMax|Grok|Seed|Doubao)\b", rep_text):
                families.add(token.lower())
        except (OSError, UnicodeDecodeError) as exc:
            notes.append(f"模型表 covey/app/panels/report_data.py 读取失败，已退回内置名单：{type(exc).__name__}")
    backends_dir = repo / "covey" / "backends"
    try:
        bridge_paths = sorted(backends_dir.glob("*/bridge.py")) if backends_dir.is_dir() else []
    except OSError as exc:
        bridge_paths = []
        notes.append(f"模型表目录 covey/backends 扫描失败，已退回内置名单：{type(exc).__name__}")
    for bridge_path in bridge_paths:
        try:
            b_text = bridge_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            notes.append(f"模型表 {bridge_path.relative_to(repo)} 读取失败，已退回内置名单：{type(exc).__name__}")
            continue
        for found in re.findall(r'DEFAULT_MODEL\s*=\s*["\']([a-z][a-z0-9._/-]+)["\']', b_text):
            head = found.rsplit("/", 1)[-1].split("-", 1)[0]
            if head == "ali":
                parts = found.rsplit("/", 1)[-1].split("-")
                head = parts[1] if len(parts) > 1 else ""
            if head.isalpha() and len(head) >= 3:
                families.add(head)
    families.discard("claude")
    ordered = "|".join(re.escape(name) for name in sorted(families, key=lambda s: (-len(s), s)))
    pattern = (
        r"(?<![A-Za-z0-9._/-])"
        r"(?:[a-z][a-z0-9_-]{1,24}/)?"
        r"(?:ali-)?"
        r"(?:"
        r"claude-(?:[a-z][a-z0-9.-]*\d|\d)(?:[a-z0-9.-]*[a-z0-9])?"
        rf"|(?:{ordered})(?:-(?:[a-z]+-)?(?:[vmrk]?\d)|\d)(?:[a-z0-9.-]*[a-z0-9])?"
        r"|o[134]-(?:mini|pro|preview)(?:-[a-z0-9.-]*[a-z0-9])?"
        r")"
        r"(?![A-Za-z0-9_-])"
    )
    return pattern, notes


def raw_model_pattern(repo: Path = REPO) -> str:
    """兼容入口：返回动态生成的裸模型原名正则串。"""
    return build_raw_model_pattern(repo)[0]


RAW_MODEL_RE, _MODEL_PATTERN_NOTES = build_raw_model_pattern(REPO)
# 紧耦合子视图随同主场景一并量测并归入同场景，保持 15 场景 × 3 尺寸 × 2 主题 = 90 格标准矩阵：
# scene -> tuple of (path, label, talk, scope: None | "phone" | "desktop")
SCENE_SUBPAGES = {
    "plugins": (
        ("/settings/plugins/demo-browser", "插件详情", False, None),
        ("/settings", "设置首页", False, "phone"),
    ),
}
EXTRA_DATA_NAMES = ("rail", "quota", "plugins", "assist", "autonomy", "memory", "devices")
SIZES = {  # name -> (Playwright's context options, what it is called on the card)
    "1440x900": ({"viewport": {"width": 1440, "height": 900}}, "电脑"),
    "390x844": ({"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}, "手机 390"),
    "375x844": ({"viewport": {"width": 375, "height": 844}, "is_mobile": True, "has_touch": True}, "手机 375"),
}
THEMES = ("light", "dark")
# check -> (its words on the card, how much a fix of it is worth per place it shows: the candidates' rank)
CHECKS = {
    "page_error": ("页面报错", 3),
    "overflow": ("横向溢出", 3),
    "button_text": ("按钮文字溢出", 2),
    "contrast": ("深色对比度不够", 2),
    "long_list": ("长列表没折叠", 1),
    "italic_ui": ("意外斜体文字", 2),
    "bad_wrap": ("窄屏断词或悬空标点", 2),
    "dup_or_crowd": ("重复首行或标签挤压", 2),
    "raw_model_id": ("裸露模型原名", 2),
}
LONG_LIST = 30
MIN_CONTRAST, MIN_LARGE = 3.0, 2.0
SAMPLES, SAMPLE_CHARS = 3, 80  # Of each hard defect: this many examples, each cut to this many characters.
CANDIDATES = 5
TITLE_CHARS, WHY_CHARS = 60, 160  # core/health_scan.py TITLE_CHARS and NOTE_CHARS.
# What the five checks besides PROBE's 越界 measure on a page that holds still (``o``: LONG_LIST, the contrast floors and
# whether the theme is dark). An element is named by its tag, two classes and its first words (demo words).
_PATROL_TEMPLATE = """(o) => {
  const vw = innerWidth, vh = innerHeight;
  const shown = (e) => e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const cs = (e) => getComputedStyle(e);
  const name = (e) => { const cls = [...e.classList].slice(0, 2).map((c) => '.' + c).join('');
    const words = (e.getAttribute('aria-label') || e.textContent || '').trim().replace(/\\s+/g, ' ');
    return e.tagName.toLowerCase() + cls + (words ? '「' + words.slice(0, 10) + (words.length > 10 ? '…' : '') + '」' : ''); };
  const out = { button_text: [], long_list: [], contrast: [], italic_ui: [], bad_wrap: [], dup_or_crowd: [], raw_model_id: [] };
  const live = (e) => !e.closest('.kp-off') && shown(e);
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();

  // 按钮文字溢出：按钮里每段字的外框越过按钮的边，或按钮自己横着裁掉字；这段字所在的那层（到按钮为止）写了省略号、多行截断的不算
  const cut = (e, top) => { for (let p = e; p; p = p === top ? null : p.parentElement) { const s = cs(p);
    if (s.textOverflow === 'ellipsis' || (s.webkitLineClamp && s.webkitLineClamp !== 'none')) return true; } return false; };
  const BTN = 'button, [role=button], [role=tab], [role=menuitem], [role=option], a.btn';
  for (const b of document.querySelectorAll(BTN)) {
    if (!live(b)) continue; const r = b.getBoundingClientRect();
    if (r.width < 1 || r.height < 1 || r.bottom < 0 || r.top > vh * 3) continue;
    let over = 0; const tw = document.createTreeWalker(b, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) { if (!n.nodeValue.trim() || !shown(n.parentElement) || cut(n.parentElement, b)) continue;
      const range = document.createRange(); range.selectNodeContents(n);
      for (const t of range.getClientRects()) over = Math.max(over, t.right - r.right, r.left - t.left, t.bottom - r.bottom, r.top - t.top); }
    if (over > 2) out.button_text.push(name(b) + ' 字伸出 ' + Math.round(over) + 'px');
    else if (!cut(b, b) && cs(b).overflowX !== 'visible' && b.scrollWidth > b.clientWidth + 2) out.button_text.push(name(b) + ' 字被裁 ' + (b.scrollWidth - b.clientWidth) + 'px'); }

  // 长列表没折叠：同一种的子项（标签加第一个类名）摊开 o.longList 个以上、整块超过两屏，往上两层里没有展开、收起、加载更多这类
  // 折叠按钮（单说“全部”“查看”“更多”的不算，导航、页签、工具栏、菜单里的不算，字多于 40 个的也不算）；对话的消息行不算
  const FOLD = /展开|收起|折叠|更早|显示更多|查看更多|加载更多|显示全部|查看全部|^更多(\\s|\\d|$)/;
  const fold = (x, e) => { const words = (x.textContent || '').trim();
    return !e.contains(x) && words.length <= 40 && FOLD.test(words) && !x.closest('nav, header, [role=tablist], [role=toolbar], [role=menu], [role=menubar]'); };
  const listed = [];
  for (const e of document.querySelectorAll('body *')) {
    if (e.childElementCount < o.longList || listed.some((x) => x.contains(e)) || !live(e)) continue;
    const kinds = new Map();
    for (const k of e.children) { if (!shown(k)) continue; const sig = k.tagName + '.' + (k.classList[0] || ''); kinds.set(sig, (kinds.get(sig) || 0) + 1); }
    const [sig, count] = [...kinds.entries()].sort((a, b) => b[1] - a[1])[0] || ['', 0];
    if (count < o.longList || /msg/.test(sig)) continue;
    const height = Math.max(e.scrollHeight, e.getBoundingClientRect().height);
    if (height < vh * 2) continue;
    const around = (e.parentElement && e.parentElement.parentElement) || e.parentElement || e;
    if ([...around.querySelectorAll('button, [role=button], a, summary')].some((x) => fold(x, e))) continue;
    listed.push(e); out.long_list.push(name(e).replace(/「.*$/, '') + ' 摊开 ' + count + ' 项、' + Math.round(height) + 'px 高'); }

  // 深色对比度：每段字的颜色和它底下的颜色（往上叠半透明的底色，碰到底图、渐变、整体半透明或认不出的颜色就不量）。
  // 颜色认 rgb()/rgba() 和 color-mix() 算出来的 color(srgb r g b / a)
  if (o.dark) {
    const rgba = (c) => { let m = c.match(/^rgba?\\(([^)]+)\\)$/), scale = 1;
      if (!m) { m = c.match(/^color\\(srgb ([^)]+)\\)$/); scale = 255; }
      if (!m) return null; const p = m[1].split(/[ ,\\/]+/).filter(Boolean).map(Number);
      if (p.length < 3 || !p.every(Number.isFinite)) return null;
      return [p[0] * scale, p[1] * scale, p[2] * scale, p.length > 3 ? p[3] : 1]; };
    const over = (top, under) => { const a = top[3]; return [0, 1, 2].map((i) => top[i] * a + under[i] * (1 - a)).concat(1); };
    const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
      return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
    const under = (e) => { const layers = [];
      for (let p = e; p; p = p.parentElement) { const s = cs(p);
        if (s.backgroundImage !== 'none' || parseFloat(s.opacity) < 0.99) return null;
        const c = rgba(s.backgroundColor); if (!c) return null;
        if (c[3] > 0) { layers.push(c); if (c[3] >= 0.99) break; } }
      let bg = [0, 0, 0, 1]; for (const c of layers.reverse()) bg = over(c, bg); return bg; };
    const seen = new Set();
    const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) { const p = n.parentElement;
      if (!n.nodeValue.trim() || !p || seen.has(p) || p.closest('.kp-off, script, style, noscript, svg, [disabled], [aria-disabled=true]') || !shown(p)) continue;
      seen.add(p); const r = p.getBoundingClientRect(); if (r.width < 1 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) continue;
      const s = cs(p); const fg = rgba(s.color); const bg = under(p); if (!fg || !bg) continue;
      const text = over(fg, bg); const a = lum(text), b = lum(bg); const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      const size = parseFloat(s.fontSize); const large = size >= 24 || (size >= 18.66 && parseInt(s.fontWeight, 10) >= 700);
      if (ratio < (large ? o.minLarge : o.minContrast)) out.contrast.push(name(p) + ' 对比度 ' + ratio.toFixed(2) + '（' + s.color + ' 在 rgb(' + bg.slice(0, 3).map(Math.round).join(', ') + ') 上）'); } }

  // 意外斜体：排除代码、正文、引文、编辑器、IM 富文本与唯一合法预览页签，捕获像未命样式的 em.a-badge
  const SKIP_ITALIC = '.kp-off, script, style, noscript, svg, code, pre, .hljs, .mdk, kbd, samp, var, .mdans, .prose, blockquote, cite, .ProseMirror, [contenteditable="true"], .im-msg, .wt-tab.is-preview .wt-lbl';
  const italicSeen = new Set();
  const itw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = itw.nextNode(); n; n = itw.nextNode()) {
    const p = n.parentElement;
    if (!n.nodeValue.trim() || !p || italicSeen.has(p) || p.closest(SKIP_ITALIC) || !live(p)) continue;
    italicSeen.add(p);
    const r = p.getBoundingClientRect();
    if (r.width < 1 || r.height < 1 || r.bottom < 0 || r.top > vh * 4) continue;
    const st = cs(p).fontStyle;
    if (st === 'italic' || st === 'oblique') out.italic_ui.push(name(p) + ' 意外斜体（' + st + '）');
  }

  // 窄屏孤字断词与悬空标点：按 Range 还原真实视觉行，检悬空分隔符、分隔符后单字劈词、首末行单汉字、英文词中硬断与长胶囊挤窄标题
  const SKIP_WRAP = '.kp-off, script, style, noscript, svg, code, pre, .hljs, .mdk, .mdans, .prose, .ProseMirror, [contenteditable="true"], .im-msg, .um, table, td, th, .ps-sbody, .ps-tbox, .ps-cmd, .ps-line, .sr-snip, input, textarea, select, option';
  const lineHeightOf = (el) => { const s = cs(el); const lh = parseFloat(s.lineHeight); return Number.isFinite(lh) ? lh : (parseFloat(s.fontSize) || 14) * 1.35; };
  const hasBlockChild = (el) => [...el.children].some((c) => { const d = cs(c).display; return !d.startsWith('inline') && d !== 'contents' && d !== 'none'; });
  const visualLines = (el) => {
    const rows = [];
    const range = document.createRange();
    const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) {
      const p = n.parentElement;
      if (!p || !shown(p) || p.closest('svg, .sr-only, [aria-hidden="true"]')) continue;
      const val = n.nodeValue || '';
      for (let i = 0; i < val.length; i++) {
        const ch = val[i];
        if (/\\s/.test(ch)) {
          if (rows.length && !rows[rows.length - 1].endedSpace) { rows[rows.length - 1].text += ' '; rows[rows.length - 1].endedSpace = true; }
          continue;
        }
        range.setStart(n, i); range.setEnd(n, i + 1);
        const r = range.getBoundingClientRect();
        if (r.width < 0.5 && r.height < 0.5) continue;
        const tol = Math.max(3, r.height * 0.45);
        const cur = rows[rows.length - 1];
        if (!cur || Math.abs(r.top - cur.top) > tol) {
          rows.push({ top: r.top, text: ch, endedSpace: false, joinedPrev: Boolean(cur && !cur.endedSpace) });
        } else {
          cur.text += ch; cur.endedSpace = false;
        }
      }
    }
    return rows.map((row) => ({ text: row.text.trim(), joinedPrev: row.joinedPrev })).filter((row) => row.text);
  };
  const wrapSeen = new Set();
  for (const el of document.querySelectorAll('.cv *')) {
    if (el.closest(SKIP_WRAP) || !live(el) || hasBlockChild(el)) continue;
    const text = norm(el.textContent);
    if (text.length < 4 || text.length > 140) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 10 || r.height < 1 || r.bottom < 0 || r.top > vh * 4) continue;
    const lh = lineHeightOf(el);
    if (r.height < lh * 1.45) continue;
    if (el.parentElement && wrapSeen.has(el.parentElement)) continue;
    const lines = visualLines(el);
    if (lines.length < 2) continue;
    wrapSeen.add(el);
    let hit = '';
    for (let i = 0; i < lines.length && !hit; i++) {
      const cur = lines[i].text;
      if (i < lines.length - 1 && /[·•|→←⇒]$/.test(cur)) {
        hit = '行尾悬空标点「' + cur.slice(-16) + '」';
      } else if (i > 0 && /^[·•|→←⇒]/.test(cur)) {
        hit = '行首悬空标点「' + cur.slice(0, 16) + '」';
      } else if (i > 0 && lines[i].joinedPrev && /[A-Za-z0-9]$/.test(lines[i - 1].text) && /^[A-Za-z0-9]/.test(cur)) {
        hit = '词中硬断「' + lines[i - 1].text.slice(-8) + '/' + cur.slice(0, 8) + '」';
      } else if ((vw <= 480 || r.width <= 240) && text.length <= 64) {
        if (i < lines.length - 1 && /[·•：:|]\\s*[\\u4e00-\\u9fff]$/.test(cur) && /^[\\u4e00-\\u9fff]/.test(lines[i + 1].text)) {
          hit = '分隔符后单字劈词「' + cur.slice(-10) + ' / ' + lines[i + 1].text.slice(0, 6) + '」';
        } else if (i === 0 || i === lines.length - 1) {
          const han = cur.replace(/[^\\u4e00-\\u9fff]/g, '');
          const totalHan = text.replace(/[^\\u4e00-\\u9fff]/g, '').length;
          if (han.length === 1 && cur.replace(/[\\s，。、；：！？（）「」]/g, '') === han && totalHan >= 4) {
            hit = '中文孤字折行「' + cur + '」';
          }
        }
      }
    }
    if (hit) out.bad_wrap.push(name(el) + ' ' + hit);
  }
  if (vw <= 480) {
    for (const row of document.querySelectorAll('.cv *')) {
      if (row.childElementCount < 2 || row.closest(SKIP_WRAP) || row.closest('nav, header, [role=tablist], [role=toolbar]') || !live(row)) continue;
      const rs = cs(row);
      if (!rs.display.includes('flex') || rs.flexDirection !== 'row' || rs.flexWrap !== 'nowrap') continue;
      const rr = row.getBoundingClientRect();
      if (rr.width < 200 || rr.bottom < 0 || rr.top > vh * 4) continue;
      const kids = [...row.children].filter((k) => live(k));
      const pill = kids.find((k) => {
        const kr = k.getBoundingClientRect();
        const ks = cs(k);
        const nowrap = ks.whiteSpace === 'nowrap' || k.classList.contains('short') || k.classList.contains('bl-st');
        return nowrap && kr.height > 12 && kr.height <= 36 && kr.width >= rr.width * 0.28 && kr.width <= rr.width * 0.65;
      });
      if (!pill) continue;
      const pr = pill.getBoundingClientRect();
      const title = kids.find((k) => {
        if (k === pill) return false;
        const kr = k.getBoundingClientRect();
        const txt = norm(k.textContent);
        const han = txt.replace(/[^\\u4e00-\\u9fff]/g, '').length;
        return kr.width > 20 && kr.width < 210 && han >= 6 && kr.height >= lineHeightOf(k) * 1.55;
      });
      if (title) {
        const tr = title.getBoundingClientRect();
        out.bad_wrap.push(name(title) + ' 被同排胶囊挤窄折行（胶囊占 ' + Math.round((pr.width * 100) / rr.width) + '%，标题宽 ' + Math.round(tr.width) + 'px）');
      }
    }
  }

  // 重复首行与标签触边挤压：1) 展开折叠触发器与展开区首行逐字重复；2) 同容器绝对定位文本标签重叠或触边；3) 时间轴泳道缺标题
  const SKIP_CTRL = /^(收起|展开|隐藏|关闭|更多|查看|显示)/;
  for (const trigger of document.querySelectorAll('button[aria-expanded="true"], [role="button"][aria-expanded="true"], details[open] > summary')) {
    if (!live(trigger)) continue;
    const bt = norm(trigger.textContent);
    if (bt.length < 8 || SKIP_CTRL.test(bt)) continue;
    const ctrlId = trigger.getAttribute('aria-controls');
    const panel = (ctrlId && document.getElementById(ctrlId)) || trigger.nextElementSibling;
    if (!panel || !live(panel)) continue;
    let checked = 0;
    for (const node of panel.querySelectorAll('div, p, span, h1, h2, h3, h4, b, strong')) {
      if (checked >= 8) break;
      if (!live(node) || node.closest('code, pre, table, button') || hasBlockChild(node)) continue;
      const pt = norm(node.textContent);
      if (pt.length < 8 || pt.length > 180) continue;
      checked++;
      const shorter = pt.length <= bt.length ? pt : bt;
      const longer = pt.length <= bt.length ? bt : pt;
      if (pt === bt || (longer.includes(shorter) && shorter.length / longer.length >= 0.9)) {
        out.dup_or_crowd.push(name(trigger) + ' 与展开首行重复「' + bt.slice(0, 22) + (bt.length > 22 ? '…' : '') + '」');
        break;
      }
    }
  }
  const absContainers = new Set();
  for (const el of document.querySelectorAll('.cv .rtl-ax, .cv [class*="axis"], .cv [class*="ticks"]')) absContainers.add(el);
  for (const box of absContainers) {
    if (!live(box)) continue;
    const labels = [...box.children].filter((k) => {
      if (!live(k) || k.classList.contains('rtl-ok') || k.getAttribute('aria-hidden') === 'true') return false;
      const s = cs(k); const t = norm(k.textContent);
      return s.position === 'absolute' && t.length > 0 && t.length <= 24;
    });
    const rects = labels.map((el) => ({ el, r: el.getBoundingClientRect() })).filter((x) => x.r.width >= 1 && x.r.height >= 1 && x.r.bottom > 0 && x.r.top < vh * 4);
    for (let i = 0; i < rects.length; i++) {
      const a = rects[i];
      const edge = Math.min(a.r.left, vw - a.r.right);
      if (edge < 4) out.dup_or_crowd.push(name(a.el) + ' 触边挤压（距视口边 ' + Math.round(edge) + 'px）');
      for (let j = i + 1; j < rects.length; j++) {
        const b = rects[j];
        const iw = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
        const ih = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
        if (iw > 1 && ih > 1) out.dup_or_crowd.push(name(a.el) + ' 与 ' + name(b.el) + ' 重叠 ' + Math.round(iw) + '×' + Math.round(ih) + 'px');
      }
    }
  }
  for (const lane of document.querySelectorAll('.cv .rtl-tracks .rtl-row a.rtl-nm[href*="/topics/"]')) {
    if (!live(lane)) continue;
    const txt = norm(lane.textContent);
    if (/^[Tt]\\d+$/.test(txt)) out.dup_or_crowd.push(name(lane) + ' 时间轴泳道缺少标题');
  }

  // 原始模型 ID 泄漏：UI 文案区禁止裸露小写原始模型 slug（正文、代码、过程流、表单输入与搜索摘要除外）
  const SKIP_MODEL = '.kp-off, script, style, noscript, svg, code, pre, .hljs, .mdk, .mdans, .prose, .um, .im-msg, .ProseMirror, [contenteditable="true"], .ps-sbody, .ps-tbox, .ps-cmd, .ps-sname-chip, .ps-line, .sr-snip, .qs-t, input, textarea, select, option';
  const RAW_MODEL = new RegExp(__RAW_MODEL_RE__);
  const modelSeen = new Set();
  const mtw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = mtw.nextNode(); n; n = mtw.nextNode()) {
    const p = n.parentElement;
    if (!n.nodeValue.trim() || !p || modelSeen.has(p) || p.closest(SKIP_MODEL) || !live(p)) continue;
    const text = n.nodeValue.replace(/https?:\\/\\/\\S+/g, ' ');
    const match = RAW_MODEL.exec(text);
    if (!match) continue;
    const r = p.getBoundingClientRect();
    if (r.width < 1 || r.height < 1 || r.bottom < 0 || r.top > vh * 4) continue;
    modelSeen.add(p);
    out.raw_model_id.push(name(p) + ' 裸露模型原名「' + match[0] + '」');
  }

  const lists = {}; for (const [k, v] of Object.entries(out)) lists[k] = v.length > 20 ? [...v.slice(0, 20), '…另 ' + (v.length - 20) + ' 处'] : v;
  return lists; }"""

PATROL = _PATROL_TEMPLATE.replace("__RAW_MODEL_RE__", json.dumps(RAW_MODEL_RE))


@dataclass(frozen=True)
class Look:
    """What one scene at one size and theme showed: (check of CHECKS, the places it found) pairs, and its screenshot's
    file name ('' when none was taken)."""
    scene: str
    size: str
    theme: str
    found: tuple = ()
    shot: str = ""


def demo_long_question(state, now) -> None:
    """A topic waiting on a question card of long options (``LONG_ASK``): two questions, one with four options of long
    words and one a run of letters that cannot break, as real cards that stretched a phone's page have."""
    from support.records import write_job, write_topic

    from covey.core.state import write_json
    write_topic(state, {"topic_id": LONG_ASK}, topic_id=LONG_ASK, chat_id=ws.CHAT, harness_id="claude", topic_number=81,
                origin={"title": "手机端工作台重构分几批上线"}, workspace_name="demo-app")
    write_job(state, "k-longask", topic_id=LONG_ASK, chat_id=ws.CHAT, job_id=810, status="waiting_user",
              harness_id="claude", model="claude-opus-5-5", message_id="om_longask", card_message_id="om_card_longask",
              created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - 600)))
    long_words = "SuperLongUnbreakableOptionLabelWithoutAnySpacesToTestWrappingOnNarrowPhones_v2"
    write_json(state / "questions" / "tokdemolongask.json", {
        "token": "tokdemolongask", "chat_id": ws.CHAT, "topic_id": LONG_ASK, "status": "pending", "created_at": now - 300,
        "job_id": 810, "blocking": True, "question_message_id": "om_q_longask",
        "questions": [
            {"id": "route", "header": "上线路线",
             "question": "手机端工作台重构分几批上线？每一批都要先过手机矩阵和托管构建的门禁，再在飞书里实机看一遍，最后才放给全员。",
             "options": [
                 {"label": "分三批：先看板和对话页，再专项和简报，最后设置页（推荐）",
                  "description": "每批都能单独回滚，出问题好定位；代价是多跑三轮门禁，整体晚两天上线"},
                 {"label": "一次全上，靠凌晨的自动巡检兜底，出问题当天回滚整个版本",
                  "description": "最快，但一旦出错影响整个网页工作台，回滚也会把没问题的改动一起退掉"},
                 {"label": "先只给自己开灰度，跑满一周没有新红灯再给同事",
                  "description": "最稳，但同事要多等一周，这期间两套样式并存，维护成本翻倍"},
                 {"label": long_words, "description": "一长串不换行的英文，看按钮和选项会不会把手机页面撑宽"}]},
            {"id": "who", "header": "验收人", "question": "谁来做实机验收？",
             "options": [{"label": "我自己在手机上点一遍（推荐）", "description": "最快拿到真实手感；不选它就要等负责人排期"},
                         {"label": "交给负责人按清单验", "description": "不占你的时间，但清单外的手感问题容易漏"}]}]})


def crowd(items, now) -> list:
    """``items`` (scripts/web_shots.py ``demo_stress``'s) with CROWD more finished topics in its long project, so the
    project's topic list runs past LONG_LIST and ``long_list`` has a real list to look at."""
    keys = [f"9{n:031x}" for n in range(1, CROWD + 1)]
    member = next(each["data"] for each in items if each["type"] == "topic"
                  and each["data"].get("project_key") == ws.STRESS_PID and each["data"].get("kind") == "topic")
    out = [web_sync.item("project", each["key"], {**each["data"], "topic_keys": [*each["data"]["topic_keys"], *keys]})
           if each["type"] == "project" and each["key"] == ws.STRESS_PID else each for each in items]
    hour = 3600
    return out + [web_sync.item("topic", key, {
        **member, "number": 100 + n, "title": f"收尾第 {n + 1} 项：{'按钮文案对齐' if n % 2 else '手机端间距统一'}",
        "updated_at": now - (n + 1) * hour, "started_at": now - (n + 2) * hour}) for n, key in enumerate(keys)]


def enrich_stress(items, now) -> list:
    """给压测专项 STRESS_PID 补齐核心主线断档与跨专项征询典型态，让 15 场景标准巡检一次覆盖高频新视图。"""
    lead_key = "f" * 32
    out = []
    for each in items:
        if each["type"] == "project" and each["key"] == ws.STRESS_PID:
            data = dict(each["data"])
            members = list(data.get("topic_keys") or [])
            t_run = members[0] if len(members) > 0 else ""
            t_wait = members[1] if len(members) > 1 else ""
            t_done = members[2] if len(members) > 2 else ""
            actions = list(data.get("actions") or [])
            actions.extend([
                {
                    "id": "a2",
                    "title": "Covey 2.0 本地状态引擎与跨端大前端重设计",
                    "note": "推进本地状态库适配层与前端核心视图",
                    "items": ["c2"],
                    "topics": [t_done] if t_done else [],
                    "state": "open",
                    "track": "mainline",
                    "next_step": "复审通过后合入主干并补跑双端真机压测",
                    "at": now - 6 * 3600,
                    "mainline": {
                        "running": 0,
                        "last_at": now - 4 * 3600 - 1200,
                        "stall_at": now - 2 * 3600 - 1200,
                        "leftovers": [{"topic": t_done, "kind": "undeployed", "at": now - 4 * 3600 - 1200}] if t_done else [],
                    },
                },
                {
                    "id": "a3",
                    "title": "防漂移治本重构：模型路由与统一可用性引擎",
                    "note": "收拢四类角色模型可用性判断与网关容灾边界",
                    "items": ["c3"],
                    "topics": [t_wait] if t_wait else [],
                    "state": "open",
                    "track": "mainline",
                    "next_step": "拍板多账号切号优先级后继续下一批",
                    "at": now - 3 * 3600,
                    "mainline": {
                        "running": 0,
                        "last_at": now - 1800,
                        "stall_at": 0,
                        "leftovers": [{"topic": t_wait, "kind": "ended", "at": now - 1800}] if t_wait else [],
                    },
                },
                {
                    "id": "a4",
                    "title": "全站视觉与手机交互精修主线",
                    "note": "对齐视觉规范与 15 场景真机巡检",
                    "items": ["c1"],
                    "topics": [t_run] if t_run else [],
                    "state": "open",
                    "track": "mainline",
                    "next_step": "跑完手机 375/390 回归截图",
                    "at": now - 3600,
                    "mainline": {"running": 2, "last_at": now - 180, "stall_at": 0, "leftovers": []},
                },
            ])
            data["actions"] = actions
            out.append(web_sync.item("project", each["key"], data))
        elif each["type"] == "topic" and each["key"] == lead_key:
            out.append(web_sync.item("topic", lead_key, {**each["data"], "last_seq": max(int(each["data"].get("last_seq") or 0), 4)}))
        else:
            out.append(each)

    cross = {
        "source_project_id": "d3m0peer1a2b3",
        "source_project_name": "跨专项负责人直连与体验一致性核验专项",
        "kind": "ask",
        "returned": True,
        "owner_present": False,
        "internal": True,
    }
    out.append(web_sync.item("turn", f"{lead_key}:3", {
        "topic_key": lead_key, "seq": 3, "role": "owner", "status": "done",
        "body": "↪ 专项「跨专项负责人直连与体验一致性核验专项」负责人直接转来（征询）：投递对象怎么标？",
        "display": "↪ 专项「跨专项负责人直连与体验一致性核验专项」负责人直接转来（征询）：投递对象怎么标？",
        "source": "relay", "cross_project": cross, "started_at": now - 540,
    }))
    out.append(web_sync.item("turn", f"{lead_key}:4", {
        "topic_key": lead_key, "seq": 4, "role": "agent", "status": "done",
        "body": "结论直接交回发起专项，不给用户推普通答复卡。",
        "source": "relay", "cross_project": cross, "started_at": now - 535, "ended_at": now - 525, "seconds": 10,
    }))
    return out


def enrich_plugin_forms(items) -> list:
    """给插件详情演示夹具补齐窄屏表单枚举字段，使插件详情子页巡检能压测多类表单控件。"""
    out = []
    for each in items:
        if each["type"] == "settings" and each["key"] == "plugin:item:demo-browser":
            data = dict(each["data"])
            schema = dict(data.get("config_schema") or {})
            props = dict(schema.get("properties") or {})
            props["render_mode"] = {
                "type": "string", "title": "截图渲染策略", "description": "窄屏表单枚举项演示",
                "enum": ["auto", "full", "viewport"], "default": "auto",
            }
            schema["properties"] = props
            values = dict(data.get("config_values") or {})
            values["render_mode"] = "auto"
            data["config_schema"] = schema
            data["config_values"] = values
            out.append(web_sync.item("settings", each["key"], data))
        else:
            out.append(each)
    return out


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def clean(text, limit: int = SAMPLE_CHARS) -> str:
    """``redact`` on one line, its spaces folded, cut to ``limit`` with an ellipsis."""
    text = " ".join(redact(str(text or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def where(sizes, themes) -> str:
    """The sizes and themes a defect showed at, in the card's words: ``手机 390、手机 375，深色``; a theme is left out
    when it showed in both."""
    words = "、".join(SIZES[size][1] for size in SIZES if size in sizes)
    shade = "" if set(themes) >= set(THEMES) else "，" + "、".join({"light": "浅色", "dark": "深色"}[t] for t in THEMES
                                                                    if t in themes)
    return words + shade


def defects(looks) -> list:
    """The hard defects of ``looks``: one per (check, scene) that found anything, in CHECKS' then SCENES' order, each
    ``{key, kind, scene, title, sizes, themes, cells, count, samples, shot}``: ``cells`` how many looks (a size and a
    theme) found it, ``count`` the most places one look found, ``samples`` the first few distinct places, ``shot`` the
    screenshot of the first look that found it."""
    grouped = {}
    for look in looks:
        found = dict(look.found)
        for kind in CHECKS:
            places = found.get(kind) or ()
            if not places:
                continue
            row = grouped.setdefault((kind, look.scene), {"sizes": [], "themes": [], "cells": 0, "count": 0,
                                                          "samples": [], "shot": look.shot})
            row["cells"] += 1
            row["sizes"] += [look.size] if look.size not in row["sizes"] else []
            row["themes"] += [look.theme] if look.theme not in row["themes"] else []
            row["count"] = max(row["count"], len(places))
            for place in (clean(place) for place in places):
                if place not in row["samples"]:
                    row["samples"].append(place)
    out = []
    for kind in CHECKS:
        for scene in SCENES:
            row = grouped.get((kind, scene))
            if row is None:
                continue
            sizes = [size for size in SIZES if size in row["sizes"]]
            themes = [theme for theme in THEMES if theme in row["themes"]]
            title = clean(f"{SCENES[scene][1]}：{CHECKS[kind][0]}（{where(sizes, themes)}）", TITLE_CHARS)
            samples = row["samples"][:SAMPLES] + ([f"…另 {len(row['samples']) - SAMPLES} 种"]
                                                  if len(row["samples"]) > SAMPLES else [])
            out.append({"key": f"ui-{kind.replace('_', '-')}-{scene}", "kind": kind, "scene": scene, "title": title,
                        "sizes": sizes, "themes": themes, "cells": row["cells"], "count": row["count"],
                        "samples": samples, "shot": row["shot"]})
    return out


def candidates(hard) -> list:
    """One candidate fix per check of ``hard``, the hard defects: what fixing that kind everywhere is worth (its weight
    in CHECKS times the looks, a scene at a size and theme, it showed in), the most worth first, CANDIDATES at most;
    each ``{key, title, why, scenes, weight}`` with the stable key ``ui-fix-<check>`` its cooldown goes by."""
    rows = []
    for kind, (words, weight) in CHECKS.items():
        mine = [row for row in hard if row["kind"] == kind]
        if not mine:
            continue
        cells = sum(row["cells"] for row in mine)
        scenes = [SCENES[row["scene"]][1] for row in mine]
        named = "、".join(scenes[:2]) + (f" 等 {len(scenes)} 个页面" if len(scenes) > 2 else "")
        sizes = sorted({size for row in mine for size in row["sizes"]}, key=list(SIZES).index)
        rows.append({"key": f"ui-fix-{kind.replace('_', '-')}", "scenes": [row["scene"] for row in mine],
                     "title": clean(f"一次修掉{words}：{named}", TITLE_CHARS),
                     "why": clean(f"凌晨 UI 巡检在{'、'.join(SIZES[size][1] for size in sizes)} 上实测到 {cells} 处，"
                                  f"同一类问题一起修，不用等你一个个提", WHY_CHARS),
                     "weight": weight * cells})
    return sorted(rows, key=lambda row: -row["weight"])[:CANDIDATES]


def report(looks, *, date, generated_at, checked, shots, notes, took_ms) -> dict:
    """The day's UI 巡检 as ui-patrol/<date>.json keeps it (core/health_scan.py ``ui_patrol`` reads it): ``date``,
    ``generated_at`` (ISO, China time), ``matrix`` (``sizes``, ``themes``, ``scenes``), ``checked`` (looks taken),
    ``hard`` (``defects``), ``candidates``, ``shots`` (the screenshots' folder under daily-briefings/, '' for none),
    ``took_ms`` and ``notes``."""
    hard = defects(looks)
    return {"version": VERSION, "date": date, "generated_at": generated_at,
            "matrix": {"sizes": list(SIZES), "themes": list(THEMES), "scenes": list(SCENES)},
            "checked": checked, "hard": hard, "candidates": candidates(hard), "shots": shots, "took_ms": took_ms,
            "notes": [clean(note, WHY_CHARS) for note in notes]}


def errors_of(page, base) -> list:
    """A list the page's errors go into as they come: uncaught ones, console errors, and its own server's requests that
    failed (a navigation's cancelled request aside) or answered 5xx."""
    found = []
    page.on("pageerror", lambda error: found.append(f"未捕获异常：{error}"))
    page.on("console", lambda message: found.append(f"控制台报错：{message.text}") if message.type == "error" else None)
    page.on("response", lambda response: found.append(f"接口 {response.status}：{response.url[len(base):].split('?')[0]}")
            if response.url.startswith(base) and response.status >= 500 else None)
    page.on("requestfailed", lambda request: found.append(f"请求失败：{request.url[len(base):].split('?')[0]}")
            if request.url.startswith(base) and "ERR_ABORTED" not in (request.failure or "") else None)
    return found


class _Terminated(BaseException):
    """收到 SIGTERM / SIGINT 时抛出，让各层 finally 块正常清理工作进程组、浏览器与自托管服务。"""

    def __init__(self, signum: int):
        super().__init__(f"terminated by signal {signum}")
        self.signum = signum


def _install_signal_handlers() -> dict[int, object]:
    """在主线程注册 SIGTERM / SIGINT 正常退出处理器，返回旧处理器便于退出时恢复。"""
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous: dict[int, object] = {}

    def _on_signal(signum, _frame):
        signal.signal(signum, signal.SIG_IGN)
        raise _Terminated(signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, _on_signal)
    return previous


def _measure_page(
    page, errors, *, path, base, talk, theme, ready: str = "", prepare=None, prepare_check=None,
) -> tuple[dict | None, str]:
    """打开单页、等待骨架屏消失且真实内容就绪、执行可选准备动作并核验展开区，再跑完 PROBE 与 PATROL。"""
    errors.clear()
    why = ws.visit(page, base + path)
    if why:
        return None, why
    settled = ws.settle(page, talk=talk)
    try:
        from playwright.sync_api import Error as PlaywrightError
    except ModuleNotFoundError:
        PlaywrightError = TimeoutError
    try:
        page.wait_for_function(
            READY_CHECK,
            arg={"loading": LOADING_SELECTORS, "ready": ready},
            timeout=READY_TIMEOUT_MS,
        )
    except (TimeoutError, PlaywrightError) as error:
        return None, f"{READY_TIMEOUT_MS // 1000} 秒没加载出页面内容：{str(error).splitlines()[0]}"
    page.wait_for_timeout(200 if settled else 350)
    if prepare:
        clicked = False
        for attempt in range(5):
            clicked = page.evaluate(prepare)
            if clicked is not False:
                break
            if attempt < 4:
                page.wait_for_timeout(400)
        page.wait_for_timeout(150)
        if clicked is False:
            desc = prepare_check[1] if prepare_check else "未找到准备动作目标"
            return None, f"准备动作未生效：{desc}"
        if prepare_check:
            check_js, desc = prepare_check
            opened = False
            for attempt in range(3):
                if page.evaluate(check_js):
                    opened = True
                    break
                if attempt < 2:
                    page.wait_for_timeout(250)
            if not opened:
                return None, f"准备动作未生效：{desc}"
    page.evaluate(ws.FINISH)
    probe = page.evaluate(ws.PROBE, {"safe": [0, 0], "corner": [0, 0], "minHit": 0,
                                     "minRead": 0, "conv": False, "keyboard": False})
    found = page.evaluate(PATROL, {"longList": LONG_LIST, "minContrast": MIN_CONTRAST,
                                   "minLarge": MIN_LARGE, "dark": theme == "dark"})
    return {**found, "overflow": probe["lists"]["overflow"], "page_error": list(errors)}, ""


PATROL_WORKERS = 3  # 6 个 (size, theme) 槽位按 3 并发进程跑，把 90 格稳定压在 3–5 分钟内且不压垮单进程自托管服务。


def _patrol_slot(job: tuple) -> tuple[list[Look], list[str]]:
    """在独立进程里跑完一个 (size, theme) 槽位的全部 15 个场景与紧耦合子视图。"""
    base, cookie, shots_str, browser, size, theme, now = job
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    shots_dir = Path(shots_str) if shots_str else None
    options = SIZES[size][0]
    is_phone = bool(options.get("is_mobile"))
    looks, notes = [], []
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))
        try:
            context = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **options)
            context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
            context.add_init_script(ws.MATRIX_INIT % json.dumps({"theme": theme, "tabs": [], "safe": [0, 0]}))
            context.clock.set_fixed_time(now)
            ws.install_demo_outbox_routes(context, now)
            page = context.new_page()
            errors = errors_of(page, base)
            try:
                for scene, (path, _, talk) in SCENES.items():
                    found, note = _measure_page(
                        page, errors, path=path, base=base, talk=talk, theme=theme,
                        ready=SCENE_READY.get(scene, ""),
                        prepare=SCENE_PREPARE.get(scene),
                        prepare_check=SCENE_PREPARE_CHECK.get(scene),
                    )
                    if found is None:
                        notes.append(f"{scene} 在 {size} {theme} 未完成检查：{note}")
                        continue
                    if note:
                        notes.append(f"{scene} 在 {size} {theme} {note}")
                    name = f"{scene}-{size}-{theme}.png"
                    if shots_dir:
                        shots_dir.mkdir(parents=True, exist_ok=True)
                    missed = ws.shot(page, shots_dir / name) if shots_dir else "no folder"
                    merged = {kind: list(found[kind]) for kind in CHECKS}
                    sub_ok = True
                    for sub_path, sub_label, sub_talk, scope in SCENE_SUBPAGES.get(scene, ()):
                        if scope == "phone" and not is_phone:
                            continue
                        if scope == "desktop" and is_phone:
                            continue
                        sub_found, sub_note = _measure_page(
                            page, errors, path=sub_path, base=base, talk=sub_talk, theme=theme,
                            ready=SUBPAGE_READY.get(sub_label, ""),
                        )
                        if sub_found is None:
                            notes.append(f"{scene}({sub_label}) 在 {size} {theme} 未完成检查：{sub_note}")
                            sub_ok = False
                            continue
                        for kind in CHECKS:
                            merged[kind].extend(f"[{sub_label}] {item}" for item in sub_found[kind])
                    if not sub_ok:
                        if shots_dir and not missed:
                            (shots_dir / name).unlink(missing_ok=True)
                        continue
                    looks.append(Look(scene, size, theme, tuple((kind, tuple(merged[kind])) for kind in CHECKS),
                                      "" if missed else name))
            except PlaywrightError as error:
                notes.append(f"{size} {theme} 量到一半浏览器出错：{str(error).splitlines()[0]}")
            finally:
                context.close()
        finally:
            chromium.close()
    return looks, notes


def _run_slot_worker(job: tuple, result_file: str) -> None:
    """工作进程入口：自建进程组隔离浏览器树，SIGTERM 走系统默认立即退出，并由看门狗线程在父进程消失后整组自退。"""
    os.setpgrp()
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    parent = multiprocessing.parent_process()
    parent_pid = parent.pid if parent is not None else os.getppid()

    def _watch_parent() -> None:
        while os.getppid() == parent_pid:
            time.sleep(0.25)
        os.killpg(0, signal.SIGKILL)

    threading.Thread(target=_watch_parent, name="patrol-parent-watch", daemon=True).start()
    looks, notes = _patrol_slot(job)
    payload = {
        "looks": [
            {"scene": lk.scene, "size": lk.size, "theme": lk.theme,
             "found": [[kind, list(places)] for kind, places in lk.found], "shot": lk.shot}
            for lk in looks
        ],
        "notes": notes,
    }
    write(Path(result_file), payload)


def _signal_worker_group(proc, sig: int) -> None:
    """向工作进程独占的进程组发信号；若进程尚未完成 setpgrp 则退回单进程发信号。"""
    pid = getattr(proc, "pid", None)
    if not pid:
        return
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        if proc.is_alive():
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
    except PermissionError:
        pass


def _stop_workers(procs: list) -> None:
    """先向全部工作进程组发 SIGTERM 短等 0.8 秒退出，再按进程组 SIGKILL 兜底清掉残留浏览器并回收。"""
    if not procs:
        return
    for proc in procs:
        _signal_worker_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + 0.8
    for proc in procs:
        if proc.is_alive():
            proc.join(timeout=max(0.05, deadline - time.monotonic()))
    for proc in procs:
        _signal_worker_group(proc, signal.SIGKILL)
        proc.join(timeout=1.0)


def patrol(base, cookie, shots_dir, browser, now) -> tuple:
    """(the Look of every scene at every size and theme, notes): 并发跑完 6 个 (size, theme) 槽位，退出时整组清理。"""
    shots_str = str(shots_dir) if shots_dir else ""
    jobs = [(base, cookie, shots_str, browser, size, theme, now) for size in SIZES for theme in THEMES]
    ctx = multiprocessing.get_context("spawn")
    results: dict[int, tuple[list[Look], list[str]]] = {}
    pending = list(enumerate(jobs))
    active: list[tuple[int, object, Path]] = []
    with tempfile.TemporaryDirectory(prefix="covey-patrol-slots-") as slot_dir:
        slot_root = Path(slot_dir)
        try:
            while pending or active:
                while pending and len(active) < PATROL_WORKERS:
                    idx, job = pending.pop(0)
                    res_path = slot_root / f"slot-{idx}.json"
                    proc = ctx.Process(target=_run_slot_worker, args=(job, str(res_path)))
                    proc.start()
                    active.append((idx, proc, res_path))
                if not active:
                    break
                multiprocessing.connection.wait([proc.sentinel for _, proc, _ in active], timeout=0.5)
                done_indices: set[int] = set()
                for idx, proc, res_path in active:
                    if proc.is_alive():
                        continue
                    proc.join(timeout=1.0)
                    done_indices.add(idx)
                    if proc.exitcode != 0:
                        _signal_worker_group(proc, signal.SIGTERM)
                        _signal_worker_group(proc, signal.SIGKILL)
                        active = [item for item in active if item[0] not in done_indices]
                        raise RuntimeError(f"巡检工作进程异常退出（退出码 {proc.exitcode}）")
                    raw = json.loads(res_path.read_text(encoding="utf-8"))
                    slot_looks = [
                        Look(row["scene"], row["size"], row["theme"],
                             tuple((kind, tuple(places)) for kind, places in row["found"]), row["shot"])
                        for row in raw["looks"]
                    ]
                    results[idx] = (slot_looks, list(raw["notes"]))
                active = [item for item in active if item[0] not in done_indices]
        finally:
            _stop_workers([proc for _, proc, _ in active])
    looks, notes = [], []
    for idx in range(len(jobs)):
        slot_looks, slot_notes = results[idx]
        looks.extend(slot_looks)
        notes.extend(slot_notes)
    return looks, notes


def prune(folder: Path, today: dt.date) -> int:
    """Remove the screenshot folders (named YYYY-MM-DD, real folders, not links) under ``folder`` older than KEEP_DAYS;
    how many went."""
    gone = 0
    for path in folder.iterdir() if folder.is_dir() else ():
        if not DAY.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
            continue
        try:
            day = dt.date.fromisoformat(path.name)
        except ValueError:
            continue
        if (today - day).days > KEEP_DAYS:
            shutil.rmtree(path)
            gone += 1
    return gone


def write(path: Path, data: dict) -> None:
    """``data`` as JSON into ``path`` whole or not at all (a temporary file beside it, renamed), readable by its owner
    only, as the state directory's records are."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            out.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", required=True, help="the self-hosted build (build.sh's directory, or its dist-selfhost)")
    parser.add_argument("--state-dir", type=Path, help="write ui-patrol/<date>.json and the screenshots under its daily-briefings/")
    parser.add_argument("--out", type=Path, help="write the JSON here instead (with --shots for the screenshots)")
    parser.add_argument("--shots", type=Path, help="the screenshots' folder when --out is given (default: none taken)")
    parser.add_argument("--taste-dir", type=Path,
                        help="write incremental UI 品味日炼 candidates here when --out is given (default under --state-dir)")
    parser.add_argument("--browser", default="",
                        help="a Chromium or headless_shell (default: Playwright's, or the one ./install found)")
    parser.add_argument("--port", type=int, default=0, help="the page's port on 127.0.0.1 (default: a free one)")
    args = parser.parse_args(argv)
    if bool(args.state_dir) == bool(args.out):
        parser.error("give --state-dir or --out, one of them")
    build = Path(args.build).expanduser().resolve()
    build = build.parent if build.name == "dist-selfhost" else build
    main_js = build / "dist-selfhost" / "server" / "selfhost" / "main.js"
    if not main_js.is_file():
        parser.error(f"no {main_js}: build it first (bash web/deploy/selfhost/build.sh <dir>)")
    browser_env.apply()  # Where ./install put the browser, and the libraries it needs.
    browser = args.browser or cenv.get(browser_env.EXECUTABLE, "")
    now = time.time()
    today = dt.datetime.fromtimestamp(now, ZONE).date()
    date = today.isoformat()
    if args.state_dir:
        folder = args.state_dir / FOLDER
        out, shots_dir, shots = folder / f"{date}.json", folder / date, f"ui-patrol/{date}"
    else:
        out, shots_dir, shots = args.out, args.shots, ""
    started = time.monotonic()
    looks, notes, code = [], [], 0
    previous_signals = _install_signal_handlers()
    try:
        with tempfile.TemporaryDirectory(prefix="covey-ui-patrol-") as scratch:
            scratch = Path(scratch)
            try:
                with ws.selfhost(main_js, args.port or free_port(), scratch) as (base, key_file):
                    state = scratch / "state"
                    state.mkdir()
                    ws.demo_state(state, now)
                    demo_long_question(state, now)
                    stress, launch = ws.demo_stress(now)
                    stress = enrich_stress(crowd(stress, now), now)
                    extra = [web_sync.item("settings", web_sync.SETTINGS_KEY, {**each["data"], "launch": launch})
                             if each["type"] == "settings" and each["key"] == web_sync.SETTINGS_KEY else each
                             for each in enrich_plugin_forms(ws.demo_extra(state, now, scratch, EXTRA_DATA_NAMES))]
                    ws.push(state, base, key_file, now, [*extra, *stress])
                    looks, notes = patrol(base, ws.login(base, key_file.read_text().strip()), shots_dir, browser, now)
            except SystemExit as stop:  # The page did not start: said in the JSON, nothing checked.
                notes, code = [f"自托管网页没起来：{stop}"], 1
            except Exception as error:  # The browser or the push: the JSON still says what happened.
                notes, code = [*notes, f"巡检没跑完：{type(error).__name__}: {error}"], 1
    except _Terminated as stop:
        print(f"daily ui patrol: interrupted by signal {stop.signum}, cleaned up", file=sys.stderr)
        return 128 + stop.signum
    finally:
        for sig, handler in previous_signals.items():
            signal.signal(sig, handler)
    found = report(looks, date=date, generated_at=dt.datetime.fromtimestamp(now, ZONE).isoformat(timespec="seconds"),
                   checked=len(looks), shots=shots if any(look.shot for look in looks) else "",
                   notes=[*_MODEL_PATTERN_NOTES, *notes],
                   took_ms=round((time.monotonic() - started) * 1000))
    write(out, found)
    taste_dir = args.taste_dir or (args.state_dir / td.TASTE_FOLDER if args.state_dir else None)
    if taste_dir is not None and found["checked"] > 0:
        distill_notes = []
        try:
            taste_summary = td.distill(out, taste_dir, now=now)
            print(f"daily ui patrol: taste distill added={taste_summary['added']} "
                  f"expanded={taste_summary.get('expanded', 0)} reseen={taste_summary['reseen']} "
                  f"-> {taste_summary['candidates_json']}", file=sys.stderr)
            for warn in taste_summary.get("warnings") or ():
                distill_notes.append(f"品味日炼警告：{warn}")
                print(f"daily ui patrol: taste distill warning: {warn}", file=sys.stderr)
        except (OSError, ValueError, KeyError, TypeError) as error:
            distill_notes.append(f"品味日炼失败：{error}")
            print(f"daily ui patrol: taste distill failed: {error}", file=sys.stderr)
        if distill_notes:
            found["notes"].extend(clean(note, WHY_CHARS) for note in distill_notes)
            write(out, found)
    try:  # After the JSON: a folder that will not go costs nothing of the night's run.
        gone = prune(args.state_dir / FOLDER, today) if args.state_dir else 0
    except OSError as error:
        print(f"daily ui patrol: old screenshots not removed: {error}", file=sys.stderr)
        gone = 0
    if gone:
        print(f"daily ui patrol: removed {gone} screenshot folder(s) older than {KEEP_DAYS} days", file=sys.stderr)
    print(f"daily ui patrol: {found['took_ms'] / 1000:.0f}s looks={len(looks)} hard={len(found['hard'])} "
          f"candidates={len(found['candidates'])} notes={len(found['notes'])} -> {out}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
