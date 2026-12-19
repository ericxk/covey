"""托管小结's card (app/panels/autonomy_recap.py, docs/usage.md 托管小结): what went on by itself while the owner was away, in
one compact card once the stretch of 托管 is over or a topic was stopped in it.

The view: ``since`` and ``until`` (the span, epoch seconds), ``rows`` (the 早晚汇总's 自动推进 rows, app/panels/digest.py
``auto_rows``, each with the ``url`` of its topic's page; those the 早晚汇总 listed already left out, ``said`` of them),
``waiting`` (how many cards asked in the span did not go on and wait for the owner), ``fuses`` ([{label, title, why, url}]:
the topics whose cap or 信任's hours stopped them) and ``web`` (the web page's 托管 settings, '' without the page). Its title bar says the span and the counts (none that is 0); the topics
stopped come first, as 等你 rows (orange), then the rows that went on, SHOWN of each and the rest counted (a card holds 200
nodes at most: cards/elements.py), and its last line what an answer the Bridge gave is not, with 看托管记录 to the page's list
where 停下来 and 改选 are."""
from __future__ import annotations

from covey.cards import digest, ui
from covey.cards.elements import item, md, note, panel_header, styled_panel
from covey.core.quiet_hours import clock_words
from covey.core.text import literal, safe_text

TITLE = "托管小结"
ICON = "robot_outlined"
SHOWN = 5  # Topics stopped, and rows that went on, listed each; the rest counted.
LEDGER = "看托管记录"  # Its button: the page's 设置 → 托管, the cards that went on lately with 停下来 and 改选.
NOT_YOURS = "自动推进的不算你同意，也不写进长期决定；要停下来或改选，在托管记录或原卡上点"


def span_words(view) -> str:
    """"昨天 22:00 到 09:00": the span the recap covers, each end as the 看板 says a time (core/quiet_hours.py ``clock_words``)."""
    return f"{clock_words(view['since'], view['until'])} 到 {clock_words(view['until'], view['until'])}"


def summary(view) -> str:
    """The card's first line: how many went on (and how many more the 早晚汇总 listed already), and how many cards of the
    span still wait for the owner."""
    went, said = len(view["rows"]), int(view.get("said") or 0)
    head = f"这段托管里自动推进 {went} 笔" if went else "这段托管里没有新的自动推进"
    head += f"（另有 {said} 笔已在早晚汇总里列出）" if said else ""
    waiting = int(view["waiting"])
    return head + (f"；另有 {waiting} 张问题卡没自动推进，在等你处理。" if waiting else "；没有拦下要你处理的问题卡。")


def fuse_line(fuse) -> str:
    """"T12「改登录页」已连续自动推进 4 小时，停下来等你把关"."""
    title = safe_text(fuse.get("title") or "", digest.TITLE_CHARS)
    named = f"{fuse.get('label') or ''}「{title}」" if title else str(fuse.get("label") or "一个话题")
    return named + str(fuse.get("why") or "")


def more_stopped(stopped) -> str:
    """What is said of the topics stopped past SHOWN."""
    return f"另有 {len(stopped) - SHOWN} 个话题停下"


def recap_card(view):
    """The card for ``view`` (this module's docstring)."""
    rows, waiting, stopped = view["rows"], int(view["waiting"]), view["fuses"]
    # Counted as the 看板 counts (cards/board.py counts), none that is 0: "2 等你" in orange, as 等你 is everywhere (docs/ui.md 2.2).
    tags = [*([(f"{len(rows)} 自动推进", "green")] if rows else []), *([(f"{waiting} 等你", "orange")] if waiting else [])]
    head = panel_header(ICON, TITLE, span_words(view), tags)
    elements = [md(literal(summary(view)))]
    for fuse in stopped[:SHOWN]:  # A topic stopped waits for the owner: a 等你 row (orange, docs/ui.md 2.2), why on its line.
        title = safe_text(fuse.get("title") or "未命名话题", digest.TITLE_CHARS)
        named = f"{str(fuse.get('label') or '').strip()} {title}".strip()
        elements.append(ui.topic_row("waiting", named, safe_text(fuse.get("why") or "", 40), url=fuse.get("url") or ""))
    if len(stopped) > SHOWN:
        elements.append(note(more_stopped(stopped)))
    for row in rows[:SHOWN]:
        label = str(row.get("label") or "").strip()
        title = safe_text(row.get("title") or "未命名话题", digest.TITLE_CHARS)
        detail = " · ".join(part for part in (digest.auto_pick(row), safe_text(row.get("state") or "", 24)) if part)
        elements.append(ui.topic_row(row.get("tone") or "result", f"{label} {title}".strip(), detail, url=row.get("url") or ""))
    if len(rows) > SHOWN:
        elements.append(note(f"另有 {len(rows) - SHOWN} 笔"))
    last = note(NOT_YOURS)
    elements.append(item(last, ui.link_button(LEDGER, view["web"])) if view.get("web") else last)
    preview = f"自动推进 {len(rows)} 笔" if rows else f"{len(stopped)} 个话题停下等你"  # The chat list's line.
    return ui.styled(styled_panel(head, elements, f"{TITLE} · {preview}", spacing="8px"))


def recap_text(view) -> str:
    """The card in Markdown: for a channel without cards, and when Feishu refuses the card."""
    lines = [f"**{TITLE}**（{span_words(view)}）", summary(view)]
    lines += [fuse_line(fuse) for fuse in view["fuses"][:SHOWN]]
    if len(view["fuses"]) > SHOWN:
        lines.append(more_stopped(view["fuses"]))
    for row in view["rows"][:SHOWN]:
        title = safe_text(row.get("title") or "", digest.TITLE_CHARS)
        lines.append(" · ".join(part for part in (str(row.get("label") or ""), title, digest.auto_pick(row),
                                                   safe_text(row.get("state") or "", 24)) if part))
    if len(view["rows"]) > SHOWN:
        lines.append(f"另有 {len(view['rows']) - SHOWN} 笔")
    lines.append(NOT_YOURS + (f"。托管记录：{view['web']}" if view.get("web") else "。"))
    return "\n".join(lines)
