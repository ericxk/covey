"""The web workbench's design tokens: every colour, scale and motion value of its stylesheets, in one table (docs/ui.md 样式分层与设计令牌).

web/client/src/cv/tokens.css is generated from here and never edited by hand: ``sheet()`` goes out with ``look.export()``
(scripts/export_look.py writes it to web/client/src/cv/look.json) and web/scripts/gen-look.mjs prints it as tokens.css.
core/look.py reads the web page's state colours, its brand and the topics' colours here, so the cards, the web page and
its two themes say one thing.

The parts, in the order tokens.css has them:

- ``SCALES`` and ``UI_SCALES`` (``:root``): spacing, radii, layers, touch sizes, type and motion, the same in both themes.
- ``SHADCN_DARK`` / ``SHADCN_LIGHT``: the base colours html, body and the platform's components read, under shadcn's names
  (the Tailwind classes ``bg-primary``, ``bg-accent``… read them through web/client/src/tailwind-theme.css).
- ``LEGACY_DARK`` / ``LEGACY_DARK_ONLY`` / ``LEGACY_LIGHT``: the colours the workbench's pages of today read (暖石纸感). They
  go, group by group, as the pages move onto the components of web/client/src/components/ui.
- ``UI``: the colours of 方案 A v2, the ones those components read, each a (light, dark) pair; the topics' soft tints
  (``topic_tints``) are worked out from ``TOPIC_COLORS`` and added to them.
- ``KEYBOARD`` (``@layer state``): what the open soft keyboard changes.
"""
from __future__ import annotations

# A topic's own colour (docs/ui.md 4 话题头像): the ground of the badge that carries its T number where a picture was,
# white words on it. Twelve deep tones round the colour wheel, each at least 4.9:1 against white (WCAG AA) in light
# and dark mode alike, so the number reads at any length, one digit or five. A colour says which topic, never its state:
# the states are tags, a light ground under coloured words. core/look.py ``topic_color``: the colour of a T number.
TOPIC_COLORS = ("#BE185D", "#C2410C", "#A16207", "#4D7C0F", "#15803D", "#0F766E",
                "#0369A1", "#1D4ED8", "#4F46E5", "#6D28D9", "#A21CAF", "#475569")
# Consecutive numbers TOPIC_STEP apart on the wheel (coprime with its 12): neighbours never share a colour, and twelve in
# a row never repeat one.
TOPIC_STEP = 5

# The lowest contrast any words of ``UI`` have against the ground they sit on (WCAG AA for body text); ``topic_tints`` aims
# a little above it so rounding never lands under.
AA = 4.5
TINT_AIM = 4.6

# Scales on :root, the same in both themes: the 4px grid, radii, layers, touch sizes, the type scale and its weights, the
# safe area (the one place env(safe-area-inset-*) is read), fonts and the shared ease.
SCALES = (
    ("4px 栅格间距刻度", {
        "--sp-1": "4px",
        "--sp-2": "8px",
        "--sp-3": "12px",
        "--sp-4": "16px",
        "--sp-5": "20px",
        "--sp-6": "24px",
        "--sp-8": "32px",
    }),
    ("圆角刻度（--r-xs 保留为 --r-sm 别名兼容旧引用；--r-sheet 为桌面大通纸，--r-composer 为桌面悬浮输入卡）", {
        "--r-xs": "6px",
        "--r-sm": "6px",
        "--r-md": "8px",
        "--r-lg": "12px",
        "--r-sheet": "12px",
        "--r-composer": "20px",
        "--r-pill": "999px",
    }),
    ("全站统一层级刻度：内容 < 吸顶 < 浮钮 < 遮罩 < 底部抽屉 < 模态弹层 < 看图/大表 < 命令面板 < 图片标注 < 通知条", {
        "--z-content": "0",
        "--z-sticky": "10",
        "--z-float": "25",
        "--z-mask": "49",
        "--z-sheet": "50",
        "--z-modal": "60",
        "--z-viewer": "70",
        "--z-command": "75",
        "--z-annotator": "80",
        "--z-toast": "90",
    }),
    ("触控热区下限：手机可点击目标至少 44px，相邻热区间距至少 8px", {
        "--hit": "44px",
        "--hit-gap": "8px",
        "--tabbar-h": "58px",
    }),
    ("5 档字号刻度（12 / 14 / 16 / 20 / 28，另 11px 仅用于极小数字角标）；手机输入框恒 16px 防 iOS 自动缩放", {
        "--fs-badge": "11px",
        "--fs-xs": "12px",
        "--fs-sm": "14px",
        "--fs-md": "16px",
        "--fs-lg": "20px",
        "--fs-xl": "28px",
    }),
    ("语义字阶（全部收束到上述 5 档刻度）", {
        "--fs-note": "var(--fs-xs)",
        "--lh-note": "18px",
        "--fs-sub": "var(--fs-xs)",
        "--lh-sub": "18px",
        "--fs-ui": "var(--fs-sm)",
        "--lh-ui": "20px",
        "--fs-body": "var(--fs-md)",
        "--lh-body": "24px",
        "--fs-title": "var(--fs-lg)",
        "--lh-title": "28px",
        "--fs-num": "var(--fs-lg)",
        "--lh-num": "28px",
        "--fs-input": "var(--fs-md)",
    }),
    ("中文字重只用 400 / 500 / 600", {
        "--fw-normal": "400",
        "--fw-medium": "500",
        "--fw-semibold": "600",
    }),
    ("安全区：全站仅在此读取 env(safe-area-inset-*)，其余样式统一引用变量", {
        "--sa-t": "env(safe-area-inset-top, 0px)",
        "--sa-b": "env(safe-area-inset-bottom, 0px)",
        "--sa-l": "env(safe-area-inset-left, 0px)",
        "--sa-r": "env(safe-area-inset-right, 0px)",
    }),
    ("公共遮罩色与字体族", {
        "--overlay-scrim": "rgba(15, 18, 24, 0.48)",
        "--font": "\"Covey Quote\", -apple-system, BlinkMacSystemFont, \"Segoe UI Variable Text\", \"Segoe UI\", \"Inter\", \"PingFang SC\", \"Hiragino Sans GB\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", \"Noto Sans SC\", \"Noto Sans CJK SC\", \"Source Han Sans SC\", sans-serif, \"Apple Color Emoji\", \"Segoe UI Emoji\"",
        "--mono": "ui-monospace, \"SF Mono\", SFMono-Regular, \"JetBrains Mono\", \"Cascadia Mono\", Menlo, Consolas, \"PingFang SC\", \"Microsoft YaHei UI\", \"Noto Sans SC\", \"Noto Sans CJK SC\", \"DejaVu Sans Mono\", monospace",
        "--ease": "cubic-bezier(0.22, 1, 0.36, 1)",
    }),
)

