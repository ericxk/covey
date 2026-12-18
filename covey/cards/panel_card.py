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
TITLE_MAX_CHARS = 64
TOPIC_MAX_CHARS = 120
TEXT_MAX_CHARS = 200
KPI_KEY_MAX_CHARS = 24
KPI_VALUE_MAX_CHARS = 40
CARD_SUMMARY_MAX_CHARS = 120
OPEN = "在网页里打开"
ON_PAGE = "这里只有摘要，细看和确认要发的内容请到网页"
NO_PAGE = "还没配置网页工作台，这里只有摘要；配好网页后可以打开面板"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def panel_link_card(panel_title, topic_label, summary, url) -> dict:
    """The card of a panel titled ``panel_title`` beside the topic ``topic_label`` (its T number and title) with its latest
    ``summary`` ({text, kpis, attention}, a panel event's); ``url`` the panel on the page, '' without the page (no button then).
    The title bar says whether it needs the owner (注意: orange), as all an old client shows of a 2.0 card."""
    data = summary if isinstance(summary, dict) else {}
    safe_title = _clip(" ".join(str(panel_title or "").split()) or "插件面板", TITLE_MAX_CHARS)
    safe_topic = _clip(" ".join(str(topic_label or "").split()), TOPIC_MAX_CHARS)
    attention = data.get("attention") is True
    raw_text = str(data.get("text") or "").strip()
    text = _clip(raw_text, TEXT_MAX_CHARS) if raw_text else ""
    kpis: list[tuple[str, str]] = []
    raw_kpis = data.get("kpis")
    for each in raw_kpis if isinstance(raw_kpis, (list, tuple)) else ():
        if not isinstance(each, dict) or each.get("k") is None or each.get("v") is None:
            continue
        k = " ".join(str(each["k"]).split())
        v = " ".join(str(each["v"]).split())
        if k and v:
            kpis.append((_clip(k, KPI_KEY_MAX_CHARS), _clip(v, KPI_VALUE_MAX_CHARS)))
    title = f"{safe_title} · {'需要你看' if attention else '有新进展'}"
    elements = []
    if text:
        elements.append(md("\n".join(literal(line) for line in text.splitlines())))
    if kpis:
        # One KPI a line, not columns: a value may be 40 characters, and a 302 px phone keeps a column to about 8.
        elements.append(md("\n".join(f"{grey(literal(k))}　**{literal(v)}**" for k, v in kpis[:KPIS_MOST])))
    if not text and not kpis:
        elements.append(md(grey("面板还没有摘要")))
    if url:
        elements.append(topic_button(OPEN, element_id="panel_open", tone="primary",
                                     behaviors=[{"type": "open_url", "default_url": url}]))
    elements.append(note(ON_PAGE if url else NO_PAGE))
    head = panel_header(ICON, title, safe_topic, color="orange" if attention else "blue")
    one_line = _clip(" ".join(f"{safe_title} · {text or ('需要你看' if attention else '有新进展')}".split()), CARD_SUMMARY_MAX_CHARS)
    return styled_panel(head, elements, one_line)
