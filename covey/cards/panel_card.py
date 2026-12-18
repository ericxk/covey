"""The light card a plugin's panel is seen by in Feishu (data contract v110, docs/web.md 「数据约定 v110：插件面板槽」): the
panel's summary as its events carry it (core/mcp_tap.py bounds it: words of at most 200 characters, at most 3 KPIs, 注意) and
one button that opens the panel beside its topic on the web page (cards/web_links.py panel_url). The panel itself is the
page's alone: no diff, chart or write action is drawn here. Without the web page the card is the summary and a grey line
that says where the rest would be. Every word of it is the plugin's, shown as written (core/text.py literal): no Markdown,
link or tag of it takes effect.
"""
from __future__ import annotations

from covey.cards.elements import grey, md, note, panel_header, styled_panel, topic_button
from covey.core.text import literal

ICON = "bitablekanban_outlined"
KPIS_MOST = 3  # core/mcp_tap.py SUMMARY_KPIS_MAX: a summary with more was cut before it was kept.
OPEN = "在网页里打开"
ON_PAGE = "这里只有摘要，细看和确认要发的内容请到网页"
NO_PAGE = "还没配置网页工作台，这里只有摘要；配好网页后可以打开面板"


def panel_link_card(panel_title, topic_label, summary, url) -> dict:
    """The card of a panel titled ``panel_title`` beside the topic ``topic_label`` (its T number and title) with its latest
    ``summary`` ({text, kpis, attention}, a panel event's); ``url`` the panel on the page, '' without the page (no button then).
    The title bar says whether it needs the owner (注意: orange), as all an old client shows of a 2.0 card."""
    attention = summary.get("attention") is True
    text = str(summary.get("text") or "").strip()
    kpis = [each for each in summary.get("kpis") or () if isinstance(each, dict) and each.get("k") and each.get("v")]
    title = f"{panel_title} · {'需要你看' if attention else '有新进展'}"
    elements = []
    if text:
        elements.append(md("\n".join(literal(line) for line in text.splitlines())))
    if kpis:
        # One KPI a line, not columns: a value may be 40 characters, and a 302 px phone keeps a column to about 8.
        elements.append(md("\n".join(f"{grey(literal(each['k']))}　**{literal(each['v'])}**" for each in kpis[:KPIS_MOST])))
    if not text and not kpis:
        elements.append(md(grey("面板还没有摘要")))
    if url:
        elements.append(topic_button(OPEN, element_id="panel_open", tone="primary",
                                     behaviors=[{"type": "open_url", "default_url": url}]))
    elements.append(note(ON_PAGE if url else NO_PAGE))
    head = panel_header(ICON, title, topic_label, color="orange" if attention else "blue")
    return styled_panel(head, elements, f"{panel_title} · {text or ('需要你看' if attention else '有新进展')}")