# What 方案 A v2's components measure with, beside the scales above: their radii, the heights of their controls on a
# computer (a phone takes --hit, 44px), body text's line height, the layers their pop-ups float on, and motion. Two
# durations carry most of it (150ms for colour, 250ms for size, as kaze and Impeccable have it); the named ones are the five
# motions of the spec (滑移悬停底块 220ms, 折叠 360ms, 翻题竖滑 360ms, 徽标轻弹 300ms, 逐条错开 100ms). Motion that reports a
# state (a switch, a panel's height, a badge) never overshoots: one ease-out curve, no spring.
UI_SCALES = (
    ("方案 A v2 组件刻度：圆角（芯片、控件、卡片、胶囊）、电脑上控件的三档高度（手机一律 --hit）、正文行高", {
        "--ui-r-chip": "6px",
        "--ui-r-ctl": "10px",
        "--ui-r-card": "14px",
        "--ui-r-pill": "999px",
        "--ui-ctl-sm": "28px",
        "--ui-ctl-md": "32px",
        "--ui-ctl-lg": "36px",
        "--ui-lh-body": "1.64",
    }),
    ("组件弹层的层级：浮层（弹出框、菜单、下拉）在模态之上、命令面板之下，提示在最上面、通知条之下", {
        "--z-popover": "65",
        "--z-tooltip": "85",
    }),
    ("动效：颜色 150ms、尺寸 250ms 两档为主，五项动效各有名字；一条不回弹的减速曲线，翻题用更柔的一条", {
        "--ui-ease": "cubic-bezier(0.23, 1, 0.32, 1)",
        "--ui-ease-slide": "cubic-bezier(0.22, 1, 0.36, 1)",
        "--ui-dur-color": "150ms",
        "--ui-dur-size": "250ms",
        "--ui-dur-glide": "220ms",
        "--ui-dur-pop": "300ms",
        "--ui-dur-fold": "360ms",
        "--ui-dur-slide": "360ms",
        "--ui-stagger": "100ms",
    }),
)

# The base colours under shadcn's names on :root (dark): html and body, the platform toolkit's components and the few
# Tailwind classes of shadcn's (bg-primary, bg-accent…) read them. --accent stays a neutral grey (the skeleton reads it).
SHADCN_DARK = (
    ("", {
        "--opaque-button-border-intensity": "-8",
    }),
    ("暖石纸感深色根底色（同步给 html / body 与 shadcn / antd 基础组件）", {
        "--background": "#141311",
        "--foreground": "#EFECE6",
        "--card": "#1E1D1A",
        "--card-foreground": "#EFECE6",
        "--popover": "#1E1D1A",
        "--popover-foreground": "#EFECE6",
        "--primary": "#68A2FF",
        "--primary-foreground": "#FFFFFF",
        "--secondary": "#201F1B",
        "--secondary-foreground": "#EFECE6",
        "--muted": "#201F1B",
        "--muted-foreground": "#A6A094",
        "--accent": "#2A2823",
        "--accent-foreground": "#EFECE6",
        "--info": "#68A2FF",
        "--info-foreground": "#EFECE6",
        "--destructive": "#F47276",
        "--destructive-foreground": "#FFFFFF",
        "--success": "#3DD68C",
        "--success-foreground": "#141311",
        "--warning": "#F5A524",
        "--warning-foreground": "#111317",
        "--border": "rgba(245, 240, 230, 0.10)",
        "--input": "rgba(245, 240, 230, 0.16)",
        "--ring": "#68A2FF",
        "--chart-1": "#68A2FF",
        "--chart-2": "#3DD68C",
        "--chart-3": "#F5A524",
        "--chart-4": "#F47276",
        "--chart-5": "#A6A094",
        "--sidebar": "#181714",
        "--sidebar-foreground": "#EFECE6",
        "--sidebar-primary": "#68A2FF",
        "--sidebar-primary-foreground": "#FFFFFF",
        "--sidebar-accent": "rgba(104, 162, 255, 0.16)",
        "--sidebar-accent-foreground": "#68A2FF",
        "--sidebar-border": "rgba(245, 240, 230, 0.10)",
        "--sidebar-ring": "#68A2FF",
        "--button-outline": "rgba(245, 240, 230, 0.12)",
        "--badge-outline": "rgba(245, 240, 230, 0.08)",
        "--elevate-1": "rgba(245, 240, 230, 0.04)",
        "--elevate-2": "rgba(245, 240, 230, 0.08)",
    }),
    ("", {
        "--primary-border": "hsl(from hsl(221 83% 53%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--secondary-border": "hsl(from hsl(40 12% 16%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--destructive-border": "hsl(from hsl(2 84% 62%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--accent-border": "hsl(from hsl(40 12% 18%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--muted-border": "hsl(from hsl(40 12% 16%) h s calc(l + var(--opaque-button-border-intensity)))",
    }),
)

# The same in light, on html[data-theme="light"] and .cv.light.
SHADCN_LIGHT = (
    ("", {
        "--background": "#FAF9F6",
        "--foreground": "#1C1B18",
        "--card": "#FFFFFF",
        "--card-foreground": "#1C1B18",
        "--popover": "#FFFFFF",
        "--popover-foreground": "#1C1B18",
        "--primary": "#1F54C7",
        "--primary-foreground": "#FFFFFF",
        "--secondary": "#F0EDE6",
        "--secondary-foreground": "#1C1B18",
        "--muted": "#F0EDE6",
        "--muted-foreground": "#5B574E",
        "--accent": "#E6E2D9",
        "--accent-foreground": "#1C1B18",
        "--info": "#1E54CC",
        "--info-foreground": "#FFFFFF",
        "--destructive": "#B82626",
        "--destructive-foreground": "#FFFFFF",
        "--success": "#147548",
        "--success-foreground": "#FFFFFF",
        "--warning": "#9A4600",
        "--warning-foreground": "#FFFFFF",
        "--border": "rgba(28, 27, 24, 0.10)",
        "--input": "rgba(28, 27, 24, 0.16)",
        "--ring": "#1F54C7",
        "--chart-1": "#1F54C7",
        "--chart-2": "#147548",
        "--chart-3": "#9A4600",
        "--chart-4": "#B82626",
        "--chart-5": "#5B574E",
        "--sidebar": "#F3F1EB",
        "--sidebar-foreground": "#1C1B18",
        "--sidebar-primary": "#1F54C7",
        "--sidebar-primary-foreground": "#FFFFFF",
        "--sidebar-accent": "#EBF1FC",
        "--sidebar-accent-foreground": "#1F54C7",
        "--sidebar-border": "rgba(28, 27, 24, 0.10)",
        "--sidebar-ring": "#1F54C7",
        "--button-outline": "rgba(28, 27, 24, 0.12)",
        "--badge-outline": "rgba(28, 27, 24, 0.06)",
        "--elevate-1": "rgba(28, 27, 24, 0.03)",
        "--elevate-2": "rgba(28, 27, 24, 0.08)",
    }),
)

