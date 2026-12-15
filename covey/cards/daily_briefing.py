"""The 群日报 card (app/panels/daily_briefing.py, docs/usage.md 群日报): a blue title bar over three parts, what went live
yesterday, the hard bugs being fixed today and today's feature candidates. While it waits for the owner the candidates are a
form of check boxes and one 确认开工选中项 button (KIND); once he confirmed, or nobody did by its deadline, the whole card is
drawn again (rule 9) with each candidate picked or skipped, who did it and when, and what came of handing the picks to the
project's lead. Drawn from a ``View``, which the card's record keeps."""
from __future__ import annotations

import datetime
from dataclasses import dataclass

from covey.cards.elements import card, grey, md, note, plain, section, tag
from covey.core import daily_briefing as briefings
from covey.core.quiet_hours import ZONE
from covey.core.text import literal

KIND = "bridge_briefing_confirm"
LABEL = "确认开工选中项"
FORM = "briefing_form"
SUBMIT = "briefing_submit"
WEEKDAYS = "一二三四五六日"
SHIPPED_TAGS = {"bug": ("修复", "green"), "feature": ("新功能", "blue")}
# What handing the picks to the lead came to (app/project/project_talk.py ``hand_to_lead``'s ``how``; NO_PROJECT when the
# config's project is not there), said after who confirmed: ``{name}`` the project's, ``{why}`` the refusal's.
NO_PROJECT, HANDING = "no_project", ""
WAKE_WORDS = {
    HANDING: "正在交给专项负责人。",
    "steered": "已补充进专项「{name}」负责人正在做的一轮。",
    "queued": "已交给专项「{name}」的负责人，它新开了一轮。",
    "closed": "专项「{name}」已经结束，没有交给负责人。",
    "uncertain": "可能已补充给专项「{name}」的负责人，送达没确认，不会重发。",
    NO_PROJECT: "日报配置里的专项找不到，没有交给负责人。",
    "missing": "专项「{name}」的负责人话题读不到，没有交出去；选中的已记下，到专项里说一声。",
    "paused": "专项「{name}」的负责人在等你回答问题卡，没有交出去；答完后到专项里说一声。",
    "refused": "没有交出去：{why}。选中的已记下，到专项里说一声。",
    "precheck": "没有交出去：{why}。选中的已记下，到专项里说一声。",
    "no_config": "没有交出去：负责人的模型配置确认不了。选中的已记下，到专项里说一声。",
}


@dataclass(frozen=True)
class View:
    """What the card shows. ``offer``: the candidates it lists and those it left out; ``owner``: the owner's open_id, @ on
    the card ('' leaves the @ out); ``picked``: the slugs he picked; ``decided_at``: when (the deadline for EXPIRED);
    ``wake``/``why``/``project``: what came of handing the picks to the lead (WAKE_WORDS), the project's name."""
    briefing: briefings.Briefing
    offer: briefings.Offer
    status: str
    owner: str = ""
    max_bugs: int = 5
    cooldown_days: int = 14
    deadline: float = 0.0
    picked: tuple[str, ...] = ()
    decided_at: float = 0.0
    wake: str = HANDING
    why: str = ""
    project: str = ""


def day_words(date) -> str:
    day = datetime.date.fromisoformat(date)
    return f"{day.month} 月 {day.day} 日 周{WEEKDAYS[day.weekday()]}"


def clock(at) -> str:
    return datetime.datetime.fromtimestamp(at, ZONE).strftime("%m-%d %H:%M")


def at_owner(owner) -> str:
    return f"<at id={owner}></at> " if owner else ""


def header(view) -> dict:
    offered, picked = len(view.offer.features), len(view.picked)
    subtitle, state = {
        briefings.OPEN: (f"待你勾选 · {clock(view.deadline)} 前没确认按全部跳过", ("等你勾选", "orange")),
        briefings.NOTHING: ("今天没有待选的 feature", None),
        briefings.CONFIRMED: (f"已确认 · 开工 {picked} 项 · 跳过 {offered - picked} 项", ("已确认", "green")),
        briefings.EXPIRED: ("没人确认 · 已按全部跳过", ("已过期", "neutral")),
    }[view.status]
    tags = ([("自动修已暂停", "red")] if view.briefing.tripped else []) + ([state] if state else [])
    head = {"title": plain(f"Covey 日报 · {day_words(view.briefing.date)}"), "subtitle": plain(subtitle)}
    if tags:
        head["text_tag_list"] = [{"tag": "text_tag", "text": plain(text), "color": color} for text, color in tags]
    head["template"] = "blue"
    return head


def shipped_part(view) -> list:
    rows = [f"{tag(*SHIPPED_TAGS[item.kind])} {literal(item.title)}" + (f" {grey(literal(item.ref))}" if item.ref else "")
            for item in view.briefing.yesterday]
    return [section("昨天上线了什么"), md("\n".join(rows)) if rows else note("昨天没有上线新东西。")]


