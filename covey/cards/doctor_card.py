"""The 设置 card's 诊断 tab (app/panels/doctor_panel.py): what service/doctor.py found of this deployment, a line a part, in words.

``doctor_rows`` turns the panel's summary (app/panels/doctor_panel.py ``summarize``) into rows (ok, what, detail): the Manager,
this bot's service (its generation, the connections that bring messages and clicks, dropped events, a permission variable
it should not keep), the optional switches it has set (INFO, ``switch_row``), how long Claude Code keeps session transcripts (``cleanup_row``, only with the Claude Harness), agy's 中途汇报 rule and nudge hook (``agy_baseline_row``, only with the agy
Harness), how far it is behind and its daily automatic upgrade (``upgrade_rows``, only with an upgrade record), the bots of the
root in each other's way (``instance_rows``), start at boot, and each Harness's last probe; ``ok`` None is something to know
rather than a fault (no hosting chosen, never probed), INFO only said (other bots in the root). The title bar says how many need a look and when the report was read. No buttons:
the tab only reads (another click on 诊断 folds it, the next one reads again)."""
from __future__ import annotations

from covey.cards import ui
from covey.cards.elements import md, note, panel_header, styled_panel
from covey.core.text import day_clock as clock  # The terminal's doctor (service/doctor_words.py) says times the same way.

TITLE = "诊断"
ICON = "setting_outlined"
NOTE = ("只读：不改任何东西，也不调模型。完整报告在服务器上运行 python3 -B bin/covey_doctor.py。"
        "再点一下「诊断」收起，展开时重新检查。")
HARNESS_NAMES = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
BOOT_MODES = {"systemd-user": "systemd 用户服务", "launchd": "launchd", "cron": "crontab 的 @reboot"}
LOST = {"stalled": "卡住了", "disconnected": "断开了", "unresponsive": "没有回应"}
# The row's dot (core/look.py STATES): green fine, red a fault, orange to know, grey (INFO) only said.
INFO = "info"
MARKS = {True: "result", False: "stopped", None: "waiting", INFO: "idle"}


def manager_row(manager) -> tuple:
    if manager.get("ok"):
        lag = manager.get("lag")
        return True, "服务管理器在运行", (f"巡检延迟 {lag} 秒；" if lag is not None else "") + "机器人退出了会被它拉起来"
    return False, "服务管理器没有回应", "机器人退出了没人拉起；在服务器上运行 covey_service.py start 拉起它"


def service_row(service) -> tuple:
    if not service:
        return None, "没找到这个机器人的服务清单", "它不是由服务管理器托管的，挂了不会被拉起，也不会私聊告诉你"
    if service.get("desired") == "stopped":
        return None, "机器人已停用", "covey_service.py start 重新启用"
    problems = []
    if not service.get("alive"):
        problems.append("进程不在")
    if service.get("connection") in LOST:
        problems.append(f"和飞书的连接{LOST[service['connection']]}")
    if service.get("connected") is False:
        problems.append("收消息或卡片点击的连接没就绪")
    if service.get("dropped"):
        problems.append(f"丢了 {service['dropped']} 个事件")
    if service.get("permission_env"):
        problems.append("清单里留着已不生效的权限变量，要重新注册")
    if service.get("bridge") == "degraded" and not problems:
        problems.append("有部件不正常，看状态目录里的 bridge.log")
    generation = service.get("generation")
    lead = f"第 {generation} 代" if generation is not None else ""
    if service.get("status") == "ready" and not problems:
        return True, "机器人正常", "｜".join(filter(None, [lead, "收消息和卡片点击都连着"]))
    return False, "机器人有问题", "｜".join(filter(None, [lead, *problems])) or "看状态目录里的 bridge.log"