# The workbench's colours of today on .cv (dark, the default): 暖石纸感. Every page of web/client/src/cv reads them.
LEGACY_DARK = (
    ("表面：暖黑曜石主底、侧栏、抬升浮层与层级面板", {
        "--bg": "#141311",
        "--bg-canvas": "#141311",
        "--surface": "#1E1D1A",
        "--side": "#181714",
        "--side-bg": "#181714",
        "--bg-rail": "#181714",
        "--bg-subtle": "#201F1B",
        "--bg-hover": "#2A2823",
        "--bg-tabbar": "#181714",
        "--code-bg": "#1B1A17",
        "--s1": "#141311",
        "--s2": "#1E1D1A",
        "--s3": "#262420",
        "--s4": "#2E2C27",
        "--hover": "#2A2823",
        "--sel": "#302D27",
    }),
    ("线：柔和暖石发丝线与加强线", {
        "--hairline": "rgba(245, 240, 230, 0.09)",
        "--hairline-strong": "rgba(245, 240, 230, 0.16)",
        "--line": "rgba(245, 240, 230, 0.10)",
        "--line2": "rgba(245, 240, 230, 0.22)",
    }),
    ("字：主字、次字、说明、最淡与正文阅读色", {
        "--ink": "#EFECE6",
        "--ink-2": "#B8B3A8",
        "--ink-3": "#A6A094",
        "--t1": "#EFECE6",
        "--t2": "#B8B3A8",
        "--t3": "#A6A094",
        "--t4": "#969084",
        "--input-placeholder": "#787368",
        "--read": "var(--lk-read)",
    }),
    ("品牌与主按钮（不覆写 shadcn 中性 --accent，避免骨架屏与排版代码块变蓝）", {
        "--accent-soft": "rgba(104, 162, 255, 0.16)",
        "--a1": "#68A2FF",
        "--a2": "#68A2FF",
        "--accent-t": "#68A2FF",
        "--accent-bg": "rgba(104, 162, 255, 0.16)",
        "--btn-bg": "#2D5EC9",
        "--btn-bg-hover": "#3B72EB",
        "--btn-fg": "#FFFFFF",
        "--btn-pri": "#EFECE6",
        "--btn-pri-hover": "#FFFFFF",
        "--btn-pri-ink": "#141311",
    }),
    ("共用 look.py 四分状态色（深色，正文与角标均过对比度门槛）", {
        "--wait": "#F5A524",
        "--wait-bg": "#261D12",
        "--wait-tint": "rgba(245, 165, 36, 0.10)",
        "--warn-soft": "#261D12",
        "--run": "#68A2FF",
        "--run-bg": "#162238",
        "--run-soft": "#162238",
        "--done": "#3DD68C",
        "--ok-bg": "#13261D",
        "--res-soft": "#13261D",
        "--fail": "#F47276",
        "--fail-t": "#F47276",
        "--stop-bg": "#2B1718",
        "--stop-soft": "#2B1718",
        "--stop": "#A6A094",
        "--mute-bg": "rgba(245, 240, 230, 0.08)",
        "--step-done": "#A6A094",
    }),
    ("深色琥珀角标配深墨字（实测对比度 9.11:1 >= 8:1）", {
        "--badge-bg": "#F5A524",
        "--badge-ink": "#111317",
        "--badge-wait-bg": "#F5A524",
        "--badge-wait-fg": "#111317",
        "--bar-actual": "#7B859E",
    }),
    ("9 态状态词表（与 look.py 同源四分色相）", {
        "--st-waiting": "#F5A524",
        "--st-stuck": "#F5A524",
        "--st-running": "#68A2FF",
        "--st-result": "#3DD68C",
        "--st-stopped": "#F47276",
        "--st-queued": "#A6A094",
        "--st-done": "#A6A094",
        "--st-cancelled": "#A6A094",
        "--st-idle": "#A6A094",
        "--st-project": "var(--t3)",
    }),
    ("兼容旧组件的 --lk-* 语义映射", {
        "--lk-brand": "#68A2FF",
        "--lk-surface": "#141311",
        "--lk-panel": "#1E1D1A",
        "--lk-raised": "#262420",
        "--lk-line": "rgba(245, 240, 230, 0.10)",
        "--lk-line2": "rgba(245, 240, 230, 0.18)",
        "--lk-text": "#EFECE6",
        "--lk-sub": "#B8B3A8",
        "--lk-muted": "#A6A094",
        "--lk-faint": "#969084",
    }),
    ("结论带与克制表面（无紫蓝渐变光晕）", {
        "--band-top": "#1E1D1A",
        "--band-bottom": "#1E1D1A",
        "--band-line": "rgba(245, 240, 230, 0.10)",
        "--band-bg": "#1E1D1A",
        "--band-edge": "inset 0 0 0 1px rgba(245, 240, 230, 0.09)",
        "--band-grid": "rgba(245, 240, 230, 0.04)",
        "--num-grad": "none",
        "--grid": "rgba(245, 240, 230, 0.025)",
        "--glow": "0",
        "--hi": "inset 0 1px 0 rgba(255, 255, 255, 0.04)",
    }),
    ("阴影", {
        "--shadow": "0 12px 32px rgba(0, 0, 0, 0.56)",
        "--shadow-sm": "0 1px 2px rgba(0, 0, 0, 0.35)",
        "--elev-shadow": "0 12px 32px rgba(0, 0, 0, 0.56)",
        "--dock-shadow": "0 -6px 20px rgba(0, 0, 0, 0.34)",
    }),
    ("用户气泡与对话场景（柔和石板蓝调，与暖黑曜石主底及助手回复自然分层）", {
        "--owner-bubble": "#1D2A40",
        "--said-bg": "#1D2A40",
        "--said-line": "rgba(104, 162, 255, 0.22)",
        "--room-feed": "#141311",
        "--room-um-bg": "#1D2A40",
        "--room-um-line": "rgba(104, 162, 255, 0.22)",
        "--room-msg-bg": "#1E1D1A",
        "--room-msg-line": "rgba(245, 240, 230, 0.10)",
        "--topic-who-bg": "#1B1A17",
        "--topic-who-top": "rgba(245, 240, 230, 0.10)",
        "--topic-who-bot": "rgba(245, 240, 230, 0.09)",
        "--mcomp-bg": "#22211D",
        "--mcomp-btn-bg": "#2E2C27",
    }),
    ("会话体检构成条冷色刻度与图片标注暗画布衬底", {
        "--sx-tools": "#68A2FF",
        "--sx-chat": "#2DD4BF",
        "--sx-sys": "#94A3B8",
        "--sx-rules": "#818CF8",
        "--sx-think": "#64748B",
        "--sx-track": "#262420",
        "--ia-scrim": "rgba(12, 11, 10, 0.88)",
        "--ia-stage-bg": "#141311",
        "--ia-canvas-bg": "#1E1D1A",
        "--ia-ink-on-accent": "#FFFFFF",
    }),
    ("桌面顶栏三档标签与分段标签语义色（方案 B · 极简通纸 · 深色）", {
        "--wt-bar-bg": "#131210",
        "--wt-bar-line": "transparent",
        "--wt-tab-on-bg": "#24221F",
        "--wt-tab-on-line": "rgba(245, 240, 230, 0.14)",
        "--wt-tab-on-shadow": "0 1px 2px rgba(0, 0, 0, 0.36)",
        "--wt-tab-pane-bg": "#1B1A17",
        "--wt-tab-pane-line": "rgba(245, 240, 230, 0.08)",
        "--wt-tab-pane-ink": "#C2BDB2",
        "--wt-tab-idle-ink": "#969085",
        "--wt-tab-hover-bg": "rgba(245, 240, 230, 0.06)",
        "--wt-sep": "rgba(245, 240, 230, 0.14)",
        "--wt-sw-bg": "#1B1A17",
        "--seg-track-bg": "#131210",
        "--seg-on-line": "rgba(245, 240, 230, 0.14)",
    }),
    ("桌面多窗格分屏语义色（方案 B · 极简通纸 · 深色：窗格头与大通纸同底，靠序号/字色辨焦）", {
        "--pane-head-focus": "#1A1917",
        "--pane-head-idle": "#1A1917",
        "--pane-head-idle-ink": "#969085",
        "--pane-divider": "rgba(245, 240, 230, 0.10)",
        "--pane-grip": "rgba(245, 240, 230, 0.34)",
        "--pane-focus-bar": "#68A2FF",
        "--pane-idx-bg": "rgba(245, 240, 230, 0.14)",
        "--pane-idx-fg": "#DED9CF",
        "--pane-idx-focus-bg": "#68A2FF",
        "--pane-idx-focus-fg": "#111317",
        "--drop-bg": "rgba(104, 162, 255, 0.14)",
        "--drop-line": "rgba(104, 162, 255, 0.62)",
        "--drop-pill-bg": "#1C2B42",
        "--drop-pill-fg": "#D6E6FF",
    }),
    ("桌面极简通纸两档表面与 20px 悬浮输入卡语义色（深色）", {
        "--d-shell-bg": "#131210",
        "--d-paper-bg": "#1A1917",
        "--d-paper-line": "rgba(245, 240, 230, 0.09)",
        "--d-paper-shadow": "0 4px 16px rgba(0, 0, 0, 0.36)",
        "--d-dock-bg": "#161513",
        "--d-comp-bg": "#262420",
        "--d-comp-line": "rgba(245, 240, 230, 0.22)",
        "--d-comp-focus-line": "rgba(104, 162, 255, 0.50)",
        "--d-comp-shadow": "0 10px 28px -4px rgba(0, 0, 0, 0.52), inset 0 1px 0 rgba(255, 255, 255, 0.07)",
        "--d-comp-focus-shadow": "0 14px 34px -4px rgba(0, 0, 0, 0.62), inset 0 1px 0 rgba(255, 255, 255, 0.10), 0 0 0 3px rgba(104, 162, 255, 0.14)",
        "--d-ask-bg": "#241F17",
        "--d-ask-line": "rgba(245, 165, 36, 0.24)",
        "--d-chip-bg": "#24221E",
        "--d-um-bg": "#1D2A40",
        "--d-um-line": "rgba(104, 162, 255, 0.22)",
    }),
    ("通用聊天语义色（暖石深色板，全站唯一色值源，imChat.css 零裸 hex）", {
        "--im-unread-red": "#D93838",
        "--im-unread-red-fg": "#FFFFFF",
        "--im-unread-muted": "#52504A",
        "--im-unread-muted-fg": "#EFECE6",
        "--im-pin-toggle-bg": "#2A2823",
        "--im-card-bg": "#1E1D1A",
        "--im-card-line": "rgba(245, 240, 230, 0.13)",
        "--im-card-code-bg": "rgba(245, 240, 230, 0.08)",
        "--im-card-panel-bg": "rgba(245, 240, 230, 0.035)",
        "--im-bullet": "#68A2FF",
        "--im-hover-row": "rgba(245, 240, 230, 0.04)",
        "--im-highlight-flash": "rgba(104, 162, 255, 0.22)",
        "--im-tone-default-bg": "rgba(245, 240, 230, 0.06)",
        "--im-tone-default-fg": "#DED9CF",
        "--im-tone-blue-bg": "rgba(104, 162, 255, 0.16)",
        "--im-tone-blue-fg": "#7DB0FF",
        "--im-tone-cyan-bg": "rgba(45, 212, 191, 0.16)",
        "--im-tone-cyan-fg": "#4DE0CE",
        "--im-tone-green-bg": "rgba(61, 214, 140, 0.16)",
        "--im-tone-green-fg": "#4DE09B",
        "--im-tone-yellow-bg": "rgba(245, 165, 36, 0.16)",
        "--im-tone-yellow-fg": "#F7B74F",
        "--im-tone-orange-bg": "rgba(251, 146, 60, 0.16)",
        "--im-tone-orange-fg": "#FCA45D",
        "--im-tone-red-bg": "rgba(244, 114, 118, 0.16)",
        "--im-tone-red-fg": "#F78A8E",
        "--im-tone-pink-bg": "rgba(244, 114, 182, 0.16)",
        "--im-tone-pink-fg": "#F78BC4",
        "--im-tone-purple-bg": "rgba(167, 139, 250, 0.18)",
        "--im-tone-purple-fg": "#C4B5FD",
        "--im-tone-indigo-bg": "#5B53D6",
        "--im-tone-indigo-fg": "#FFFFFF",
        "--im-tone-grey-bg": "rgba(245, 240, 230, 0.08)",
        "--im-tone-grey-fg": "#B8B3A8",
    }),
    ("原生宽屏图解与 ECharts 暖石深色板（6 色高区分，供图表、流程图与排查对比表共用）", {
        "--cv-chart-1": "#68A2FF",
        "--cv-chart-2": "#3DD68C",
        "--cv-chart-3": "#F5A524",
        "--cv-chart-4": "#F47276",
        "--cv-chart-5": "#A78BFA",
        "--cv-chart-6": "#94A3B8",
        "--cv-chart-grid": "rgba(245, 240, 230, 0.10)",
        "--cv-chart-axis": "#A6A094",
        "--cv-chart-tip-bg": "#262420",
        "--cv-chart-tip-line": "rgba(245, 240, 230, 0.18)",
        "--cv-tone-blue-bg": "rgba(104, 162, 255, 0.15)",
        "--cv-tone-blue-fg": "#7EB3FF",
        "--cv-tone-blue-line": "rgba(104, 162, 255, 0.42)",
        "--cv-tone-ok-bg": "rgba(61, 214, 140, 0.14)",
        "--cv-tone-ok-fg": "#4DE09B",
        "--cv-tone-ok-line": "rgba(61, 214, 140, 0.40)",
        "--cv-tone-warn-bg": "rgba(245, 165, 36, 0.15)",
        "--cv-tone-warn-fg": "#F7B74F",
        "--cv-tone-warn-line": "rgba(245, 165, 36, 0.42)",
        "--cv-tone-red-bg": "rgba(244, 114, 118, 0.15)",
        "--cv-tone-red-fg": "#F78A8E",
        "--cv-tone-red-line": "rgba(244, 114, 118, 0.44)",
    }),
)