def bugs_part(view) -> list:
    bugs = view.briefing.bugs
    shown = bugs[:view.max_bugs]
    rows = [f"· {literal(bug.title)}" + (f" {grey(literal(bug.status))}" if bug.status else "") for bug in shown]
    part = [section("今天在修的硬 bug"), md("\n".join(rows)) if rows else note("今天没有在修的硬 bug。")]
    if len(bugs) > len(shown):
        part.append(note(f"另有 {len(bugs) - len(shown)} 个没列出（每天最多列 {view.max_bugs} 个）。"))
    return part


def left_out(view) -> list:
    """The grey lines on what the card did not list of the 日报's candidates."""
    lines = []
    if view.offer.cooling:
        lines.append(note(f"另有 {view.offer.cooling} 个候选 {view.cooldown_days} 天内跳过或开工过，这次不再推荐。"))
    if view.offer.beyond:
        lines.append(note(f"另有 {view.offer.beyond} 个候选超过每天的上限，没列出。"))
    return lines


def form(view, briefing_id) -> dict:
    fields = []
    for i, feature in enumerate(view.offer.features):
        fields.append({"tag": "checker", "name": f"pick_{i}", "checked": False, "text": plain(feature.title)})
        if feature.why:
            fields.append(note(literal(feature.why)))
    fields.append({"tag": "button", "name": SUBMIT, "form_action_type": "submit", "type": "primary_filled",
                   "text": plain(LABEL), "behaviors": [{"type": "callback", "value": {"kind": KIND, "briefing": briefing_id}}]})
    return {"tag": "form", "name": FORM, "vertical_spacing": "6px", "elements": fields}


def outcome_rows(view) -> list:
    rows = []
    for feature in view.offer.features:
        if feature.slug in view.picked:
            rows.append(f"{tag('开工', 'green')} {literal(feature.title)}")
        else:
            rows.append(f"{tag('跳过', 'neutral')} {grey(literal(feature.title))}")
    return [md("\n".join(rows))] if rows else []


def decided_line(view) -> dict:
    if view.status == briefings.EXPIRED:
        return note(f"到 {clock(view.decided_at)} 没人确认，按全部跳过处理，{view.cooldown_days} 天内不再推荐这些。")
    skipped = len(view.offer.features) - len(view.picked)
    after = (f"跳过的 {view.cooldown_days} 天内不再推荐。" if skipped else "")
    if view.picked:
        said = WAKE_WORDS[view.wake].format(name=literal(view.project or "专项"), why=literal(view.why))
    else:
        said = "全部跳过，没有唤醒负责人。"
    return md(f"{at_owner(view.owner)}{grey(clock(view.decided_at) + ' 确认')}：{said}{after}", size="notation")


def features_part(view, briefing_id) -> list:
    part = [section("今天待选的 feature")]
    if view.status == briefings.NOTHING or not view.offer.features:
        return [*part, note("今天没有待选的 feature。"), *left_out(view)]
    if view.status == briefings.OPEN:
        days = view.cooldown_days
        hint = (f"勾上要开工的再点确认，选中的交给专项负责人开工；不勾直接确认就是全部跳过，跳过的 {days} 天内不再推荐。"
                f"{clock(view.deadline)} 前没确认也按全部跳过。只有机器人的使用者本人能确认。")
        return [*part, form(view, briefing_id), md(at_owner(view.owner) + grey(hint), size="notation"), *left_out(view)]
    return [*part, *outcome_rows(view), decided_line(view), *left_out(view)]


def summary(view) -> str:
    return {briefings.OPEN: f"Covey 日报 · 待你勾选 {len(view.offer.features)} 个 feature",
            briefings.NOTHING: "Covey 日报 · 今天没有待选的 feature",
            briefings.CONFIRMED: f"Covey 日报 · 已确认开工 {len(view.picked)} 项",
            briefings.EXPIRED: "Covey 日报 · 没人确认，已按全部跳过"}[view.status]


def briefing_card(view, briefing_id) -> dict:
    """The whole card of ``view`` (the 日报 of ``briefing_id``): sent once, then drawn again whole at each change."""
    elements = []
    if view.briefing.tripped:
        reason = literal(view.briefing.reason) if view.briefing.reason else "巡检熔断了，今天不自动修 bug，等人来看。"
        elements.append({"tag": "markdown", "content": f"<font color='red'>**自动修已暂停**</font>：{reason}",
                         "icon": {"tag": "standard_icon", "token": "warning_outlined", "color": "red"}})
    elements += [*shipped_part(view), *bugs_part(view), *features_part(view, briefing_id)]
    if view.briefing.fleet_note:
        elements.append(note(literal(view.briefing.fleet_note)))
    return card(elements, summary(view), update_multi=True, padding="12px", spacing="8px", header=header(view),
                forward=False)
