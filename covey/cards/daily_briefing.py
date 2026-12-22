"""The 群日报 card (app/panels/daily_briefing.py, docs/usage.md 群日报): a panel's white title bar over optional 人参与率,
Covey 自驱账 and 返工与重跑 and three parts — what went live yesterday, the hard bugs being fixed today (with the night's UI 巡检
when there was one) and today's feature candidates. While it
waits for the owner the candidates are a form of check boxes and one 确认开工选中项 button (KIND); once he confirmed, or
nobody did by its deadline, the whole card is drawn again (rule 9) with each candidate picked or skipped, who did it and
when, and what came of handing the picks to the project's lead. A candidate the 日报 gives a plan (``plan_url``) has a
link to it under it in either. Drawn from a ``View``, which the card's record keeps."""
from __future__ import annotations

import datetime
from dataclasses import dataclass

from covey.cards.answer_card import NBSP, glued
from covey.cards.elements import grey, md, note, panel_header, plain, section, styled_panel, tag
from covey.core import daily_briefing as briefings
from covey.core.channel_ids import is_feishu_open_id
from covey.core.quiet_hours import ZONE
from covey.core.repeat_scan import OFTEN
from covey.core.text import literal

KIND = "bridge_briefing_confirm"
LABEL = "确认开工选中项"
FORM = "briefing_form"
SUBMIT = "briefing_submit"
ICON = "insert-chart_outlined"
WEEKDAYS = "一二三四五六日"
SHIPPED_SHOWN = 10  # What went live yesterday, listed at most: a busy day ships dozens of commits.
MEMBERS_SHOWN, IDLE_SHOWN, MISSING_SHOWN, NOTES_SHOWN = 5, 5, 5, 2
FLAKY_SHOWN, FLAKY_TOPICS = 5, 3  # 返工与重跑: the test modules listed, and the topics named of each.
UI_SHOWN = 3  # The UI 巡检's hard defects listed; the rest are counted.
ATTENTION_SCOPES = {briefings.SCOPE_ALL: "全员私聊", briefings.SCOPE_LOCAL: "本机私聊"}
SHIPPED_TAGS = {"bug": ("修复", "green"), "feature": ("新功能", "blue")}
PLAN_LABEL = "查看详细方案 ↗"  # Under a candidate with a plan: read before picking it.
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
    the card (anything but a Feishu open_id leaves the @ out); ``picked``: the keys he picked; ``decided_at``: when (the
    deadline for EXPIRED); ``wake``/``why``/``project``: what came of handing the picks to the lead (WAKE_WORDS), the
    project's name."""
    briefing: briefings.Briefing
    offer: briefings.Offer
    status: str
    owner: str = ""
    max_bugs: int = 2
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
    return f"<at id={owner}></at> " if is_feishu_open_id(owner) else ""


def header(view) -> dict:
    """The title bar: white with the panel's blue icon (docs/ui.md U2), the day, and a short state on a phone's 302 px."""
    offered, picked = len(view.offer.features), len(view.picked)
    subtitle, state = {
        briefings.OPEN: (f"{clock(view.deadline)} 截止", ("等你确认", "orange")),
        briefings.NOTHING: ("今天没有待选的 feature", None),
        briefings.CONFIRMED: (f"开工 {picked} 项 · 跳过 {offered - picked} 项", ("已确认", "green")),
        briefings.EXPIRED: ("没人确认 · 已按全部跳过", ("已过期", "neutral")),
    }[view.status]
    tags = ([("自动修已暂停", "red")] if view.briefing.paused else []) + ([state] if state else [])
    day = datetime.date.fromisoformat(view.briefing.date)
    return panel_header(ICON, f"Covey 日报 · {day:%m-%d} 周{WEEKDAYS[day.weekday()]}", subtitle, tags)


def pct(share: float | None) -> str:
    """A 0..1 share as one-decimal percent, or ``—`` when None."""
    return f"{share * 100:.1f}%" if share is not None else "—"