# Dark only (.cv:not(.light)): the --lk-* text greys that light leaves to its own block.
LEGACY_DARK_ONLY = (
    ("", {
        "--lk-ink": "#EFECE6",
        "--lk-read": "#DED9CF",
        "--lk-body": "#B8B3A8",
    }),
)

# The same on .cv.light.
LEGACY_LIGHT = (
    ("表面：暖象牙主底、暖石侧栏、纯白浮层", {
        "--bg": "#FAF9F6",
        "--bg-canvas": "#FAF9F6",
        "--surface": "#FFFFFF",
        "--side": "#F3F1EB",
        "--side-bg": "#F3F1EB",
        "--bg-rail": "#F3F1EB",
        "--bg-subtle": "#F0EDE6",
        "--bg-hover": "#E6E2D9",
        "--bg-tabbar": "#F3F1EB",
        "--code-bg": "#F2EFE8",
        "--s1": "#FAF9F6",
        "--s2": "#F3F1EB",
        "--s3": "#ECE8DF",
        "--s4": "#E6E2D9",
        "--hover": "#ECE8DF",
        "--sel": "#E6E2D9",
    }),
    ("线", {
        "--hairline": "rgba(28, 27, 24, 0.09)",
        "--hairline-strong": "rgba(28, 27, 24, 0.16)",
        "--line": "rgba(28, 27, 24, 0.10)",
        "--line2": "rgba(28, 27, 24, 0.22)",
    }),
    ("字", {
        "--ink": "#1C1B18",
        "--ink-2": "#4A4740",
        "--ink-3": "#5B574E",
        "--t1": "#1C1B18",
        "--t2": "#4A4740",
        "--t3": "#5B574E",
        "--t4": "#666158",
        "--input-placeholder": "#8A8478",
        "--read": "#22201C",
    }),
    ("品牌与主按钮（不覆写 shadcn 中性 --accent，避免骨架屏与排版代码块变蓝）", {
        "--accent-soft": "#EBF1FC",
        "--a1": "#1F54C7",
        "--a2": "#1F54C7",
        "--accent-t": "#1F54C7",
        "--accent-bg": "#EBF1FC",
        "--btn-bg": "#1F54C7",
        "--btn-bg-hover": "#1945A6",
        "--btn-fg": "#FFFFFF",
        "--btn-pri": "#1C1B18",
        "--btn-pri-hover": "#302E29",
        "--btn-pri-ink": "#FFFFFF",
    }),
    ("共用 look.py 四分状态色（浅色，均过 WCAG AA >= 4.5:1）", {
        "--wait": "#9A4600",
        "--wait-bg": "#FFF4E5",
        "--wait-tint": "#FFF8EE",
        "--warn-soft": "#FFF4E5",
        "--run": "#1E54CC",
        "--run-bg": "#EDF3FF",
        "--run-soft": "#EDF3FF",
        "--done": "#147548",
        "--ok-bg": "#EBF7F1",
        "--res-soft": "#EBF7F1",
        "--fail": "#B82626",
        "--fail-t": "#B82626",
        "--stop-bg": "#FDEEEE",
        "--stop-soft": "#FDEEEE",
        "--stop": "#5B574E",
        "--mute-bg": "#F0EDE6",
        "--step-done": "#6E6A60",
    }),
    ("浅色提醒角标", {
        "--badge-bg": "#A64B00",
        "--badge-ink": "#FFFFFF",
        "--badge-wait-bg": "#A64B00",
        "--badge-wait-fg": "#FFFFFF",
    }),
    ("9 态状态词表", {
        "--st-waiting": "#9A4600",
        "--st-stuck": "#9A4600",
        "--st-running": "#1E54CC",
        "--st-result": "#147548",
        "--st-stopped": "#B82626",
        "--st-queued": "#5B574E",
        "--st-done": "#5B574E",
        "--st-cancelled": "#5B574E",
        "--st-idle": "#5B574E",
    }),
    ("兼容旧组件的 --lk-* 语义映射", {
        "--lk-brand": "#1F54C7",
        "--lk-surface": "#FAF9F6",
        "--lk-panel": "#FFFFFF",
        "--lk-raised": "#F3F1EB",
        "--lk-line": "rgba(28, 27, 24, 0.10)",
        "--lk-line2": "rgba(28, 27, 24, 0.18)",
        "--lk-text": "#1C1B18",
        "--lk-sub": "#4A4740",
        "--lk-muted": "#5B574E",
        "--lk-faint": "#6E6A60",
    }),
    ("结论带与表面", {
        "--band-top": "#F3F1EB",
        "--band-bottom": "#F3F1EB",
        "--band-line": "rgba(28, 27, 24, 0.09)",
        "--band-bg": "#F3F1EB",
        "--band-edge": "inset 0 0 0 1px rgba(28, 27, 24, 0.09)",
        "--band-grid": "rgba(28, 27, 24, 0.03)",
        "--num-grad": "none",
        "--grid": "rgba(28, 27, 24, 0.03)",
        "--hi": "inset 0 1px 0 rgba(255, 255, 255, 0.85)",
    }),
    ("阴影", {
        "--shadow": "0 8px 28px rgba(28, 27, 24, 0.14)",
        "--shadow-sm": "0 1px 2px rgba(28, 27, 24, 0.06)",
        "--elev-shadow": "0 8px 28px rgba(28, 27, 24, 0.14)",
        "--dock-shadow": "0 -6px 18px rgba(28, 27, 24, 0.06)",
    }),
    ("用户气泡与对话场景（柔和品牌淡蓝，与暖象牙通纸及助手回复清晰分层）", {
        "--owner-bubble": "#E4EEFB",
        "--said-bg": "#E4EEFB",
        "--said-line": "rgba(31, 84, 199, 0.16)",
        "--room-feed": "#FAF9F6",
        "--room-um-bg": "#E4EEFB",
        "--room-um-line": "rgba(31, 84, 199, 0.16)",
        "--room-msg-bg": "#FFFFFF",
        "--room-msg-line": "rgba(28, 27, 24, 0.09)",
        "--topic-who-bg": "#F3F1EB",
        "--topic-who-top": "rgba(28, 27, 24, 0.09)",
        "--topic-who-bot": "rgba(28, 27, 24, 0.09)",
        "--mcomp-bg": "#FFFFFF",
        "--mcomp-btn-bg": "#F0EDE6",
    }),
    ("会话体检与图片标注", {
        "--sx-tools": "#1F54C7",
        "--sx-chat": "#0D9488",
        "--sx-sys": "#64748B",
        "--sx-rules": "#6366F1",
        "--sx-think": "#94A3B8",
        "--sx-track": "#E6E2D9",
        "--ia-scrim": "rgba(28, 27, 24, 0.62)",
        "--ia-stage-bg": "#F3F1EB",
        "--ia-canvas-bg": "#FFFFFF",
        "--ia-ink-on-accent": "#FFFFFF",
    }),
    ("桌面顶栏三档标签与分段标签语义色（方案 B · 极简通纸 · 浅色）", {
        "--wt-bar-bg": "#F4F2ED",
        "--wt-bar-line": "transparent",
        "--wt-tab-on-bg": "#FFFFFF",
        "--wt-tab-on-line": "rgba(28, 27, 24, 0.10)",
        "--wt-tab-on-shadow": "0 1px 2px rgba(28, 27, 24, 0.06)",
        "--wt-tab-pane-bg": "#FAF9F6",
        "--wt-tab-pane-line": "rgba(28, 27, 24, 0.08)",
        "--wt-tab-pane-ink": "#4A4740",
        "--wt-tab-idle-ink": "#645F56",
        "--wt-tab-hover-bg": "rgba(28, 27, 24, 0.055)",
        "--wt-sep": "rgba(28, 27, 24, 0.14)",
        "--wt-sw-bg": "#EAE7DF",
        "--seg-track-bg": "#F4F2ED",
        "--seg-on-line": "rgba(28, 27, 24, 0.10)",
    }),
    ("桌面多窗格分屏语义色（方案 B · 极简通纸 · 浅色：窗格头与大通纸同底，零灰白补丁）", {
        "--pane-head-focus": "#FFFFFF",
        "--pane-head-idle": "#FFFFFF",
        "--pane-head-idle-ink": "#645F56",
        "--pane-divider": "rgba(28, 27, 24, 0.09)",
        "--pane-grip": "rgba(28, 27, 24, 0.34)",
        "--pane-focus-bar": "#1F54C7",
        "--pane-idx-bg": "rgba(28, 27, 24, 0.10)",
        "--pane-idx-fg": "#4A4740",
        "--pane-idx-focus-bg": "#1F54C7",
        "--pane-idx-focus-fg": "#FFFFFF",
        "--drop-bg": "rgba(31, 84, 199, 0.10)",
        "--drop-line": "rgba(31, 84, 199, 0.54)",
        "--drop-pill-bg": "#1F54C7",
        "--drop-pill-fg": "#FFFFFF",
    }),
    ("桌面极简通纸两档表面与 20px 悬浮输入卡语义色（浅色）", {
        "--d-shell-bg": "#F4F2ED",
        "--d-paper-bg": "#FFFFFF",
        "--d-paper-line": "rgba(28, 27, 24, 0.08)",
        "--d-paper-shadow": "0 2px 10px -2px rgba(28, 27, 24, 0.05)",
        "--d-dock-bg": "#F4F2ED",
        "--d-comp-bg": "#FFFFFF",
        "--d-comp-line": "rgba(28, 27, 24, 0.20)",
        "--d-comp-focus-line": "rgba(31, 84, 199, 0.44)",
        "--d-comp-shadow": "0 10px 28px -6px rgba(28, 27, 24, 0.13), 0 2px 8px rgba(28, 27, 24, 0.07)",
        "--d-comp-focus-shadow": "0 12px 32px -6px rgba(28, 27, 24, 0.15), 0 2px 8px rgba(28, 27, 24, 0.07), 0 0 0 3px rgba(31, 84, 199, 0.10)",
        "--d-ask-bg": "#FCF8F1",
        "--d-ask-line": "rgba(154, 70, 0, 0.18)",
        "--d-chip-bg": "#F6F4EF",
        "--d-um-bg": "#E4EEFB",
        "--d-um-line": "rgba(31, 84, 199, 0.16)",
    }),
    ("通用聊天语义色（暖石浅色板）", {
        "--im-unread-red": "#D93025",
        "--im-unread-red-fg": "#FFFFFF",
        "--im-unread-muted": "#767B84",
        "--im-unread-muted-fg": "#FFFFFF",
        "--im-pin-toggle-bg": "#F0EDE6",
        "--im-card-bg": "#FFFFFF",
        "--im-card-line": "rgba(28, 27, 24, 0.12)",
        "--im-card-code-bg": "#F2EFE8",
        "--im-card-panel-bg": "#FAF9F6",
        "--im-bullet": "#1F54C7",
        "--im-hover-row": "rgba(28, 27, 24, 0.03)",
        "--im-highlight-flash": "rgba(31, 84, 199, 0.14)",
        "--im-tone-default-bg": "#F0EDE6",
        "--im-tone-default-fg": "#4A4740",
        "--im-tone-blue-bg": "#EBF1FC",
        "--im-tone-blue-fg": "#1F54C7",
        "--im-tone-cyan-bg": "#E6F6F4",
        "--im-tone-cyan-fg": "#0B6B62",
        "--im-tone-green-bg": "#E8F6EE",
        "--im-tone-green-fg": "#147548",
        "--im-tone-yellow-bg": "#FFF4E0",
        "--im-tone-yellow-fg": "#8C4A00",
        "--im-tone-orange-bg": "#FFF0E3",
        "--im-tone-orange-fg": "#9A4100",
        "--im-tone-red-bg": "#FDEEEE",
        "--im-tone-red-fg": "#B82626",
        "--im-tone-pink-bg": "#FCEBF3",
        "--im-tone-pink-fg": "#A31D5D",
        "--im-tone-purple-bg": "#F1EDFF",
        "--im-tone-purple-fg": "#5241B8",
        "--im-tone-indigo-bg": "#4F46C8",
        "--im-tone-indigo-fg": "#FFFFFF",
        "--im-tone-grey-bg": "#ECEAE3",
        "--im-tone-grey-fg": "#5B574E",
    }),
    ("原生宽屏图解与 ECharts 暖石浅色板（6 色高区分，深浅双色统一口径）", {
        "--cv-chart-1": "#1F54C7",
        "--cv-chart-2": "#147548",
        "--cv-chart-3": "#C25E00",
        "--cv-chart-4": "#B82626",
        "--cv-chart-5": "#5E47C2",
        "--cv-chart-6": "#64748B",
        "--cv-chart-grid": "rgba(28, 27, 24, 0.09)",
        "--cv-chart-axis": "#5B574E",
        "--cv-chart-tip-bg": "#FFFFFF",
        "--cv-chart-tip-line": "rgba(28, 27, 24, 0.16)",
        "--cv-tone-blue-bg": "#EBF1FC",
        "--cv-tone-blue-fg": "#1F54C7",
        "--cv-tone-blue-line": "rgba(31, 84, 199, 0.34)",
        "--cv-tone-ok-bg": "#E8F6EE",
        "--cv-tone-ok-fg": "#147548",
        "--cv-tone-ok-line": "rgba(20, 117, 72, 0.34)",
        "--cv-tone-warn-bg": "#FFF3E2",
        "--cv-tone-warn-fg": "#9A4600",
        "--cv-tone-warn-line": "rgba(154, 70, 0, 0.34)",
        "--cv-tone-red-bg": "#FDEEEE",
        "--cv-tone-red-fg": "#B82626",
        "--cv-tone-red-line": "rgba(184, 38, 38, 0.36)",
    }),
    ("浅色沿用的三个旧字色：以前浅色下没定义、从 :root 的夜航值继承来（--read 读 --lk-read），原样保留，页面换到组件以后一并退掉", {
        "--lk-ink": "#EDEEF1",
        "--lk-read": "#D0D3DA",
        "--lk-body": "#B3B7C1",
    }),
)

