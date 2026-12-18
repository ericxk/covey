#!/usr/bin/env python3
"""每日 UI 巡检: open the web workbench's heaviest scenes in a headless Chromium at a computer's and two phones' sizes,
light and dark, and write what is broken on them, cleaned, for the 群日报 to take in (covey/core/health_scan.py
``ui_patrol``; docs/usage.md 群日报).

    <python with Playwright> -B scripts/daily_ui_patrol.py --build /absolute/covey-web --state-dir "$STATE_DIR"
    <python with Playwright> -B scripts/daily_ui_patrol.py --build /absolute/covey-web --out /absolute/patrol.json --shots /absolute/shots

Only the self-hosted page of ``--build`` (web/deploy/selfhost/build.sh's directory, or its dist-selfhost) started on
127.0.0.1 with a throwaway database and made-up data (scripts/web_shots.py: its demo story, its stress fixtures, and
here a question card of long options and forty topics in the long project): never a page logged in to Feishu or to the
hosted app, and nothing of the state directory is pushed or read. The browser is Playwright's, or the one ./install
found (core/browser_env.py), or ``--browser``. Each scene of SCENES at each of SIZES and THEMES is opened once, measured
once it holds still and shot (``<scene>-<size>-<theme>.png``), and checked for (CHECKS):

- ``overflow``: the page or a part of it scrolls sideways without being marked to, or sticks out of the screen
  (scripts/web_shots.py PROBE's 越界);
- ``button_text``: a button's words stick out of it or are cut without an ellipsis;
- ``long_list``: a list of LONG_LIST or more items of one kind laid out whole over more than two screens, with no
  control near it to fold it (展开, 收起, 加载更多 …; not one in a navigation bar, tabs or a menu);
- ``contrast``: dark only, words whose contrast with what is under them is below MIN_CONTRAST (MIN_LARGE for large words);
  words over a picture, a gradient, something see-through as a whole or a colour it cannot read are not measured;
- ``page_error``: an uncaught error, a console error, a request to the page's own server that failed or answered 5xx.

What is kept is cleaned (core/scan_io.py ``redact``) and cut: an element is named by its tag and classes and a few of
its words, all of them demo words. ``report`` makes the JSON: per (check, scene) one hard defect with the sizes and themes
it showed at, and per check one candidate fix ranked by how much it touches (``candidates``). It goes to
``<state>/daily-briefings/ui-patrol/<date>.json`` (China's date) with the screenshots in ``ui-patrol/<date>/``, folders of
screenshots older than KEEP_DAYS removed once the JSON is written; ``--out`` and ``--shots`` put them elsewhere. The
screenshots' folder is made with the first screenshot, and ``shots`` names it only then. Exit 0 when it ran, whatever it
found; 1 when the page or the browser did not start (the JSON says so, with nothing checked).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

import web_shots as ws  # noqa: E402

from covey.core import browser_env, web_sync  # noqa: E402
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
}
SIZES = {  # name -> (Playwright's context options, what it is called on the card)
    "1440x900": ({"viewport": {"width": 1440, "height": 900}}, "电脑"),
    "390x844": ({"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}, "手机 390"),
    "375x844": ({"viewport": {"width": 375, "height": 844}, "is_mobile": True, "has_touch": True}, "手机 375"),
}
THEMES = ("light", "dark")
# check -> (its words on the card, how much a fix of it is worth per place it shows: the candidates' rank)
CHECKS = {"page_error": ("页面报错", 3), "overflow": ("横向溢出", 3), "button_text": ("按钮文字溢出", 2),
          "contrast": ("深色对比度不够", 2), "long_list": ("长列表没折叠", 1)}
LONG_LIST = 30
MIN_CONTRAST, MIN_LARGE = 3.0, 2.0
SAMPLES, SAMPLE_CHARS = 3, 80  # Of each hard defect: this many examples, each cut to this many characters.
CANDIDATES = 5
TITLE_CHARS, WHY_CHARS = 60, 160  # core/health_scan.py TITLE_CHARS and NOTE_CHARS.
# What the five checks besides PROBE's 越界 measure on a page that holds still (``o``: LONG_LIST, the contrast floors and
# whether the theme is dark). An element is named by its tag, two classes and its first words (demo words).
PATROL = """(o) => {
  const vw = innerWidth, vh = innerHeight;
  const shown = (e) => e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const cs = (e) => getComputedStyle(e);
  const name = (e) => { const cls = [...e.classList].slice(0, 2).map((c) => '.' + c).join('');
    const words = (e.getAttribute('aria-label') || e.textContent || '').trim().replace(/\\s+/g, ' ');
    return e.tagName.toLowerCase() + cls + (words ? '「' + words.slice(0, 10) + (words.length > 10 ? '…' : '') + '」' : ''); };
  const out = { button_text: [], long_list: [], contrast: [] };
  const live = (e) => !e.closest('.kp-off') && shown(e);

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

  const lists = {}; for (const [k, v] of Object.entries(out)) lists[k] = v.length > 20 ? [...v.slice(0, 20), '…另 ' + (v.length - 20) + ' 处'] : v;
  return lists; }"""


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
            row["samples"] += [place for place in (clean(place) for place in places) if place not in row["samples"]]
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


def patrol(base, cookie, shots_dir, browser, now) -> tuple:
    """(the Look of every scene at every size and theme, notes): one browser, one context per size and theme."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
    looks, notes = [], []
    tabs = []
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))
        try:
            for size, (options, _) in SIZES.items():
                for theme in THEMES:
                    context = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **options)
                    context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
                    context.add_init_script(ws.MATRIX_INIT % json.dumps({"theme": theme, "tabs": tabs, "safe": [0, 0]}))
                    context.clock.set_fixed_time(now)
                    page = context.new_page()
                    errors = errors_of(page, base)
                    try:
                        for scene, (path, _, talk) in SCENES.items():
                            errors.clear()
                            why = ws.visit(page, base + path)
                            if why:
                                notes.append(f"{scene} 在 {size} {theme} 没打开：{why}")
                                continue
                            if not ws.settle(page, talk=talk):
                                notes.append(f"{scene} 在 {size} {theme} 数据没等齐，照样量了")
                            page.evaluate(ws.FINISH)
                            probe = page.evaluate(ws.PROBE, {"safe": [0, 0], "corner": [0, 0], "minHit": 0,
                                                             "minRead": 0, "conv": False, "keyboard": False})
                            found = page.evaluate(PATROL, {"longList": LONG_LIST, "minContrast": MIN_CONTRAST,
                                                           "minLarge": MIN_LARGE, "dark": theme == "dark"})
                            name = f"{scene}-{size}-{theme}.png"
                            if shots_dir:
                                shots_dir.mkdir(parents=True, exist_ok=True)
                            missed = ws.shot(page, shots_dir / name) if shots_dir else "no folder"
                            found = {**found, "overflow": probe["lists"]["overflow"], "page_error": list(errors)}
                            looks.append(Look(scene, size, theme, tuple((kind, tuple(found[kind])) for kind in CHECKS),
                                              "" if missed else name))
                    except PlaywrightError as error:
                        notes.append(f"{size} {theme} 量到一半浏览器出错：{str(error).splitlines()[0]}")
                    finally:
                        context.close()
        finally:
            chromium.close()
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
    with tempfile.TemporaryDirectory(prefix="covey-ui-patrol-") as scratch:
        scratch = Path(scratch)
        try:
            with ws.selfhost(main_js, args.port or free_port(), scratch) as (base, key_file):
                state = scratch / "state"
                state.mkdir()
                ws.demo_state(state, now)
                demo_long_question(state, now)
                stress, launch = ws.demo_stress(now)
                stress = crowd(stress, now)
                extra = [web_sync.item("settings", web_sync.SETTINGS_KEY, {**each["data"], "launch": launch})
                         if each["type"] == "settings" and each["key"] == web_sync.SETTINGS_KEY else each
                         for each in ws.demo_extra(state, now, scratch, ["rail"])]
                ws.push(state, base, key_file, now, [*extra, *stress])
                looks, notes = patrol(base, ws.login(base, key_file.read_text().strip()), shots_dir, browser, now)
        except SystemExit as stop:  # The page did not start: said in the JSON, nothing checked.
            notes, code = [f"自托管网页没起来：{stop}"], 1
        except Exception as error:  # The browser or the push: the JSON still says what happened.
            notes, code = [*notes, f"巡检没跑完：{type(error).__name__}: {error}"], 1
    found = report(looks, date=date, generated_at=dt.datetime.fromtimestamp(now, ZONE).isoformat(timespec="seconds"),
                   checked=len(looks), shots=shots if any(look.shot for look in looks) else "", notes=notes,
                   took_ms=round((time.monotonic() - started) * 1000))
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