def _attention_headline(attention: briefings.Attention) -> list:
    """Scope + yesterday + last7 vs prev7, followed by the grey mid-execution interruption line when any task ran."""
    scope = ATTENTION_SCOPES[attention.scope]
    y, last7, prev7 = attention.yesterday, attention.last7, attention.prev7
    if y.active == 0 and last7.active == 0:
        prev = grey(f"（前 7 天 {pct(prev7.share)}）") if prev7.active else ""
        return [md(f"{scope} · 昨日、近 7 天无任务{prev}")]
    y_text = f"昨日 **{pct(y.share)}**" if y.active else "昨日无任务"
    prev_text = f"（前 7 天 {pct(prev7.share)}）" if prev7.active else "（前 7 天无任务）"
    last7_text = (f"近 7 天 **{pct(last7.share)}**{grey(prev_text)}" if last7.active
                  else f"近 7 天无任务{grey(prev_text) if prev7.active else ''}")
    lines = [md(f"{scope} · {y_text} · {last7_text}")]
    strict_parts = []
    if y.active and y.strict_share is not None:
        strict_parts.append(f"昨日 {pct(y.strict_share)}")
    if last7.active and last7.strict_share is not None:
        strict_parts.append(f"近 7 天 {pct(last7.strict_share)}")
    if strict_parts:
        lines.append(note("执行中打断：" + " · ".join(strict_parts)))
    return lines


def _member_row(member: briefings.AttentionMember) -> str:
    head = f"**{pct(member.share)}**" if member.active else "无任务"
    if member.prev_share is not None:
        tail = grey(f"（前 7 天 {pct(member.prev_share)}）")
    elif member.active:
        tail = grey("（前 7 天无任务）")
    else:
        tail = ""
    return f"· {literal(member.name)} {head}{tail}"


def attention_part(view) -> list:
    """Optional 人参与率 section placed before 昨天上线了什么; empty when the 日报 carries no ``attention``."""
    attention = view.briefing.attention
    if attention is None:
        return []
    part = [md(f"**人参与率** {grey('越低越省心')}"), *_attention_headline(attention)]
    if attention.scope != briefings.SCOPE_LOCAL:
        if attention.members:
            part.append(md("\n".join(_member_row(member) for member in attention.members[:MEMBERS_SHOWN])))
        member_notes = []
        if len(attention.members) > MEMBERS_SHOWN:
            member_notes.append(f"另有 {len(attention.members) - MEMBERS_SHOWN} 人")
        if attention.idle_members:
            shown = [literal(name) for name in attention.idle_members[:IDLE_SHOWN]]
            who = "、".join(shown) + (f" 等 {len(attention.idle_members)} 人" if len(attention.idle_members) > IDLE_SHOWN else "")
            member_notes.append(f"{who}近 7 天没有任务")
        if member_notes:
            part.append(note("；".join(member_notes) + "。"))
    extra_lines = []
    sources = [item for item in attention.top_sources if item.events > 0]
    if sources:
        listed = "、".join(
            f"{literal(glued(item.label.replace(' ', NBSP)))}{NBSP}{item.events}{NBSP}次"
            for item in sources)
        extra_lines.append(f"{grey('打断来源：')}{listed}")
    if attention.group.active > 0:
        detail = f"近 7 天 {attention.group.touched}/{attention.group.active}"
        if attention.group.strict_share is not None:
            detail += f"，{glued('打断')}{NBSP}{pct(attention.group.strict_share)}"
        extra_lines.append(f"{grey('群聊')} **{pct(attention.group.share)}**{grey(f'（{detail}）')}")
    if extra_lines:
        part.append(md("\n".join(extra_lines)))
    caveats = []
    if attention.missing_machines:
        shown = [literal(name) for name in attention.missing_machines[:MISSING_SHOWN]]
        who = "、".join(shown) + (f" 等 {len(attention.missing_machines)} 台" if len(attention.missing_machines) > MISSING_SHOWN else "")
        caveats.append(f"未拉到数据：{who}（未计入，不当成 0）")
    missing_prefixes = tuple(f"{name}的计数没算进来" for name in attention.missing_machines)
    notes = [cleaned for item in attention.notes
             if not (missing_prefixes and item.startswith(missing_prefixes))
             and (cleaned := item.strip().rstrip("。.").strip())]
    caveats.extend(literal(item) for item in notes[:NOTES_SHOWN])
    if len(notes) > NOTES_SHOWN:
        caveats.append(f"另有 {len(notes) - NOTES_SHOWN} 条说明未列出")
    if caveats:
        part.append(note("；".join(caveats) + "。"))
    return part