# 方案 A v2 (the spec's section 2), each token (light, dark). Words: ink for titles and body, ink-2 for what is secondary,
# ink-3 for meta (time, counts, the T number's grey); each at least 4.5:1 on page, canvas, surface and inset in both themes
# (tests/test_look.py TokensTest). brand-ink is the brand as words (links): the brand ground itself reads too dark as text on
# the dark surface. Colour means state and stays small: a 22px badge, a dot, a soft-ground pill; counts and summaries stay grey.
UI = (
    ("三层表面：侧栏与外衬底、工作区托盘、浮起的卡片；凹槽和输入框的底；悬停的两档底", {
        "--ui-page": ("#FAFAFB", "#17181A"),
        "--ui-canvas": ("#F3F4F6", "#1B1C1F"),
        "--ui-surface": ("#FFFFFF", "#232428"),
        "--ui-inset": ("#F7F8FA", "#1E1F23"),
        "--ui-field": ("#F1F2F5", "#2C2D32"),
        "--ui-hover": ("#F5F6F8", "#292B30"),
        "--ui-hover-2": ("#EAECEF", "#32343A"),
    }),
    ("实色发丝线两档", {
        "--ui-line": ("#ECEEEF", "#2E3035"),
        "--ui-line-strong": ("#DFE2E7", "#3C3F46"),
    }),
    ("字三档与占位字", {
        "--ui-ink": ("#1F2124", "#F3F4F6"),
        "--ui-ink-2": ("#52565F", "#A8ACB4"),
        "--ui-ink-3": ("#646973", "#8D929C"),
        "--ui-placeholder": ("#646973", "#9A9FA9"),
    }),
    ("电光蓝：主钮底、悬停、钮上的字、淡底、当字用的蓝（链接）、键盘焦点环", {
        "--ui-brand": ("#0C6EF2", "#146EE6"),
        "--ui-brand-hover": ("#0A5ED2", "#257CF0"),
        "--ui-brand-fg": ("#FFFFFF", "#FFFFFF"),
        "--ui-brand-tint": ("#EDF4FF", "rgba(20, 110, 230, 0.18)"),
        "--ui-brand-ink": ("#0A5ED2", "#5BA0FF"),
        "--ui-ring": ("#0C6EF2", "#5BA0FF"),
    }),
    ("实心主钮（墨色）与危险钮", {
        "--ui-pri-bg": ("#1F2124", "#F3F4F6"),
        "--ui-pri-fg": ("#FFFFFF", "#17181A"),
        "--ui-danger-bg": ("#C62828", "#CC292E"),
        "--ui-danger-fg": ("#FFFFFF", "#FFFFFF"),
    }),
    ("状态色：实色（圆徽标、圆点）、字色、淡底；绿是有结果和做完，橙是等你，红是停住了", {
        "--ui-ok": ("#17A35B", "#2EB86B"),
        "--ui-ok-ink": ("#117A42", "#58D68D"),
        "--ui-ok-tint": ("#EAF7F0", "rgba(46, 184, 107, 0.16)"),
        "--ui-warn": ("#E38612", "#F09C2E"),
        "--ui-warn-ink": ("#9A4D06", "#F8B84E"),
        "--ui-warn-tint": ("#FDF4E6", "rgba(240, 156, 46, 0.16)"),
        "--ui-err": ("#DF4247", "#EA595E"),
        "--ui-err-ink": ("#BD1E24", "#FB898E"),
        "--ui-err-tint": ("#FDEEEF", "rgba(234, 89, 94, 0.16)"),
    }),
    ("投影：卡片靠 1px 细环加几层极淡的云雾影，浮层才有明显的影；深色靠提亮分层，细环是柔白", {
        "--ui-shadow-hairline": ("0 0 0 1px var(--ui-line)", "0 0 0 1px rgba(255, 255, 255, 0.08)"),
        "--ui-shadow-btn": ("0 0 0 1px var(--ui-line-strong), 0 1px 2px rgba(0, 0, 0, 0.04)",
                            "0 0 0 1px rgba(255, 255, 255, 0.10), 0 1px 2px rgba(0, 0, 0, 0.28)"),
        "--ui-shadow-card": ("0 0 0 1px var(--ui-line), 0 1px 2px rgba(0, 0, 0, 0.03), 0 4px 12px rgba(0, 0, 0, 0.035), "
                             "0 12px 28px rgba(0, 0, 0, 0.025)",
                             "0 0 0 1px rgba(255, 255, 255, 0.10), 0 1px 2px rgba(0, 0, 0, 0.22), 0 4px 12px rgba(0, 0, 0, 0.20)"),
        "--ui-shadow-raised": ("0 0 0 1px var(--ui-line), 0 2px 6px rgba(0, 0, 0, 0.04), 0 10px 26px rgba(0, 0, 0, 0.06), "
                               "0 20px 44px rgba(0, 0, 0, 0.04)",
                               "0 0 0 1px rgba(255, 255, 255, 0.12), 0 4px 14px rgba(0, 0, 0, 0.30), 0 14px 36px rgba(0, 0, 0, 0.32)"),
        "--ui-shadow-overlay": ("0 0 0 1px var(--ui-line-strong), 0 12px 36px rgba(0, 0, 0, 0.12), 0 4px 12px rgba(0, 0, 0, 0.06)",
                                "0 0 0 1px rgba(255, 255, 255, 0.15), 0 14px 40px rgba(0, 0, 0, 0.48)"),
        "--ui-shadow-filled": ("inset 0 1px 0 rgba(255, 255, 255, 0.22)", "inset 0 1px 0 rgba(255, 255, 255, 0.20)"),
        "--ui-scrim": ("rgba(17, 19, 24, 0.32)", "rgba(0, 0, 0, 0.52)"),
    }),
)

