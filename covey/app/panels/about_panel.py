"""能做什么 on the web page's 设置 (app/web/web_settings.py ``about``): what this deployment can do and what it lacks, read
only (no button, no model, no Feishu call), so anyone using the bot can see what is ready.

Core features are enabled consistently by default; each entry reports its actual runtime readiness (available Harnesses,
assistant model, personal web preferences, optional extension or deployment configuration such as web workbench or
remote nodes) without exposing internal environment variable toggles.

It has no record of its own: ``facts`` reads the deployment at each push of the page's settings.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import platform
import time

from covey.app import butler_harness
from covey.app.harnesses import able, title_of
from covey.app.panels import welcome
from covey.app.panels.overview import Overview
from covey.cards.welcome import BUTLER_WORDS
from covey.core import butler_settings, butler_tracks, extensions, gates, knowledge, memory, nodes, project_proposals, projects, revisits
from covey.core.harness import backend_capabilities
from covey.core.roster import NAMES

WORK, SAFE, SEE = "work", "safe", "see"
GROUPS = ((WORK, "交给它办事"), (SAFE, "不断、不丢"), (SEE, "看得全、记得住"))


def _butler_state(probe) -> str:
    """welcome.butler_state on the Harness the butler runs on (app/butler_harness.py name_of)."""
    return welcome.butler_state(probe.apps, butler_harness.name_of(butler_settings.load(probe.state_dir), probe.apps))


def _butler(probe):
    state = _butler_state(probe)
    if not state:
        return True, "", ""
    why, how = BUTLER_WORDS[state]
    return False, f"{why}；{how}", ""


def _tracks(probe):
    if butler_tracks.enabled() and not _butler_state(probe):
        return True, "", ""
    if butler_tracks.enabled():
        return False, "要先有可用的管家", ""
    return False, "当前未启用", ""


def _push(probe):
    if not projects.enabled():
        return False, "需要先启用专项", ""
    parts = (("叫醒负责人", projects.autowake_enabled), ("停住问你", projects.ask_enabled),
             ("专项记忆", projects.memory_enabled))
    off = [label for label, on in parts if not on()]
    if not off:
        return True, "", ""
    if len(off) < len(parts):
        return True, "未启用：" + "、".join(off), ""
    return False, "当前未启用", ""


def _tidy(probe):
    if not project_proposals.enabled():
        return False, "当前未启用", ""
    from covey.app import assist
    ok, why = assist.available(SimpleNamespace(apps=probe.apps, default=getattr(probe, "default", ""),
                                               runtime=getattr(probe, "runtime", None)), state=probe.state_dir)
    if not ok:
        return False, "辅助模型不可用：" + why, ""
    return True, "", ""


def _proxy(probe):
    from covey.app.proxy import proxy_send
    from covey.core import proxy as records
    if not proxy_send.available():
        return False, "需要带代答发送器的扩展，并在部署里配好 COVEY_PROXY_PROFILE", ""
    try:
        on = bool(records.read_settings(probe.state_dir).get("enabled"))
    except (OSError, ValueError, AttributeError):
        on = False
    if on:
        return True, "菜单「代答」和网页设置管", ""
    return False, "在菜单「代答」或网页设置里开启", ""


def _always(probe):
    """Built-in capability enabled by default."""
    return True, "", ""


def _rewind(probe):
    """回退 on a Harness enabled here that can drop a session's last turn (core/gates.py REWIND: Claude Code)."""
    if any(_allows(app, gates.REWIND) for app in (probe.apps or {}).values()):
        return True, "", ""
    titles = "、".join(title_of(name) for name in NAMES if name in able(gates.REWIND)) or "能回退的 Harness"
    return False, f"要 {titles}：这台机器没启用它", ""


def _allows(app, feature) -> bool:
    """Whether the Harness app ``app`` can do ``feature`` (core/gates.py FEATURES) on this machine."""
    harness = getattr(app, "harness", None)
    if harness is None:
        return False
    try:
        return gates.allows(backend_capabilities(app.backend, harness.context), feature, harness.context)
    except Exception:  # noqa: BLE001 - one that cannot say is not offered
        return False