def self_drive_part(view) -> list:
    """Optional Covey 自驱账 placed after 人参与率: how much of the project's work in the last 7 days the owner raised
    himself against what Covey found and pushed on its own; empty when the 日报 carries no ``self_drive``."""
    drive = view.briefing.self_drive
    if drive is None:
        return []
    last, prev = drive.last7, drive.prev7
    head = md(f"**Covey 自驱账** {grey('本专项 · 越高越省心')}")
    caveats = [cleaned for item in drive.notes if (cleaned := item.strip().rstrip("。.").strip())]
    said = [literal(item) for item in caveats[:NOTES_SHOWN]] + (
        [f"另有 {len(caveats) - NOTES_SHOWN} 条说明未列出"] if len(caveats) > NOTES_SHOWN else [])
    if last.owner + last.covey == 0:
        return [head, note("；".join(["近 7 天本专项没有新起的活", *said]) + "。")]
    before = grey(f"（前 7 天 {pct(prev.share)}）") if prev.share is not None else grey("（前 7 天没有活）")
    line = md(f"近 7 天你主动提 **{last.owner}** 单 · Covey 自己发现并推进 **{last.covey}** 项 · "
              f"自驱 **{pct(last.share)}**{before}")
    detail = (f"你提的：找负责人 {last.lead} · 在话题里 {last.topics}；Covey 的：日报勾选 {last.picked} · "
              f"排上自动修 {last.auto_fix} · 管家主动转来 {last.relayed}")
    if last.offered:
        detail += f"；日报列过 {last.offered} 个候选"
    return [head, line, note("；".join([detail, *said]) + "。")]


def repeats_part(view) -> list:
    """Optional 返工与重跑 after the 自驱账: why the project's work was returned in the last days, and at most FLAKY_SHOWN of
    the test modules that passed only when run again, each with its topics; empty when the 日报 carries no ``repeats``."""
    found = view.briefing.repeats
    if found is None:
        return []
    said = [f"返工 **{found.returns}** 次" + ("：" + " · ".join(f"{literal(reason)} {times} 次" for reason, times in found.top)
                                            if found.top else "")]
    if found.flaky:
        said.append(f"重跑才过满 {OFTEN} 次的测试模块 **{len(found.flaky)}** 个：")
    for item in found.flaky[:FLAKY_SHOWN]:
        more = f" 等 {len(item.topics)} 个话题" if len(item.topics) > FLAKY_TOPICS else ""
        where = f"（{'、'.join(item.topics[:FLAKY_TOPICS])}{more}）" if item.topics else ""
        said.append(f"- `{item.module}` {item.times} 次{grey(where)}")
    small = ([f"另有 {len(found.flaky) - FLAKY_SHOWN} 个模块未列出"] if len(found.flaky) > FLAKY_SHOWN else []) + (
        [f"{found.missing} 次返工没记原因"] if found.missing else []) + (
        [f"用户指出问题 {found.corrected} 次"] if found.corrected else []) + [
        literal(cleaned) for item in found.notes[:NOTES_SHOWN] if (cleaned := item.strip().rstrip("。.").strip())]
    return [md(f"**返工与重跑** {grey(f'本专项 · 近 {found.days} 天')}"), md("\n".join(said)),
            *([note("；".join(small) + "。")] if small else [])]