def switch_row(service) -> tuple:
    """INFO row: the deployment settings this service has set (core/switches.py), names and values as shown there; the
    tab shows nothing more of the environment."""
    pairs = [pair for pair in service.get("switches") or () if isinstance(pair, (list, tuple)) and len(pair) == 2]
    if not pairs:
        return INFO, "没设额外部署参数", "按默认配置运行；部署参数见 docs/configuration.md"
    return INFO, f"设了 {len(pairs)} 项部署参数", "｜".join(f"{name}={value}" for name, value in pairs)


def cleanup_row(found) -> tuple:
    """Claude Code's keeping of session transcripts (core/claude_retention.py, ``claude_cleanup`` of the summary): to know
    (orange) with the fix when it keeps few days; fine from 90 days; INFO when its settings cannot be read."""
    state, days = found.get("state"), found.get("days")
    if state in ("low", "missing"):
        return None, f"Claude Code 只保留最近 {days} 天的会话", found.get("hint") or ""
    if state == "ok":
        return True, f"Claude Code 会话保留 {days} 天", "更早的话题仍能接着做、能回退一步"
    return INFO, "没读出 Claude Code 保留会话几天", f"{found.get('path') or 'settings.json'} 读不了或不是 JSON；Claude Code 默认只留 30 天"


def agy_custom_row(found) -> tuple:
    """Antigravity's custom agents (``agy_custom_agents`` of the summary, service/doctor.py agy_custom_row): to know (orange),
    where they are and what to do instead."""
    places = [str(line) for line in found.get("found") or ()]
    count = int(found.get("count") or len(places))
    where = "；".join(places) + (f" 等 {count} 处" if count > len(places) else "")
    return None, "Antigravity 有自定义 agent，用到它的对话按 4 倍扣额度", "｜".join(filter(None, [where, found.get("advice") or ""]))


def agy_baseline_row(found) -> tuple:
    """agy's user configuration (``agy_baseline`` of the summary, service/doctor.py agy_baseline_row): to know (orange) with
    what lacks and what to do; fine with its nudge hooks named."""
    problems = [str(line) for line in found.get("problems") or ()]
    if problems:
        count = int(found.get("count") or len(problems))
        more = f"等 {count} 处" if count > len(problems) else ""
        return None, "Antigravity 的中途汇报配置有缺口", "｜".join(filter(None, [*problems, more, found.get("advice") or ""]))
    return True, "Antigravity 有中途汇报规则和轻推钩子", "、".join(str(name) for name in found.get("hooks") or ())


# The daily automatic upgrade's last day (app/panels/auto_upgrade.py's states): its mark and words.
AUTO_WORDS = {"waiting": (INFO, "推迟了 {tries} 次：{why}"), "started": (INFO, "正在升级：{from} → {to}"),
              "done": (True, "升好了：{from} → {to}"), "partial": (None, "Bridge 升好了，网页没更新上：{why}"),
              "failed": (None, "没升成：{why}"), "blocked": (None, "没升：{why}"), "current": (True, "查过，已是最新"),
              "gave_up": (None, "推迟几次后放弃了：{why}"), "other": (INFO, "交给了网页上点的升级")}