# Where a topic's soft tint is worked out against: the light surface and the dark one of ``UI``. Light: an 11% wash of the
# topic's colour under the colour itself (darkened when it reads under AA on the wash); dark: a 16% wash, which the grey
# ground already takes most of the saturation out of, under the colour lifted towards white until it reads.
TINT_LIGHT = {"ground": "#FFFFFF", "wash": 0.11}
TINT_DARK = {"ground": "#232428", "wash": 0.16, "lift": 0.40}

# @layer state: the open soft keyboard already covers the home bar, so the bottom safe area goes to 0.
KEYBOARD = (
    ("", {
        "--sa-b": "0px",
    }),
)


def _rgb(color: str) -> tuple[float, float, float]:
    """A colour of ``UI`` as sRGB in 0..1: #RRGGBB, or rgba() laid over ``UI``'s dark surface (the only ground its
    translucent colours sit on)."""
    if color.startswith("#"):
        return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    r, g, b, a = (float(x) for x in color[color.index("(") + 1:-1].split(","))
    ground = _rgb(TINT_DARK["ground"])
    return tuple((c / 255) * a + ground[i] * (1 - a) for i, c in enumerate((r, g, b)))


def _mix(top: str, ground: str, share: float) -> str:
    """``share`` of ``top`` over ``ground``, as #RRGGBB."""
    a, b = _rgb(top), _rgb(ground)
    return "#" + "".join(f"{round(min(max(a[i] * share + b[i] * (1 - share), 0.0), 1.0) * 255):02X}" for i in range(3))