def ui_patrol_part(view) -> list:
    """Optional 凌晨 UI 巡检 after the hard bugs: what the night's headless run of the self-hosted page found, at most
    UI_SHOWN of its hard defects; empty when the 日报 carries no ``ui_patrol``."""
    patrol = view.briefing.ui_patrol
    if patrol is None:
        return []
    when = f"{patrol.at} " if patrol.at else ""
    notes = [literal(cleaned) for item in patrol.notes if (cleaned := item.strip().rstrip("。.").strip())]
    if not patrol.checked:  # It did not get as far as one page: nothing is known of the pages, good or bad.
        return [section("凌晨 UI 巡检"), md(f"{when}巡检**没跑成**，一页也没开，今天的界面没查。"),
                *([note("；".join(notes) + "。")] if notes else [])]
    sizes = "、".join(size.replace("x", "×") for size in patrol.sizes)
    grid = f"{patrol.pages} 个重度场景" + (f" × {sizes}" if sizes else "") + " × 深浅色"
    full = patrol.pages * len(patrol.sizes) * 2  # Light and dark.
    short = f"（应开 {full} 页，没开完）" if patrol.checked < full else ""
    part = [section("凌晨 UI 巡检"),
            note(f"{when}本地无头浏览器 · {grid}，开了 {patrol.checked} 页{short}。")]
    if patrol.hard_total:
        rows = [f"· {literal(item.title)}" for item in patrol.hard[:UI_SHOWN]]
        part.append(md(f"硬缺陷 **{patrol.hard_total}** 处\n" + "\n".join(rows)))
    else:
        part.append(md("开了的页里没查到硬缺陷。" if short else "没查到硬缺陷。"))
    left = []
    if patrol.hard_total > min(len(patrol.hard), UI_SHOWN):
        left.append(f"另有 {patrol.hard_total - min(len(patrol.hard), UI_SHOWN)} 处没列出")
    if patrol.candidates:
        left.append(f"提了 {patrol.candidates} 个修复候选，排在下面的 feature 里或留给负责人挑")
    if patrol.shots:
        left.append(f"截图在状态目录 daily-briefings/{patrol.shots}")  # Of UI_SHOTS' shape: nothing to escape.
    left += notes
    if left:
        part.append(note("；".join(left) + "。"))
    return part


def shipped_part(view) -> list:
    shipped = view.briefing.yesterday
    rows = [f"{tag(*SHIPPED_TAGS[item.kind])} {literal(item.title)}" + (f" {grey(literal(item.ref))}" if item.ref else "")
            for item in shipped[:SHIPPED_SHOWN]]
    part = [section("昨天上线了什么"), md("\n".join(rows)) if rows else note("昨天没有上线新东西。")]
    if len(shipped) > SHIPPED_SHOWN:
        part.append(note(f"另有 {len(shipped) - SHIPPED_SHOWN} 条上线记录未列出。"))
    return part


def bugs_part(view) -> list:
    """The hard bugs fixed today without asking (``auto_fix``), at most ``max_bugs``; the scan's other findings are only
    counted, so a library's reconnects never read as a bug being fixed."""
    briefing = view.briefing
    fixing = briefing.fixing
    shown = fixing[:view.max_bugs]
    part = [section("今天在修的硬 bug")]
    if briefing.paused:
        reasons = "；".join(literal(reason) for reason in briefing.reasons) or "巡检熔断了，等人来看。"
        part.append({"tag": "markdown", "content": f"**今天不自动修 bug**：{reasons}",
                     "icon": {"tag": "standard_icon", "token": "warning_outlined", "color": "red"}})
    rows = [f"· {literal(bug.title)}" + (f" {grey(literal(bug.status))}" if bug.status else "") for bug in shown]
    if rows:
        part.append(md("\n".join(rows)))
    elif not briefing.paused:
        part.append(note("今天没有在修的硬 bug。"))
    left = []
    if len(fixing) > len(shown):
        left.append(f"另有 {len(fixing) - len(shown)} 个在修的没列出（每天最多列 {view.max_bugs} 个）")
    others = len(briefing.bugs) - len(fixing) + briefing.bugs_more
    if others:
        left.append(f"巡检另记了 {others} 个问题，不自动修，没列出")
    if left:
        part.append(note("；".join(left) + "。"))
    return part


def left_out(view) -> list:
    """The grey line on what the card did not list of the 日报's candidates."""
    lines = []
    if view.offer.cooling:
        lines.append(f"另有 {view.offer.cooling} 个候选 {view.cooldown_days} 天内跳过或开工过，这次不再推荐")
    if view.offer.beyond:
        lines.append(f"另有 {view.offer.beyond} 个候选超过每天的上限，没列出")
    return [note("；".join(lines) + "。")] if lines else []


def plan_link(feature) -> str:
    """The link to a candidate's plan, a line of its own under it. core/daily_briefing.py took the URL only of
    characters that cannot end the link or open a tag, so it goes in as written."""
    return f"[{PLAN_LABEL}]({feature.plan_url})"