def _digest(probe):
    from covey.app.panels.digest import configured
    times = configured(state_dir=probe.state_dir)
    if not times:
        return False, "在网页「设置」→「配置」里开启早晚汇总", ""
    words = "、".join(f"{minute // 60:02d}:{minute % 60:02d}" for minute in times)
    return True, f"每天 {words}（网页设置可改）", ""


def _overview(probe):
    from covey.app.panels import pins
    if not Overview.enabled():
        return False, "当前未启用", ""
    if pins.laid():
        return True, "", ""
    return True, "话题自动置顶未启用", ""


def _dispatch(probe):
    from covey.app.project import dispatch_cards
    if dispatch_cards.enabled():
        return True, "", ""
    return False, "当前未启用", ""


def _memory(probe):
    """记忆, one word for what the owner asked to be kept (docs/glossary.md): lasting asks and knowledge entries."""
    asks, notes = memory.enabled(), knowledge.enabled()
    if asks and notes:
        return True, "", ""
    if asks:
        return True, "知识条目未启用", ""
    if notes:
        return True, "长期要求未启用", ""
    return False, "当前未启用", ""


def _gists(probe):
    from covey.app.launch import workspace_gists
    count = workspace_gists.count()
    if count and project_proposals.enabled():
        return True, f"最近 {count} 个", ""
    if count:
        return False, "需要整理专项同时启用才会写话题要点", ""
    return False, "当前未启用", ""


def _web(probe):
    from covey.core import web_sync
    if web_sync.enabled():
        return True, "", ""
    return False, "运行 ./install --web 自托管，或配好 COVEY_WEB_CONFIG 启用", ""


# (name, group, what it does for the owner, check): ``check(probe)`` is (on, detail/how line, "").
FEATURES = (
    ("管家", WORK, "私聊里说一句就有人接：能答的直接答，要做的开成话题去做", _butler),
    ("同时做几件事", WORK, "管家在忙一件事时，你的下一句也马上有人接", _tracks),
    ("专项", WORK, "跨几天、要拆成几个话题的事，交给一位负责人拆、派、跟进、收尾",
     lambda _p: (True, "", "") if projects.enabled() else (False, "当前未启用", "")),
    ("负责人自己往下推", WORK, "话题做完一轮就叫醒负责人接着派，停住了来问你", _push),
    ("整理专项", WORK, "话题多了提议建专项、归进专项，你点了才做", _tidy),
    ("到点回来看", WORK, "要等 CI、训练、部署的话题，Covey 按约定的时间自动回看，不用你盯",
     lambda _p: (True, "", "") if revisits.enabled() else (False, "当前未启用", "")),
    ("代答", WORK, "替你回白名单里的人", _proxy),
    ("重启不打断", SAFE, "任务在自己的进程里跑，机器人重启、升级都不打断在跑的任务", _always),
    ("换配置不断上下文", SAFE, "话题做到一半换 Harness、模型或工作区，原模型写交接摘要给新模型接着做", _always),
    ("回退一步", SAFE, "Claude Code 的话题能退回上一轮，对话和改过的文件一起退", _rewind),
    ("限流后自动继续", SAFE, "碰上限流或临时故障，到点自动接着做，任务卡上写着几点继续", _always),
    ("撤回和编辑跟着变", SAFE, "撤回一条消息，它开的任务跟着停；编辑了，任务收到改后的话", _always),
    ("在跑时补一句", SAFE, "任务在跑时在话题里补一句，直接送进去，不另开一轮", _always),
    ("设备与机器状况", SAFE, "设备连进来报机器状况，内存紧、盘满、失联会告警",
     lambda _p: (True, "", "") if nodes.enabled() else (False, "在部署里配好 COVEY_NODE_LISTEN 启用", "")),
    ("看板", SEE, "菜单「看板」随时看等你、停住了、在做的事", _always),
    ("早晚汇总", SEE, "到点在私聊发一张汇总卡", _digest),
    ("手上的事", SEE, "私聊置顶一张「手上的事」，等你、在做、有结果的话题也能自动 Pin 上", _overview),
    ("派发卡", SEE, "管家把事转给已有话题后，你的提问下面挂一张实时刷新的卡", _dispatch),
    ("记忆", SEE, "你说过的长期要求、让它“记一下”的事，以后每轮都带上；网页设置「记忆」里看、改、收起", _memory),
    ("历史搜索", SEE, "管家和话题能搜以前做过的事",
     lambda _p: (True, "", "") if knowledge.history_cmd() else (False, "在部署里配好 COVEY_HISTORY_CMD（历史搜索命令路径）启用", "")),
    ("新话题带上最近话题的要点", SEE, "同一工作区新开的话题，先知道最近几个话题在做什么", _gists),
    ("网页工作台", SEE, "网页上看私聊里的话题、专项和设置", _web),
)