def upgrade_rows(found) -> list:
    """How far this bot is behind by its last check, and its daily automatic upgrade (``upgrade`` of the summary,
    service/doctor.py upgrade_row): to know (orange) when behind, a check that failed or a day that did not go through."""
    rows = []
    check = found.get("check") if isinstance(found.get("check"), dict) else {}
    when = f"{clock(check.get('checked_at'))} 查的" if clock(check.get("checked_at")) else ""
    live, latest = check.get("live") or "?", check.get("latest") or "?"
    if not check:
        pass
    elif check.get("stale"):
        rows.append((INFO, "版本检查早于这次部署", "｜".join(filter(None, [
            f"上次查时是 {live}，现在跑 {found.get('release') or '?'}", "落后多少等下一次检查", when]))))
    elif check.get("error") and not check.get("latest"):
        rows.append((None, "上次检查新版本没查成", "｜".join(filter(None, [str(check["error"]), when]))))
    elif check.get("bridge"):
        rows.append((None, f"版本落后 {check['count']} 个提交" if check.get("count") else "有新版本", "｜".join(filter(None, [
            f"{live} → {latest}", f"现在不能升：{check['blocked']}" if check.get("blocked") else "", when]))))
    else:
        rows.append((True, "已是最新版本", "｜".join(filter(None, [live, when]))))
    auto = found.get("auto") if isinstance(found.get("auto"), dict) else {}
    if auto:
        title = f"定时自动升级：每天 {auto['at']}" if auto.get("at") else "定时自动升级没开"
        if not auto.get("state"):
            rows.append((INFO, title, "还没到点跑过"))
        else:
            ok, words = AUTO_WORDS.get(str(auto.get("state")), (INFO, "状态不明"))
            words = words.format(**{key: str(auto.get(key) or "?") for key in ("tries", "why", "from", "to")})
            at = clock(auto.get("at_time"))
            rows.append((ok, title, "｜".join(filter(None, [("上次：" if not auto.get("at") else "") + words, at]))))
    return rows


# What to do about each kind of the root's bots in each other's way (service/doctor.py instances_row); the terminal's doctor says
# it with the commands.
INSTANCE_NEXT = {"shared_state": "只留一份清单：在服务器上运行 covey_doctor.py 看下一步",
                 "shared_upgrader": "对它升级一次，写一份它自己的 upgrade.json",
                 "auto_upgrade": "只给主力机器人留着定时自动升级，别的去网页「设置 → 更新」关掉",
                 "idle": "不用了就在服务器上停掉它"}


def instance_rows(found) -> list:
    """The bots of this root in each other's way (``instances`` of the summary): to know (orange), a row each."""
    findings = [one for one in found.get("findings") or () if isinstance(one, dict)]
    rows = [(None, str(one.get("what") or ""), INSTANCE_NEXT.get(str(one.get("kind")), "")) for one in findings]
    count = int(found.get("count") or len(findings))
    if count > len(findings):
        rows.append((INFO, f"还有 {count - len(findings)} 条", "完整的见 covey_doctor.py"))
    return rows


LEDGER_WORDS = (("waiting", "等你"), ("stopped", "停住了"), ("stuck", "可能卡住"), ("result", "有结果"))


def ledger_row(found) -> tuple:
    """等用户的账 (``owner_ledger`` of the summary, app/panels/owner_ledger.py): what it counted at the last 对账, and the cards it
    sent again; to know (orange) while a card is missing from the chat or a try did not go out."""
    counts = found.get("counts") if isinstance(found.get("counts"), dict) else {}
    said = "、".join(f"{words} {int(counts.get(key) or 0)}" for key, words in LEDGER_WORDS if counts.get(key)) or "暂无待处理"
    tries, failed, missing = int(found.get("tries") or 0), int(found.get("failed") or 0), int(found.get("missing") or 0)
    detail = "｜".join(filter(None, [said, f"{missing} 张卡片未送达，将自动补发" if missing else "",
                                     f"已补发 {tries} 次，发出 {int(found.get('ok') or 0)} 次" if tries else "",
                                     f"{clock(found.get('checked_at'))} 检查" if clock(found.get("checked_at")) else ""]))
    return (None if missing or failed else True), "待处理卡片齐全" if not missing else "有卡片未送达聊天", detail


def web_sync_rows(found) -> list:
    """Web workbench sync rows (``web_sync`` of the summary, service/doctor.py web_sync_row)."""
    problems = [p for p in found.get("problems") or () if isinstance(p, dict)]
    rows = []
    for p in problems:
        what = str(p.get("what") or "网页同步异常")
        is_note = p.get("level") == "note"
        title = "网页同步近期出错" if is_note else "网页同步持续失败"
        detail = what.split("：", 1)[1] if "：" in what else what
        rows.append((None if is_note else False, title, detail))
    if any(ok is False for ok, _, _ in rows):
        return rows
    if found.get("status") == "ready":
        contract = found.get("contract")
        detail = f"协议 v{contract}" if isinstance(contract, int) and not isinstance(contract, bool) and contract > 0 else ""
        return [(True, "网页同步正常", detail), *rows]
    return rows