def contrast(fg: str, bg: str) -> float:
    """The WCAG contrast ratio of two colours of ``UI`` (1 to 21)."""
    def lum(rgb):
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(_rgb(fg)), lum(_rgb(bg))), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def topic_tints() -> dict[str, tuple[str, str]]:
    """The soft T number of each of ``TOPIC_COLORS`` (``--ui-tid-<i>-bg``, ``--ui-tid-<i>-fg``), each (light, dark): the
    same hue as the topic's card colour in Feishu, so a topic keeps its colour across the two, at a wash quiet enough
    beside the state colours. The words are moved off the hue only as far as they must to reach ``TINT_AIM``."""
    out: dict[str, tuple[str, str]] = {}
    for i, color in enumerate(TOPIC_COLORS):
        light_bg = _mix(color, TINT_LIGHT["ground"], TINT_LIGHT["wash"])
        light_fg, dark_ink = color, 0.0
        while contrast(light_fg, light_bg) < TINT_AIM:
            dark_ink += 0.04
            light_fg = _mix("#000000", color, dark_ink)
        dark_bg = _mix(color, TINT_DARK["ground"], TINT_DARK["wash"])
        lift = TINT_DARK["lift"]
        dark_fg = _mix("#FFFFFF", color, lift)
        while contrast(dark_fg, dark_bg) < TINT_AIM:
            lift += 0.04
            dark_fg = _mix("#FFFFFF", color, lift)
        out[f"--ui-tid-{i}-bg"] = (light_bg, dark_bg)
        out[f"--ui-tid-{i}-fg"] = (light_fg, dark_fg)
    return out


