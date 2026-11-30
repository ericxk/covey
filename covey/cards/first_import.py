"""The 导入总览卡 (首次导入, core/first_import.py): what the first part took on its own (本机历史检索、常用路径) and what one
click takes on (没做完的事, 专项, 规矩和知识条目, which call a model and send messages), in the owner's private chat, with
「全部导入」 and 「先不用」. Nothing of the second part runs before the owner's click.

``card(view, look=...)``: three looks while the owner picks one (docs/ui.md 12 改外观先选样张): ``full`` (everything listed),
``tiles`` (the figures in tiles, the lists folded), ``rows`` (each part with its own 导入 besides 全部导入). ``view``:

- ``days``, ``kept_days`` (Claude Code's own keeping, core/claude_retention.py), ``sessions`` {claude, codex}, ``turns``;
- ``repos``: the names noted; ``unfinished``: [{repo, branch, when, last, why}] the rules found (core/first_import.py), at most
  three shown; ``projects``: [{repo, branch, days, turns, first}]; ``repos_known``: how many repositories get 知识条目;
- ``model``: what the click will call (辅助模型's words), ``calls``: about how many calls; ``batch``: the batch the buttons carry.
"""
from __future__ import annotations

from covey.cards import ui
from covey.cards.elements import collapsible, item, md, note, panel_header, section, styled_panel, text_button, tiles
from covey.core.text import literal

ICON = "download_outlined"
TITLE = "首次导入"
ALL = "bridge_first_import_all"  # 全部导入
SKIP = "bridge_first_import_skip"  # 先不用
PART = "bridge_first_import_part"  # one part's 导入 (look ``rows``)
UNDO = "bridge_first_import_undo"  # 撤销这次导入
SHOWN = 3


def _clean(text, limit) -> str:
    text = " ".join(str(text or "").split())
    text = text if len(text) <= limit else text[:limit] + "…"
    return literal(text)


def taken_line(view) -> str:
    sessions = view.get("sessions") or {}
    count = sum(sessions.values())
    words = f"读了最近 {view.get('days', 90)} 天本机的 {count} 个会话（Claude Code {sessions.get('claude', 0)}、" \
            f"Codex {sessions.get('codex', 0)}）"
    kept = view.get("kept_days")
    if kept and kept < view.get("days", 90):
        words += f"；Claude Code 只留了最近 {kept} 天"
    return words


def repos_words(view) -> str:
    repos = view.get("repos") or []
    shown = "、".join(_clean(name, 24) for name in repos[:5]) + ("…" if len(repos) > 5 else "")
    return f"常用路径记下 {len(repos)} 个" + (f"：{shown}" if repos else "")


def unfinished_lines(view) -> list[str]:
    return [f"**{_clean(row['repo'], 20)}**" + (f" · {_clean(row['branch'], 20)}" if row.get("branch") else "")
            + f" · {_clean(row.get('when'), 8)}：{_clean(row.get('last'), 30)}" + ui.font(f"（{_clean(row.get('why'), 16)}）", "grey")
            for row in (view.get("unfinished") or [])[:SHOWN]]


def project_lines(view) -> list[str]:
    return [f"**{_clean(row['repo'], 20)}**" + (f" · {_clean(row['branch'], 20)}" if row.get("branch") else "")
            + f"：{_clean(row.get('first'), 30)}" + ui.font(f"（{row.get('days')} 天、{row.get('turns')} 轮）", "grey")
            for row in (view.get("projects") or [])[:SHOWN]]


def cost_line(view) -> str:
    return f"点「全部导入」会用{_clean(view.get('model'), 30)}跑约 {view.get('calls', 0)} 次小模型调用，" \
           f"建 {len(view.get('projects') or [])} 个专项、负责人各发一条现状；只在本机，不发给别人。"


def buttons(view, *, part=False):
    value = {"batch": view.get("batch", "")}
    return [text_button("全部导入", {"kind": ALL, **value}, tone="primary"), text_button("先不用", {"kind": SKIP, **value})]


def card(view, look="full") -> dict:
    """The card of ``view`` in ``look`` (the module's docstring)."""
    unfinished, projects = unfinished_lines(view), project_lines(view)
    knowledge = f"给 {view.get('repos_known', 0)} 个常用仓库整理测试、部署的做法和踩过的坑；从你反复说的话里提规矩（进待审核，你点了才生效）"
    band = ui.conclusion_band("已经导入", "**历史检索和常用路径好了**", taken_line(view))
    elements = [band, md(f"历史检索：{view.get('turns', 0)} 轮，管家现在就能查以前做过的事\n{repos_words(view)}")]
    if look == "tiles":
        elements.append(section("点一下还能接手", "add-bold_outlined"))
        elements.append(tiles(("没做完的事", str(len(view.get("unfinished") or [])), "件"),
                              ("专项", str(len(view.get("projects") or [])), "个"),
                              ("知识条目", str(view.get("repos_known", 0)), "个仓库")))
        details = []
        if unfinished:
            details += [md("**没做完的事**"), md("\n".join(unfinished))]
        if projects:
            details += [md("**专项**"), md("\n".join(projects))]
        details.append(md(f"**规矩和知识条目**\n{knowledge}"))
        elements.append(collapsible("first_import_details", "看明细", details, quiet=True))
        elements.append(note(cost_line(view)))
        elements.append(item(md(" "), *buttons(view)))
    elif look == "rows":
        elements.append(section("点一下还能接手", "add-bold_outlined"))
        value = {"batch": view.get("batch", "")}
        for name, label, lines in (("unfinished", f"没做完的事 {len(view.get('unfinished') or [])} 件", unfinished),
                                   ("projects", f"专项 {len(view.get('projects') or [])} 个", projects),
                                   ("knowledge", "规矩和知识条目", [knowledge])):
            elements.append(item(md(f"**{label}**"), text_button("导入", {"kind": PART, "part": name, **value})))
            if lines:
                elements.append(md("\n".join(lines)))
        elements.append(note(cost_line(view)))
        elements.append(item(md(" "), *buttons(view)))
    else:
        elements.append(section("点一下还能接手", "add-bold_outlined"))
        if unfinished:
            elements += [md(f"**没做完的事 {len(view.get('unfinished') or [])} 件**"), md("\n".join(unfinished))]
        if projects:
            elements += [md(f"**专项 {len(view.get('projects') or [])} 个**"), md("\n".join(projects))]
        elements.append(md(f"**规矩和知识条目**\n{knowledge}"))
        elements.append(note(cost_line(view)))
        elements.append(item(md(" "), *buttons(view)))
    elements.append(note("不想要已经导入的：「撤销这次导入」去掉记下的常用路径、删掉历史索引。"))
    head = panel_header(ICON, TITLE, f"最近 {view.get('days', 90)} 天", [("等你点", "blue")])
    return ui.styled(styled_panel(head, elements, f"{TITLE} · 等你点", spacing="8px"))