class Probe:
    """What the checks read: ``state_dir``, ``apps`` (the Harness apps by name) and ``runtime``."""

    def __init__(self, state_dir, apps, runtime):
        self.state_dir, self.apps, self.runtime = state_dir, apps, runtime


def features(probe) -> list:
    """[{name, group, good, on, line, switch}] of FEATURES; a check that fails says so on its line instead of losing the
    tab."""
    rows = []
    for name, group, good, check in FEATURES:
        try:
            on, line, switch = check(probe)
        except Exception as exc:  # noqa: BLE001 - one feature's reading must not lose the page
            on, line, switch = False, f"读不出来（{type(exc).__name__}）", ""
        rows.append({"name": name, "group": group, "good": good, "on": bool(on), "line": line, "switch": switch})
    return rows


HOSTING_SECONDS = 600  # How long one reading of the hosting is shown: it may ask systemctl, launchctl or crontab.
HOSTING_TONES = {"✓": "ok", "!": "warn", "✗": "fail"}  # service/doctor_words.py's marks, as the page's tones.
_hosting: dict = {}  # Service root -> (monotonic time read, the row).


def hosting(root=None) -> dict:
    """运行环境托管 in one line, for 更新 and 能做什么 (web/client/src/cv/Upgrade.tsx, settings/AboutTab.tsx): whether this
    deployment comes back by itself after a reboot, as ``covey doctor`` says it (service/doctor.py ``boot_report``, words
    from service/doctor_words.py ``boot_row``), whatever hosts it: systemd, launchd, cron or an extension's own. {status,
    summary, next}; read at most every HOSTING_SECONDS."""
    from covey.core.paths import service_root
    from covey.service import doctor, doctor_words

    folder = Path(root) if root is not None else service_root()
    kept = _hosting.get(str(folder))
    if kept is not None and time.monotonic() - kept[0] < HOSTING_SECONDS:
        return dict(kept[1])
    try:
        mark, summary, step = doctor_words.boot_row(doctor.boot_report(folder), "")
        row = {"status": HOSTING_TONES.get(mark, "unknown"), "summary": summary, "next": step}
    except (OSError, ValueError) as exc:
        row = {"status": "unknown", "summary": f"读不出来（{type(exc).__name__}）", "next": ""}
    _hosting[str(folder)] = (time.monotonic(), row)
    return dict(row)


def facts(state_dir, apps, runtime) -> dict:
    """The deployment now: the machine, how it is hosted, the Harnesses, the groups and their features, the extensions
    and the state directory."""
    titles, down = welcome.harnesses(apps, runtime)
    try:
        enabled_pkgs = extensions.enabled()
        loaded = {ext.package: ext for ext in extensions.manifests()}
        packages = [
            pkg for pkg in enabled_pkgs
            if (loaded[pkg].visibility if pkg in loaded else "user") != "internal"
        ]
    except extensions.ExtensionError:
        packages = []
    return {"host": platform.node(), "harnesses": titles, "down": down, "groups": [list(group) for group in GROUPS],
            "features": features(Probe(state_dir, apps, runtime)), "extensions": list(packages),
            "state_dir": str(state_dir), "hosting": hosting()}