def ui_groups() -> tuple[tuple[str, dict[str, tuple[str, str]]], ...]:
    """``UI`` with the topics' tints as its last group."""
    return (*UI, ("轻彩 T 号：话题身份色的淡底和同色相的字（与飞书卡片一题一色），按 T 号 × TOPIC_STEP 模 12 取第几组", topic_tints()))


def _resolve(name: str, groups) -> str:
    """The value of ``name`` in ``groups``, a var() of another token of them followed."""
    values = {key: value for _, row in groups for key, value in row.items()}
    value = values[name]
    while value.startswith("var(--"):
        value = values[value[4:-1]]
    return value


def web_state(key: str) -> str:
    """A state's colour on the web page's dark ground (``--st-<key>``), what core/look.py's ``Look.web`` carries."""
    return _resolve(f"--st-{key}", LEGACY_DARK)


def web_brand() -> str:
    """The brand on the web page's dark ground (``--a1``)."""
    return _resolve("--a1", LEGACY_DARK)


def _block(layer: str, selector: str, note: str, groups) -> dict:
    return {"layer": layer, "selector": selector, "note": note,
            "groups": [{"note": group_note, "values": dict(row)} for group_note, row in groups]}


def sheet() -> list[dict]:
    """tokens.css as data, block by block in its order: each block its layer, selector, the line above it and its groups
    (the line above each, its tokens in order). web/scripts/gen-look.mjs prints it as it is."""
    ui = ui_groups()
    light = tuple((note, {name: pair[0] for name, pair in row.items()}) for note, row in ui)
    dark = tuple((note, {name: pair[1] for name, pair in row.items()}) for note, row in ui)
    return [
        _block("theme", ":root", "", SCALES + UI_SCALES),
        _block("theme", ":root", "html、body 和平台组件读的基础色（shadcn 的名字，tailwind-theme.css 把它们接给 bg-primary 这些类）· 深色",
               SHADCN_DARK),
        _block("theme", 'html[data-theme="light"], .cv.light', "同上 · 浅色：作用于 html 与 .cv.light，body、浮层和工作台同一套底色",
               SHADCN_LIGHT),
        _block("theme", ".cv", "暖石纸感 · 深色（默认）：现有页面读的颜色，页面换到 components/ui 以后按组退掉", LEGACY_DARK),
        _block("theme", ".cv:not(.light)", "", LEGACY_DARK_ONLY),
        _block("theme", ".cv.light", "暖石纸感 · 浅色", LEGACY_LIGHT),
        _block("theme", ".cv", "方案 A v2 · 深色（默认）：components/ui 的组件读它，现有页面不读", dark),
        _block("theme", ".cv.light", "方案 A v2 · 浅色", light),
        _block("state", 'html[data-kb="1"], .cv.kb-open', "软键盘弹起时归零底部安全区：系统键盘已盖住 Home 条，避免输入栏上方多出空带",
               KEYBOARD),
    ]