def boot_row(boot) -> tuple:
    status, mode = boot.get("status"), boot.get("mode")
    if status == "ready" and boot.get("autostart") is False:
        return None, "开机不会自动拉起", "这台机器没有可用的托管方式；重启机器后要重新运行 ./install"
    if status == "ready":
        return True, "开机会自动拉起", BOOT_MODES.get(mode, "扩展提供的托管")
    if status == "degraded":
        return False, "开机自启没装好", "重新运行 ./install 装好它（docs/operations.md 服务托管）"
    return None, "开机自启没核实", "没找到托管的回执；covey_doctor.py 的 boot 一段说明为什么"


def harness_rows(harnesses) -> list:
    rows = []
    for name, probe in sorted((harnesses or {}).items()):
        shown = HARNESS_NAMES.get(name, name)
        when = clock(probe.get("checked_at"))
        if probe.get("ok"):
            rows.append((True, f"{shown} 能调通", f"{when} 测的" if when else ""))
        else:
            advice = probe.get("advice") or "调用失败"
            rows.append((False, f"{shown} 调不通", "｜".join(filter(None, [advice, f"{when} 测的" if when else ""]))))
    if not rows:
        rows.append((None, "还没测过模型能不能调通", "在服务器上运行 covey_doctor.py --probe-harnesses"))
    return rows


def doctor_rows(data) -> list:
    """(ok, what, detail) of each part of ``data`` (app/panels/doctor_panel.py ``summarize``), in the card's order."""
    if not data:
        return [(None, "还没检查", "再点一下「诊断」")]
    if data.get("error"):
        return [(False, "这次没查成", "读服务配置时出错；在服务器上运行 covey_doctor.py 看完整报告")]
    rows = [manager_row(data.get("manager") or {}), service_row(data.get("service")),
            *([switch_row(data["service"])] if data.get("service") else []),
            *([cleanup_row(data["claude_cleanup"])] if data.get("claude_cleanup") else []),
            *([agy_custom_row(data["agy_custom_agents"])] if data.get("agy_custom_agents") else []),
            *([agy_baseline_row(data["agy_baseline"])] if data.get("agy_baseline") else []),
            *(upgrade_rows(data["upgrade"]) if data.get("upgrade") else []),
            *(web_sync_rows(data["web_sync"]) if data.get("web_sync") else []),
            *([ledger_row(data["owner_ledger"])] if data.get("owner_ledger") else []),
            *(instance_rows(data["instances"]) if data.get("instances") else []), boot_row(data.get("boot") or {}),
            *harness_rows(data.get("harnesses"))]
    if data.get("others"):
        rows.append((INFO, f"同一服务根下还有 {data['others']} 个机器人", "它们的情况见 covey_doctor.py"))
    return rows


def doctor_card(token, view, data, *, top=(), below=()):
    """The tab for ``view`` (its notice) over ``data``; ``top`` is the tab row, ``below`` more elements under the report
    (the 能做什么 part, cards/about_panel.py ``about_elements``)."""
    elements = [*top]
    if view.get("notice"):
        elements.append(ui.receipt(view["notice"]))
    rows = doctor_rows(data)
    for ok, what, detail in rows:
        elements.append(md(f"{ui.dot(MARKS[ok])} **{what}**"))
        if detail:
            elements.append(note(detail))
    elements.append(note(NOTE))
    elements += below
    faults = sum(1 for ok, _, _ in rows if ok is False)
    when = clock((data or {}).get("checked_at"))
    subtitle = "｜".join(filter(None, ["都正常" if not faults else f"{faults} 项要看", f"{when} 查的" if when else ""]))
    return styled_panel(panel_header(ICON, TITLE, subtitle), elements, TITLE)