def form(view, briefing_id) -> dict:
    fields = []
    for i, feature in enumerate(view.offer.features):
        fields.append({"tag": "checker", "name": f"pick_{i}", "checked": False, "text": plain(feature.title)})
        # The reason and the plan's link share one small-print element: no node more on the card for the link.
        lines = [grey(literal(feature.why))] if feature.why else []
        if feature.plan_url:
            lines.append(plan_link(feature))
        if lines:
            fields.append(md("\n".join(lines), size="notation"))
    fields.append({"tag": "button", "name": SUBMIT, "form_action_type": "submit", "type": "primary_filled", "width": "fill",
                   "text": plain(LABEL), "behaviors": [{"type": "callback", "value": {"kind": KIND, "briefing": briefing_id}}]})
    return {"tag": "form", "name": FORM, "vertical_spacing": "6px", "elements": fields}


def outcome_rows(view) -> list:
    rows = []
    for feature in view.offer.features:
        if feature.key in view.picked:
            rows.append(f"{tag('开工', 'green')} {literal(feature.title)}")
        else:
            rows.append(f"{tag('跳过', 'neutral')} {grey(literal(feature.title))}")
        if feature.plan_url:
            rows.append(plan_link(feature))
    return [md("\n".join(rows))] if rows else []


def wake_words(view, name) -> str:
    return WAKE_WORDS[view.wake].format(name=name or "专项", why=view.why)


def decided_line(view) -> dict:
    if view.status == briefings.EXPIRED:
        return note(f"到 {clock(view.decided_at)} 没人确认，按全部跳过处理，{view.cooldown_days} 天内不再推荐这些。")
    skipped = len(view.offer.features) - len(view.picked)
    after = (f"跳过的 {view.cooldown_days} 天内不再推荐。" if skipped else "")
    said = wake_words(view, literal(view.project)) if view.picked else "全部跳过，没有唤醒负责人。"
    return md(f"{at_owner(view.owner)}{grey(clock(view.decided_at) + ' 确认')}：{said}{after}", size="notation")


def features_part(view, briefing_id) -> list:
    part = [section("今天待选的 feature")]
    if view.status == briefings.NOTHING or not view.offer.features:
        return [*part, note("今天没有待选的 feature。"), *left_out(view)]
    if view.status == briefings.OPEN:
        who = "只有你能确认" if at_owner(view.owner) else "只有用户本人能确认"
        hint = f"{who}；不勾或到点没确认都按全部跳过（{view.cooldown_days} 天内不再推荐）"
        return [*part, form(view, briefing_id), md(at_owner(view.owner) + grey(hint), size="notation"), *left_out(view)]
    return [*part, *outcome_rows(view), decided_line(view), *left_out(view)]


def summary(view) -> str:
    return {briefings.OPEN: f"Covey 日报 · 等你确认 {len(view.offer.features)} 个 feature",
            briefings.NOTHING: "Covey 日报 · 今天没有待选的 feature",
            briefings.CONFIRMED: f"Covey 日报 · 已确认开工 {len(view.picked)} 项",
            briefings.EXPIRED: "Covey 日报 · 没人确认，已按全部跳过"}[view.status]


def outcome_text(view, reason) -> str:
    """The line sent under a decided card CardKit would not draw again (``reason``, transport.py's words): what was
    decided, so the group need not trust the form still showing."""
    picked = [feature.title for feature in view.offer.features if feature.key in view.picked]
    skipped = [feature.title for feature in view.offer.features if feature.key not in view.picked]
    head = f"{view.briefing.date} 的日报卡没能更新（{reason}），以这条为准："
    if view.status == briefings.EXPIRED:
        return f"{head}到 {clock(view.decided_at)} 没人确认，{len(skipped)} 项全部跳过，{view.cooldown_days} 天内不再推荐。"
    went = f"开工 {'、'.join(picked)}" if picked else "全部跳过"
    rest = f"；跳过 {'、'.join(skipped)}" if picked and skipped else ""
    then = wake_words(view, view.project) if picked else "没有唤醒负责人。"
    return f"{head}{clock(view.decided_at)} 已确认，{went}{rest}。{then}"


def briefing_card(view, briefing_id) -> dict:
    """The whole card of ``view`` (the 日报 of ``briefing_id``): sent once, then drawn again whole at each change."""
    elements = [*attention_part(view), *self_drive_part(view), *repeats_part(view), *shipped_part(view), *bugs_part(view),
                *ui_patrol_part(view), *features_part(view, briefing_id)]
    if view.briefing.fleet_note:
        elements.append(note(literal(view.briefing.fleet_note)))
    return styled_panel(header(view), elements, summary(view), spacing="8px", forward=False)
