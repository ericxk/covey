"""The SVGs of the repo's face, written from the code below: the mark (docs/media/brand/covey-mark.svg), the hero
banners (hero-{zh,en}-{dark,light}.svg) and the architecture diagrams (workflow-{zh,en}-{dark,light}.svg).

    python3 -B scripts/brand_svgs.py [/absolute/out/dir]      # default: docs/media/brand of this checkout

Change a word or a colour here and run it again; do not edit the SVGs by hand, the four variants of each must stay
alike. Text is SVG text in the reader's system fonts (no font files, no external references), so GitHub shows it in
an <img>. Demo data only. scripts/brand_assets.py draws the PNG cover and the GIF from these and the card sketches.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANS = '-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif'
MONO = '"SF Mono",ui-monospace,"DejaVu Sans Mono",Menlo,Consolas,monospace'

# Shared double-quail vector geometry (same source shapes and colours as scripts/brand_icons.py).
_Q_BODY = (
    "M76 38C96 36 110 46 114 58C118 66 128 67 138 69C160 75 176 92 182 116L198 132L184 140"
    "C172 172 140 190 102 190C60 190 30 166 30 130C30 106 40 90 50 80C46 76 45 72 46 69L30 64L47 57"
    "C51 46 62 39 76 38Z"
)
_Q_STEM = "M80 39C80 28 76 19 68 13"
_Q_TUFT = "M68 13C59 5 45 9 47 19C49 28 63 27 68 13Z"
_Q_WING = "M96 112C122 100 154 110 166 134C142 150 112 146 96 112Z"

# Quiet editorial palette inspired by paper/ink minimalism paired with Covey's warm quail accent.
T = {
    "light": dict(
        bg="#ffffff",
        box="#f7f7f5",
        inner="#ffffff",
        frame="#1f2329",
        stroke="#dcdcd7",
        stroke2="#c8c8c2",
        core_bg="#fbf5ec",
        core_stroke="#e2c6a1",
        accent="#9a5624",
        accent_soft="#f4e6d4",
        text="#18181b",
        text2="#4b4b46",
        muted="#787872",
        arrow="#8a8a83",
        blue="#2461d6",
        green="#168a55",
        orange="#b45309",
    ),
    "dark": dict(
        bg="#0d1117",
        box="#151921",
        inner="#11151c",
        frame="#c9d1d9",
        stroke="#2b313c",
        stroke2="#3a4250",
        core_bg="#1d1812",
        core_stroke="#5c4329",
        accent="#e2a86e",
        accent_soft="#2d2217",
        text="#eef0f3",
        text2="#b8bec8",
        muted="#868d9a",
        arrow="#6e7684",
        blue="#58a6ff",
        green="#3dd68c",
        orange="#e2a86e",
    ),
}


def _quail(fill: str, line: str, wing: str = "", eye: str = "", edge: str = "") -> str:
    parts = []
    if edge:
        parts += [
            f'<path d="{_Q_BODY}" fill="{edge}" stroke="{edge}" stroke-width="7" stroke-linejoin="round"/>',
            f'<path d="{_Q_STEM}" fill="none" stroke="{edge}" stroke-width="11" stroke-linecap="round"/>',
            f'<path d="{_Q_TUFT}" fill="{edge}" stroke="{edge}" stroke-width="6" stroke-linejoin="round"/>',
        ]
    parts += [
        f'<path d="{_Q_BODY}" fill="{fill}"/>',
        f'<path d="{_Q_STEM}" fill="none" stroke="{line}" stroke-width="5" stroke-linecap="round"/>',
        f'<path d="{_Q_TUFT}" fill="{line}"/>',
    ]
    if wing:
        parts.append(f'<path d="{_Q_WING}" fill="{wing}"/>')
    if eye:
        parts.append(f'<circle cx="68" cy="62" r="4.5" fill="{eye}"/>')
    return "".join(parts)


def mark_svg() -> str:
    """The standalone circular double-quail brand mark (512x512 viewBox)."""
    cream = "#f4ecdf"
    defs = (
        '<linearGradient id="cv-front" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#a06a45"/><stop offset="1" stop-color="#6f4329"/></linearGradient>'
        '<linearGradient id="cv-back" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#e2bf96"/><stop offset="1" stop-color="#c9996b"/></linearGradient>'
        '<clipPath id="cv-disc"><circle cx="256" cy="256" r="256"/></clipPath>'
    )
    birds = (
        f'<g transform="translate(164 52) scale(1.45)">{_quail("url(#cv-back)", "#d9b088")}</g>'
        f'<g transform="translate(10 96) scale(1.92)">'
        f'{_quail("url(#cv-front)", "#8a5a3b", wing="#b07d54", eye="#2b1b12", edge=cream)}</g>'
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512" role="img" aria-label="Covey">'
        f'<defs>{defs}</defs><circle cx="256" cy="256" r="256" fill="{cream}"/>'
        f'<g clip-path="url(#cv-disc)">{birds}</g></svg>\n'
    )


def mark_group(x: float, y: float, size: float, uid: str) -> str:
    """Embed the circular double-quail mark at (x, y) scaled to size x size."""
    k = size / 512.0
    cream = "#f4ecdf"
    gf, gb, cp = f"cvf{uid}", f"cvb{uid}", f"cvc{uid}"
    defs = (
        f'<linearGradient id="{gf}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#a06a45"/><stop offset="1" stop-color="#6f4329"/></linearGradient>'
        f'<linearGradient id="{gb}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#e2bf96"/><stop offset="1" stop-color="#c9996b"/></linearGradient>'
        f'<clipPath id="{cp}"><circle cx="256" cy="256" r="256"/></clipPath>'
    )
    birds = (
        f'<g transform="translate(164 52) scale(1.45)">{_quail(f"url(#{gb})", "#d9b088")}</g>'
        f'<g transform="translate(10 96) scale(1.92)">'
        f'{_quail(f"url(#{gf})", "#8a5a3b", wing="#b07d54", eye="#2b1b12", edge=cream)}</g>'
    )
    return (
        f'<g transform="translate({x} {y}) scale({k:.6f})"><defs>{defs}</defs>'
        f'<circle cx="256" cy="256" r="256" fill="{cream}"/><g clip-path="url(#{cp})">{birds}</g></g>'
    )


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def txt(x: float, y: float, s: str, size: float, fill: str, weight: int = 400, anchor: str = "start",
        font: str = SANS, extra: str = "") -> str:
    return (
        f'<text x="{x}" y="{y}" font-family=\'{font}\' font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}" {extra}>{esc(s)}</text>'
    )


def rect(x: float, y: float, w: float, h: float, r: float, fill: str, stroke: str | None = None,
         sw: float = 1.1, extra: str = "") -> str:
    st = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}"{st} {extra}/>'


# ---------------- hero ----------------


def hero(lang: str, th: str) -> str:
    c = T[th]
    zh = lang == "zh"
    W, H = 1200, 320
    tag = "一个人，带一支编程 Agent 队伍" if zh else "One person, a whole team of coding agents"
    sub = (
        "网页工作台与飞书双入口 · 管家与专项负责人 · 分层记忆 · 统一主目录 · 定时与条件回看 · 多设备"
        if zh
        else "Web workbench & Feishu · Butler & project leads · Scoped memory · Unified home · Revisits & schedules · Multi-device"
    )
    chips = (
        ["Claude Code", "Codex", "Antigravity", "dsh", "ACP"]
        if zh
        else ["Claude Code", "Codex", "Antigravity", "dsh", "ACP"]
    )
    s = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-label="Covey: {esc(tag)}">'
    ]
    s.append(rect(0.5, 0.5, W - 1, H - 1, 18, c["bg"], c["stroke"], 1.2))
    s.append(mark_group(72, 66, 96, f"h{lang}{th}"))
    s.append(txt(192, 134, "Covey", 72, c["text"], 700, extra='letter-spacing="-1.5"'))
    s.append(txt(74, 204, tag, 30 if zh else 28, c["text"], 600))
    s.append(txt(74, 240, sub, 16 if zh else 14.5, c["muted"], 400))

    cx = 74
    for label in chips:
        w = int(len(label) * 7.8 + 24)
        s.append(rect(cx, 260, w, 28, 14, c["box"], c["stroke"], 1.0))
        s.append(txt(cx + w / 2, 279, label, 13, c["text2"], 500, "middle", MONO))
        cx += w + 10

    # Right preview card: three minimalist state pills matching Covey's real board language.
    rx, ry = 830, 44
    s.append(rect(rx, ry, 308, 232, 14, c["box"], c["stroke"], 1.1))
    s.append(txt(rx + 20, ry + 32, "看板 · 此刻" if zh else "Board · Now", 14, c["muted"], 600))
    rows = [
        ("T7", "等你" if zh else "Waiting", c["orange"], "登录后跳到哪里？" if zh else "Where to go after login?"),
        ("T8", "在做" if zh else "Running", c["blue"], "补订单接口集成测试" if zh else "Order API integration tests"),
        ("T6", "有结果" if zh else "Result", c["green"], "依赖升级完成，回归全过" if zh else "Dependencies upgraded, green"),
    ]
    for i, (tid, st_word, col, title) in enumerate(rows):
        yy = ry + 50 + i * 56
        s.append(rect(rx + 16, yy, 276, 46, 10, c["inner"], c["stroke"], 1.0))
        s.append(rect(rx + 26, yy + 12, 34, 22, 6, c["accent_soft"]))
        s.append(txt(rx + 43, yy + 27, tid, 12.5, c["accent"], 700, "middle", MONO))
        s.append(txt(rx + 70, yy + 27, title, 13.5 if zh else 12.5, c["text"], 500))
        s.append(f'<circle cx="{rx + 276}" cy="{yy + 23}" r="4.5" fill="{col}"/>')
    s.append("</svg>\n")
    return "\n".join(s)


# ---------------- architecture (workflow-*-*.svg) ----------------


def workflow(lang: str, th: str) -> str:
    """Clean, quiet three-tier architecture diagram (surfaces -> Covey Bridge core -> harnesses & devices)."""
    c = T[th]
    zh = lang == "zh"
    W, H = 1120, 680

    def L(a: str, b: str) -> str:
        return a if zh else b

    s = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-label="{esc(L("Covey 整体架构：双入口、分层队伍与核心底座、多引擎多设备", "Covey architecture: two surfaces, agent team core, harnesses and devices"))}">'
    ]
    s.append(
        "<defs>"
        f'<marker id="arr" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M0,1 L9,5 L0,9 z" fill="{c["arrow"]}"/></marker>'
        f'<marker id="arra" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M0,1 L9,5 L0,9 z" fill="{c["accent"]}"/></marker>'
        "</defs>"
    )
    s.append(rect(0.5, 0.5, W - 1, H - 1, 16, c["bg"], c["stroke"], 1.2))

    def arrow(d: str, accent: bool = False, dash: bool = False) -> str:
        col = c["accent"] if accent else c["arrow"]
        mk = "arra" if accent else "arr"
        ds = ' stroke-dasharray="4 4"' if dash else ""
        return f'<path d="{d}" fill="none" stroke="{col}" stroke-width="1.4"{ds} marker-end="url(#{mk})"/>'

    # ---- Top tier: two surfaces sharing one record store ----
    s.append(txt(40, 30, L("双入口 · 读写同一份记录", "Two surfaces · one shared record store"), 12.5, c["muted"], 600))

    s.append(rect(40, 44, 504, 78, 12, c["box"], c["stroke"], 1.1))
    s.append(txt(60, 72, L("网页工作台（桌面 · 手机 PWA · 飞书内嵌标签）", "Web workbench (Desktop · Mobile PWA · Feishu chat tab)"), 15.5 if zh else 14.5, c["text"], 600))
    s.append(txt(60, 98, L("看板 · 大厅 · 专项页 · 话题执行流 · 记忆 · 工作空间 · 周期任务", "Board · Room · Projects · Topic streams · Memory · Workspace · Schedules"), 12.5 if zh else 11.4, c["text2"]))

    s.append(rect(576, 44, 504, 78, 12, c["box"], c["stroke"], 1.1))
    s.append(txt(596, 72, L("飞书（私聊 · 交互卡片 · 群聊）", "Feishu (Private chat · Interactive cards · Group chats)"), 15.5 if zh else 14.5, c["text"], 600))
    s.append(txt(596, 98, L("零公网长连接 · 问题卡一键拍板 · /p 直达负责人 · 手机随时收提醒", "Zero-public-IP WebSocket · One-tap decisions · /p lead shortcuts · Mobile alerts"), 12.5 if zh else 11.4, c["text2"]))

    s.append(f'<path d="M292,124 V166" fill="none" stroke="{c["arrow"]}" stroke-width="1.4" marker-start="url(#arr)" marker-end="url(#arr)"/>')
    s.append(txt(304, 150, L("双向同步（Bridge 主动出站）", "Two-way sync (outbound from Bridge)"), 12, c["muted"]))
    s.append(f'<path d="M828,124 V166" fill="none" stroke="{c["arrow"]}" stroke-width="1.4" marker-start="url(#arr)" marker-end="url(#arr)"/>')
    s.append(txt(840, 150, L("飞书 SDK 长连接 + CardKit", "Feishu SDK WebSocket + CardKit"), 12, c["muted"]))

    # ---- Middle tier: Covey Bridge core ----
    s.append(rect(24, 170, 1072, 314, 16, c["bg"], c["frame"], 1.4))
    s.append(mark_group(44, 184, 30, f"w{lang}{th}"))
    s.append(txt(84, 205, "Covey Bridge", 16.5, c["text"], 700))
    s.append(txt(206, 205, L("运行在你自己开发机上的常驻服务 · 每轮任务独立进程，重启与升级不中断", "Always-on daemon on your own dev machine · One process per turn, survives restarts & upgrades"), 12.5 if zh else 12, c["muted"]))

    # Core left: warm-highlighted agent team
    s.append(rect(44, 224, 540, 240, 12, c["core_bg"], c["core_stroke"], 1.2))
    s.append(txt(64, 250, L("分层队伍 · 管家先接话，跨天多线交给负责人", "Layered agent team · Butler dispatches, leads own multi-day work"), 14.5 if zh else 13.5, c["accent"], 600))

    # Butler box
    s.append(rect(64, 268, 134, 96, 10, c["inner"], c["core_stroke"], 1.1))
    s.append(txt(80, 294, L("管家", "Butler"), 15, c["text"], 600))
    s.append(txt(80, 316, L("快答 / 补任务说明", "Quick reply / brief"), 11.5, c["text2"]))
    s.append(txt(80, 334, L("分派话题与专项", "Opens topics & leads"), 11.5, c["text2"]))
    s.append(txt(80, 352, L("合并带回结论", "Relays conclusions"), 11.5, c["muted"]))

    # Ordinary topic box (top right inside core)
    s.append(rect(236, 268, 150, 74, 10, c["inner"], c["stroke"], 1.1))
    s.append(txt(250, 292, L("普通话题 × N", "Topics × N"), 14, c["text"], 600))
    s.append(txt(250, 312, L("独立会话 · 独立进程", "Own session & process"), 11.5, c["text2"]))
    s.append(txt(250, 330, L("单线任务默认直接做完", "Topic-first by default"), 11.5, c["muted"]))

    # Project lead box (bottom middle inside core)
    s.append(rect(236, 356, 150, 90, 10, c["inner"], c["core_stroke"], 1.1))
    s.append(txt(250, 380, L("专项负责人", "Project lead"), 14, c["text"], 600))
    s.append(txt(250, 400, L("只读不写代码", "Read-only coordinator"), 11.5, c["text2"]))
    s.append(txt(250, 418, L("拆活 · 派发 · 跟进收尾", "Splits, tracks, wraps up"), 11.5, c["text2"]))
    s.append(txt(250, 436, L("独立选 Harness / 模型", "Own harness & model"), 11.5, c["muted"]))

    # Project member topics + Question gate (right inside core)
    s.append(rect(416, 268, 148, 74, 10, c["inner"], c["stroke"], 1.1))
    s.append(txt(430, 292, L("问题卡确认", "Decision gate"), 14, c["orange"], 600))
    s.append(txt(430, 312, L("部署 / 删除 / 花钱", "Deploy / delete / spend"), 11.5, c["text2"]))
    s.append(txt(430, 330, L("外发 / 占机器必问你", "Send / reserve: ask first"), 11.5, c["muted"]))

    s.append(rect(416, 356, 148, 90, 10, c["inner"], c["stroke"], 1.1))
    s.append(txt(430, 380, L("专项的话题 × N", "Project topics × N"), 13.5 if zh else 13, c["text"], 600))
    s.append(txt(430, 400, L("各自推进独立子线", "Parallel sub-tracks"), 11.5, c["text2"]))
    s.append(txt(430, 418, L("做完回报叫醒负责人", "Receipts wake the lead"), 11.5, c["text2"]))
    s.append(txt(430, 436, L("可随时换引擎接着聊", "Mid-run model switch"), 11.5, c["muted"]))

    # Internal arrows in core
    s.append(arrow("M198,302 H234", accent=True))
    s.append(arrow("M198,334 H216 V400 H234", accent=True))
    s.append(arrow("M386,400 H414", accent=True))
    s.append(arrow("M386,302 H414", accent=False))
    s.append(arrow("M490,356 V344", accent=False))

    # Footer note inside left box
    s.append(txt(64, 444, L("撞上限流或故障自动重试恢复", "Auto-retry on limits & faults"), 11.5 if zh else 11, c["muted"]))

    # Core right: three vertical pillars (Memory / Unified Home & Repo Map / Revisits & Schedules)
    px, pw = 602, 474
    pillars = [
        (
            224,
            L("分层记忆 · 有来源、要审核、会自己长", "Scoped memory · sourced, reviewed, self-learning"),
            L("规矩 / 资料 / 决定 × 全局 / 专项 / 话题；冲突听范围小的", "Rules / Notes / Decisions × Global / Project / Topic; narrower wins"),
            L("锁定来源（你说的 / 负责人记的 / 自动学的），推断全局与高危放行先进待审核", "Channel-locked provenance; inferred global & high-risk grants wait for your review"),
        ),
        (
            308,
            L("统一主目录与常用路径 · 告别开工前选目录", "Unified home & repo map · no directory picker upfront"),
            L("新话题一律从主目录启动，按 repos.md 认识本机与远端仓库和目录", "Every topic starts in one home and finds local or remote repos via repos.md"),
            L("改代码用 covey repo use --write 按话题建 worktree；外部话题屏蔽本地路径", "covey repo use --write isolates topic worktrees; external topics skip local paths"),
        ),
        (
            392,
            L("定时回看、条件回看与周期任务 · 交出去就能走开", "Revisits, conditional checks & schedules · hand off and walk away"),
            L("等训练 / CI / 部署约好到点回来看，无变化静默续约、不刷屏打扰", "Topics schedule revisits and release slots; quiet re-arm when unchanged"),
            L("中文规则周期任务交管家分派；可选条件命令（不经模型）满足即提前叫醒", "Human-readable schedules to butler; optional shell-free check commands wake early"),
        ),
    ]
    for py, head, line1, line2 in pillars:
        s.append(rect(px, py, pw, 72, 10, c["box"], c["stroke"], 1.1))
        s.append(txt(px + 16, py + 23, head, 13.5 if zh else 12.8, c["text"], 600))
        s.append(txt(px + 16, py + 43, line1, 11.8 if zh else 11.2, c["text2"]))
        s.append(txt(px + 16, py + 61, line2, 11.5 if zh else 11.0, c["muted"]))

    # Arrows from core to bottom execution tier
    s.append(arrow("M210,484 V534"))
    s.append(txt(222, 514, L("按各自能力统一调度", "Unified capability dispatch"), 12, c["muted"]))
    s.append(arrow("M560,484 V534"))
    s.append(txt(572, 514, L("免密 SSH + 单文件小程序", "SSH + single-file shim"), 12, c["muted"]))
    s.append(arrow("M910,534 V486"))
    s.append(txt(898, 514, L("TLS 主动连回（不开端口）", "Outbound TLS (no open ports)"), 12, c["muted"], anchor="end"))

    # ---- Bottom tier: Harnesses & Multi-device ----
    s.append(rect(40, 538, 340, 114, 12, c["box"], c["stroke"], 1.1))
    s.append(txt(60, 566, L("本机多 Harness（不绑死厂商）", "Local harnesses (vendor-neutral)"), 14.5 if zh else 14, c["text"], 600))
    s.append(txt(60, 592, "Claude Code · Codex · Antigravity", 12.5, c["text2"], 500, font=MONO))
    s.append(txt(60, 612, L("DeepSeek Harness (dsh) · ACP（按需）", "DeepSeek Harness (dsh) · ACP (opt-in)"), 12.2 if zh else 11.8, c["text2"]))
    s.append(txt(60, 636, L("前 4 个均可当管家与负责人；多账号额度池接力", "First 4 can run butler & leads · multi-account quota pools"), 11.5 if zh else 11, c["muted"]))

    s.append(rect(400, 538, 340, 114, 12, c["box"], c["stroke"], 1.1))
    s.append(txt(420, 566, L("多设备通道（开发中，按需开启）", "Device channel (in dev, opt-in)"), 14.5 if zh else 14, c["text"], 600))
    s.append(txt(420, 592, "covey device · Codex exec-server", 12.5, c["text2"], 500, font=MONO))
    s.append(txt(420, 612, L("跨机读写 / 跑命令 / 托管后台任务，远端免装 Harness", "Remote files, commands & jobs (no remote install)"), 12.2 if zh else 11.4, c["text2"]))
    s.append(txt(420, 636, L("七道防护：只读默认 · 危险命令拦下 · 凭据隔离 · 审计", "7 safeguards: read-only default, blocked ops, secret isolation"), 11.5 if zh else 10.6, c["muted"]))

    s.append(rect(760, 538, 320, 114, 12, c["box"], c["stroke"], 1.1))
    s.append(txt(780, 566, L("常驻监控节点（按需开启）", "Always-on nodes (opt-in)"), 14.5 if zh else 14, c["text"], 600))
    s.append(txt(780, 592, "Linux · macOS · WSL2 · GPU", 12.5, c["text2"], 500, font=MONO))
    s.append(txt(780, 612, L("实时上报 CPU / 内存 / 磁盘 / GPU 与离线告警", "Live CPU, memory, disk, GPU metrics & offline alerts"), 12.2 if zh else 11.5, c["text2"]))
    s.append(txt(780, 636, L("网页「工作空间」合一管理本机、设备与常用路径", "Unified with home & repo map in Web Workspace"), 11.5 if zh else 11, c["muted"]))

    s.append("</svg>\n")
    return "\n".join(s)


def write_all(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for lang in ("zh", "en"):
        for th in ("dark", "light"):
            (out / f"hero-{lang}-{th}.svg").write_text(hero(lang, th), encoding="utf-8")
            (out / f"workflow-{lang}-{th}.svg").write_text(workflow(lang, th), encoding="utf-8")
    (out / "covey-mark.svg").write_text(mark_svg(), encoding="utf-8")


def main() -> int:
    write_all(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs/media/brand")
    return 0


if __name__ == "__main__":
    sys.exit(main())
