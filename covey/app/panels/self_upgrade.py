"""网页上点一下就升级 (docs/web.md 版本与更新, data contract v39): whether this deployment has a newer version, and its upgrade
started from the page and carried on through the Bridge's own restart.

The core does not know how a deployment is upgraded (a release with extensions is upgraded by the extension's installer, docs/deploy.md
升级与回滚). The installer that can upgrade it writes its upgrader, ``upgrade.json``, ``{"by", "status": [argv], "run": [argv]}``
(core/upgrader.py: the bot's own in its state directory, else the data home's, so one bot of a data home holding several never
checks or upgrades another):
``status`` prints one line of JSON at its end and changes nothing (``{live, latest, bridge, web, count, changes, blocked}``: the
release the service runs and the one an upgrade would deploy, whether the Bridge and the web page would change, the new commits, why
an upgrade cannot start now); ``run`` upgrades (pulls the checkouts, the deploy pre-check, the deploy, the web page) and exits 0 all
done, 4 the Bridge upgraded and the page not, 3 another deploy running, anything else not done. Without the file (a core-only
install, an extension's installer before it wrote one) nothing here runs: no thread, no ``upgrade`` in the page's ``ops``, no item
(AGENTS.md rule 4).

``check`` runs ``status`` (at most STATUS_SECONDS, one at a time) and keeps its answer in ``<state>/upgrade/status.json``; the
``web-upgrade`` thread (app/web/web_sync.py) checks CHECK_SECONDS apart, and soon after an upgrade from the page ended. ``start`` runs
``run`` in a process of its own session (app/turns/runner_spawn.py's way: the Bridge's restart, which is the upgrade's own deploy, never
reaches it) under a wrapper that writes its end into ``<state>/upgrade/run.json``; the new Bridge reads it there. ``view`` is the
``settings`` item ``upgrade`` the page draws. ``shared`` is the one SelfUpgrade of a state directory: the page's and the daily automatic
upgrade's (app/panels/auto_upgrade.py, COVEY_AUTO_UPGRADE) checks never run at once. No Feishu call, no model.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from covey.core import upgrader, versions
from covey.core.paths import data_home
from covey.core.state import write_json

CONFIG = upgrader.NAME  # In the state dir, else the data home (core/upgrader.py): written by the installer that can upgrade this bot.
FOLDER = upgrader.FOLDER  # Under the state dir: status.json (the last check), run.json (the last upgrade from the page).
CHECK_SECONDS = 6 * 3600  # Between two checks of the thread.
FIRST_CHECK_SECONDS = 120  # After the Bridge starts: not in the minute a deploy checks it is up.
AFTER_RUN_SECONDS = 30  # After an upgrade from the page ended: what is new now, so the page stops offering it.
STATUS_SECONDS = 180  # A check fetches two repositories.
SPAWN_SECONDS = 30  # A run whose wrapper has not written its pid yet counts as under way this long after its start.
CHANGES = 20  # The newest commits the page lists.
BLOCKERS = 10  # Structured blocker items kept for status or the last failed pre-check.
TAIL = 8  # The last lines of an upgrade's output kept for the page.
WEB_CHANGE_RE = re.compile(r"网页|工作台|web|界面|UI", re.I)
# Terminal-only instructions that make no sense on the web page (e.g. "按上面“拦下”的项处理", repo-relative docs paths).
TERMINAL_HINT_RE = re.compile(
    r"[。；，\s]*按上面[“\"']?拦下[”\"']?的项处理(?:（[^）]*）|\([^)]*\))?"
    r"|[（(][^）)]*docs/[\w./-]+[^）)]*[）)]"
    r"|\bdocs/[\w./-]+"
)
PRECHECK_META = {
    "rollback": ("当前运行版本与目标版本存在分叉或回退", "先确认本地分叉提交，再在终端执行升级或显式回滚"),
    "restart_blockers": ("仍有任务或操作阻断服务重启", "等待当前任务结束或处理完阻断项后再试"),
    "creating_worktree": ("有工作区正在创建", "等待工作区创建完成后再重试"),
    "proxy_sending": ("本地代理正在发送消息", "稍候片刻再重试"),
    "env_missing": ("服务缺少现网已有的环境变量", "核对服务环境变量配置，补齐后再试"),
    "env_extra": ("当前环境多出未登记的环境变量", "清理多余环境变量后再试"),
    "env_value_diff": ("服务环境变量值与现网不一致", "核对服务环境变量值，确认一致后再试"),
    "permission_env": ("权限环境变量与现网不一致", "核对服务权限配置后再试"),
    "command_diff": ("服务启动命令与现网配置不一致", "核对启动参数后再试"),
    "core_lock_mismatch": ("核心与扩展版本锁定不一致", "先同步扩展与核心仓库后再升级"),
    "extension_env": ("扩展所需的环境变量不完整", "补齐扩展所需环境变量后再试"),
    "extension_checks": ("扩展自检未通过", "修复报错扩展，或先暂时停用该扩展后再升级"),
    "personal_problems": ("个人扩展仓库状态异常", "修复数据根扩展目录下的异常仓库后再试"),
    "dropped_config": ("服务配置包含已废弃参数", "移除已废弃配置项后再升级"),
    "archive": ("现网目录或归档校验未通过", "在终端核对现网发布目录状态后再试"),
}
DONE, PARTIAL, FAILED = "done", "partial", "failed"
RUNNING = "running"
WEB_UNDONE, DEPLOY_RUNNING = 4, 3  # The exit codes ``run`` gives meaning to (the extension's dev/install.py upgrade).
# The wrapper of ``run``: its output into the log, then its end written over ``<state>/upgrade/run.json`` (stdlib only, no file of
# this release needed: the release it started from may be gone from the service by the time it ends). Its write is
# core/state.py atomic_write_bytes's, which it cannot import: a private temp file of its own next to the record, renamed over it.
WRAPPER = r"""
import json, os, subprocess, sys, tempfile, time
record, log, argv = sys.argv[1], sys.argv[2], sys.argv[3:]


def update(**fields):
    try:
        with open(record) as got:
            row = json.load(got)
    except (OSError, ValueError):
        row = {}
    row.update(fields)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(record) + ".", suffix=".tmp", dir=os.path.dirname(record))
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(row, out, ensure_ascii=False)
        os.replace(tmp, record)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


update(pid=os.getpid())
with open(log, "ab") as out:
    try:
        code = subprocess.call(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    except OSError as exc:
        out.write(f"{type(exc).__name__}: {exc}\n".encode())
        code = 127
try:
    with open(log, errors="replace") as got:
        tail = [line.rstrip() for line in got.read().splitlines() if line.strip()][-%d:]
except OSError:
    tail = []
update(code=code, finished_at=time.time(), tail=tail)
""" % TAIL


# An absolute path of two parts or more in what an installer said: the page (maybe hosted on another machine) gets its last part.
LOCAL_PATH = re.compile(r"(?<![\w.~/])/(?:[\w.@+-]+/)+([\w.@+-]+)/?")

_shared: dict = {}
_shared_lock = threading.Lock()


def shared(state_dir, log=lambda text: None) -> "SelfUpgrade":
    """The SelfUpgrade of ``state_dir`` this process shares (made at the first call, with that call's ``log``)."""
    key = str(Path(state_dir).resolve())
    with _shared_lock:
        found = _shared.get(key)
        if found is None:
            found = _shared[key] = SelfUpgrade(state_dir, log)
        return found


def config(home=None, state_dir=None) -> dict | None:
    """``{"by", "status", "run"}`` of the upgrader of the bot of ``state_dir`` (core/upgrader.py places: the first of
    ``<state dir>/upgrade.json`` and ``<data home>/upgrade.json`` that exists) when both are commands (lists of words, the first an
    absolute path); None when there is none or it is not that (never the data home's then: it may be another bot's)."""
    for path in upgrader.places(Path(home) if home else data_home(), state_dir):
        try:
            found = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return None
        break
    else:
        return None
    if not isinstance(found, dict):
        return None
    for name in ("status", "run"):
        argv = found.get(name)
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv) and os.path.isabs(argv[0])):
            return None
    return {"by": str(found.get("by") or ""), "status": list(found["status"]), "run": list(found["run"])}


def read(path) -> dict:
    try:
        found = json.loads(Path(path).read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path, data) -> None:
    write_json(Path(path), data, ensure_ascii=False)


def fresh(parent, name) -> Path:
    """``parent/name`` made now, else ``name-2``, ``name-3``…: another bot of the data home whose upgrade started the same
    second made it first, and two upgrades never write one log."""
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    for number in range(1, 1000):
        folder = parent / (name if number == 1 else f"{name}-{number}")
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(str(parent / name))


def alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def last_json(text) -> dict:
    """The last line of ``text`` that is a JSON object; {} when none is."""
    for line in reversed(str(text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if isinstance(found, dict):
                return found
    return {}


def clean_releases(items) -> list[dict]:
    """Bounded structured release entries for the page (data contract v71), invalid entries dropped."""
    out = []
    for raw in items or ():
        if not isinstance(raw, dict):
            continue
        ver = versions.clip(raw.get("version") or "", 48)
        if not ver:
            continue
        date = str(raw.get("date") or "").strip()
        highlights = [versions.clip(item, versions.HIGHLIGHT_CHARS) for item in (raw.get("highlights") or ())
                      if isinstance(item, str) and item.strip()][:versions.MAX_HIGHLIGHTS]
        breaking = [versions.clip(item, versions.HIGHLIGHT_CHARS) for item in (raw.get("breaking") or ())
                    if isinstance(item, str) and item.strip()][:versions.MAX_BREAKING]
        entry = {"version": ver, "date": date if versions.DATE_RE.fullmatch(date) else "",
                 "title": versions.clip(raw.get("title") or "", versions.TITLE_CHARS), "highlights": highlights}
        if breaking:
            entry["breaking"] = breaking
        out.append(entry)
        if len(out) >= versions.MAX_RELEASES:
            break
    return out


def _non_neg_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def clean_web_text(text, limit=300) -> str:
    """Strip local absolute paths and terminal-only doc/scroll hints from installer messages shown on the page."""
    cleaned = TERMINAL_HINT_RE.sub("", no_paths(text)).strip()
    cleaned = re.sub(r"[；，\s]+$", "", cleaned)
    return versions.clip(cleaned, limit)


def clean_blockers(items) -> list[dict]:
    """Bounded structured blocker items for the page ({code, title, detail?, action?}), empty titles dropped."""
    out = []
    for raw in items or ():
        if not isinstance(raw, dict):
            continue
        title = clean_web_text(raw.get("title") or "", 200)
        if not title:
            continue
        entry = {"code": versions.clip(str(raw.get("code") or "blocked").strip(), 48) or "blocked", "title": title}
        detail = clean_web_text(raw.get("detail") or "", 300)
        action = clean_web_text(raw.get("action") or "", 300)
        if detail:
            entry["detail"] = detail
        if action:
            entry["action"] = action
        out.append(entry)
        if len(out) >= BLOCKERS:
            break
    return out


def _detail_text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "；".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, dict):
        return "；".join(f"{k}: {v}" for k, v in value.items() if v not in (None, "", [], {}))
    return "" if value is True else str(value)


def tail_blockers(tail) -> list[dict]:
    """Extract structured blocker items from an upgrade log's tail ([拦下] lines or legacy summary JSON)."""
    items = []
    for line in tail or ():
        text = str(line).strip()
        if not text.startswith("[拦下]"):
            continue
        body = text.removeprefix("[拦下]").strip()
        parts = [part.strip() for part in body.split("；") if part.strip()]
        if not parts:
            continue
        action = ""
        if len(parts) >= 2 and parts[-1].startswith("建议："):
            action = parts.pop().removeprefix("建议：").strip()
        title = parts[0]
        detail = "；".join(parts[1:])
        items.append({"code": "precheck", "title": title, "detail": detail, "action": action})
    if items:
        return clean_blockers(items)
    for line in reversed(tail or ()):
        text = str(line)
        pos = text.find("拦下：{")
        if pos < 0:
            continue
        raw_json = text[pos + len("拦下："):].strip()
        try:
            found, _ = json.JSONDecoder().raw_decode(raw_json)
        except ValueError:
            continue
        if not isinstance(found, dict):
            continue
        parsed = []
        for key, value in found.items():
            title, action = PRECHECK_META.get(str(key), (f"升级前检查未通过（{key}）", "展开升级日志查看具体原因"))
            parsed.append({"code": str(key), "title": title, "detail": _detail_text(value), "action": action})
        if parsed:
            return clean_blockers(parsed)
    return []


def clean_status(found) -> dict:
    """What the page reads of ``status``'s answer, each field of its type (a newer installer's extra fields are dropped)."""
    web = found.get("web") if isinstance(found.get("web"), dict) else None
    changes = []
    for each in found.get("changes") or ():
        if isinstance(each, dict) and each.get("subject"):
            at = each.get("at")
            changes.append({"repo": versions.clip(each.get("repo") or "", 60), "sha": str(each.get("sha") or "")[:12],
                            "subject": versions.clip(each["subject"], 300),
                            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0})
    count = _non_neg_int(found.get("count"))
    total = count if count is not None else len(changes)
    core_count = _non_neg_int(found.get("core_count"))
    ext_count = _non_neg_int(found.get("ext_count"))
    web_count = _non_neg_int(found.get("web_count"))
    if core_count is None and ext_count is None and len(changes) >= total and total > 0:
        ext_count = sum(1 for row in changes if row["repo"] == "covey-internal")
        core_count = len(changes) - ext_count
        if web_count is None:
            web_count = sum(1 for row in changes if WEB_CHANGE_RE.search(row["subject"]))
    blockers = clean_blockers(found.get("blockers"))
    cleaned = {"live": str(found.get("live") or ""), "latest": str(found.get("latest") or ""),
               "bridge": found.get("bridge") is True,
               "web": None if web is None else {"kind": str(web.get("kind") or ""), "current": web.get("current") is True,
                                                "manual": web.get("manual") is True},
               "count": total,
               "changes": changes[:CHANGES], "blocked": clean_web_text(found.get("blocked") or "", 300),
               "live_version": versions.clip(found.get("live_version") or "", 48),
               "latest_version": versions.clip(found.get("latest_version") or "", 48),
               "channel": versions.clip(found.get("channel") or "", 24),
               "releases": clean_releases(found.get("releases"))}
    if core_count is not None:
        cleaned["core_count"] = core_count
    if ext_count is not None:
        cleaned["ext_count"] = ext_count
    if web_count is not None:
        cleaned["web_count"] = web_count
    if blockers:
        cleaned["blockers"] = blockers
    return cleaned


def no_paths(text) -> str:
    """``text`` with each absolute local path as its last part ("…/worktrees/T1/covey-internal 不在…" -> "covey-internal 不在…")."""
    return LOCAL_PATH.sub(r"\1", str(text or ""))


def log_name(log, home) -> str:
    """Where an upgrade's log is, for the page: under the data home relative to it, else its folder's name."""
    if not log:
        return ""
    path = Path(str(log))
    try:
        return str(path.relative_to(home))
    except ValueError:
        return path.parent.name or path.name


def available(status) -> bool:
    """Whether an upgrade would change something: the Bridge, or a page the upgrade updates that is not at the latest yet."""
    web = status.get("web") or {}
    return bool(status.get("latest")) and (status.get("bridge") is True
                                           or (bool(web) and not web.get("current") and not web.get("manual")))


def outcome(run) -> tuple:
    """(state, message) of an upgrade from the page or CLI that ended, by its exit code and the last lines it said.
    The message is the detail only: the page says the state itself (上次更新好了, 只更新了机器人, 没更新成)."""
    code, tail = run.get("code"), [str(line).strip() for line in run.get("tail") or ()]

    def said(*starts):
        return next((line for line in reversed(tail) if line.startswith(starts)), "")
    if code == 0:
        if run.get("by") == "cli":
            if run.get("scope") == "bridge":
                return DONE, "服务已通过命令行更新"
            return DONE, "服务与网页已通过命令行更新" + ("，刷新页面即可生效" if said("[网页] 更新好了") else "")
        return DONE, "服务与网页均已更新" + ("，刷新页面即可生效" if said("[网页] 更新好了") else "")
    if code == WEB_UNDONE:
        why = said("[网页] 没更新上", "[网页]").removeprefix("[网页]").strip()
        if why.startswith("没更新上") and "：" in why:
            why = why.split("：", 1)[1].strip()  # "没更新上（Bridge 已经是新版，不用回滚）：<原因>"
        return PARTIAL, why or "请查看日志"
    if code == DEPLOY_RUNNING:
        return FAILED, "已有部署任务运行中，请等待结束后重试"
    why = said("停在这里", "预检没过", "部署没有全部通过") or (tail[-1] if tail else "")
    cleaned_why = clean_web_text(why, 300)
    if cleaned_why.startswith("预检没过"):
        blockers = tail_blockers(tail)
        if blockers and "：" not in cleaned_why:
            cleaned_why = f"{cleaned_why}：{'；'.join(item['title'] for item in blockers[:3])}"
    return FAILED, cleaned_why or f"退出码 {code}，请查看日志"


class SelfUpgrade:
    """This deployment's upgrade from the page. ``state_dir``: the Bridge's; ``home``: the data home (``data_home()`` by default);
    ``log(text)``: the Bridge's log."""

    def __init__(self, state_dir, log=lambda text: None, home=None, popen=subprocess.Popen, run=subprocess.run,
                 clock=time.time) -> None:
        self.state = Path(state_dir)
        self.folder = self.state / FOLDER
        self.home = Path(home) if home else None
        self.log, self.popen, self.run_status, self.clock = log, popen, run, clock
        self.check_lock = threading.Lock()  # One check at a time: the thread's, the page's 检查更新, the one before an upgrade.
        self.checking = False
        self.started = clock()

    def config(self) -> dict | None:
        return config(self.home, self.state)

    def on(self) -> bool:
        return self.config() is not None

    @property
    def status_path(self) -> Path:
        return self.folder / upgrader.STATUS

    @property
    def run_path(self) -> Path:
        return self.folder / upgrader.RUN

    # -- checking --------------------------------------------------------------------------------------------------------

    def check(self) -> dict:
        """Run ``status`` once (or wait for the one running) and keep its answer; the status kept, with ``error`` when this one failed
        (the fields of the check before stay). Never raises."""
        cfg = self.config()
        if cfg is None:
            return {}
        if not self.check_lock.acquire(blocking=False):
            with self.check_lock:  # Another one runs: its answer is this one's.
                return read(self.status_path)
        self.checking = True
        try:
            if self.running():
                return read(self.status_path)  # It pulls the checkouts: a check now would read them half way.
            kept = read(self.status_path)
            try:
                done = self.run_status(cfg["status"], capture_output=True, text=True, timeout=STATUS_SECONDS,
                                       stdin=subprocess.DEVNULL, cwd=str(self.home or data_home()))
                found = last_json(done.stdout)
                error = "" if found else (" ".join((done.stderr or done.stdout or "").split())[-300:]
                                          or f"检查没有结果（退出码 {done.returncode}）")
            except subprocess.TimeoutExpired:
                found, error = {}, f"检查超过 {STATUS_SECONDS} 秒没结束（取不到两个库的新提交？）"
            except OSError as exc:
                found, error = {}, f"检查没能运行：{type(exc).__name__}"
            status = {**kept, **clean_status(found)} if found else dict(kept)
            status.update(checked_at=self.clock(), error=error[:300])
            write(self.status_path, status)
            if error:
                self.log(f"self upgrade: check failed: {error[:200]}")
            return status
        finally:
            self.checking = False
            self.check_lock.release()

    def resolve_running_release(self) -> str:
        """The release id under ``<data home>/releases/`` this process runs from, or '' when run from a checkout."""
        try:
            rel = Path(__file__).resolve().relative_to(((self.home or data_home()) / "releases").resolve())
        except (OSError, ValueError):
            return ""
        return upgrader.normalize_release(rel.parts[0]) if len(rel.parts) > 1 else ""

    def due(self, now=None) -> bool:
        """Whether the thread checks now: the first time FIRST_CHECK_SECONDS after the start, then CHECK_SECONDS apart,
        AFTER_RUN_SECONDS after an upgrade ended later than the last check, or AFTER_RUN_SECONDS after starting on a
        different release than the last check saw (at most once before normal CHECK_SECONDS throttling resumes)."""
        now = self.clock() if now is None else now
        status = read(self.status_path)
        checked = status.get("checked_at") or 0
        run = read(self.run_path)
        if run.get("finished_at") and run["finished_at"] > checked and now - run["finished_at"] >= AFTER_RUN_SECONDS:
            return True
        if self.running():
            return False
        running_rel = self.resolve_running_release()
        status_live = status.get("live")
        if (running_rel and status_live
                and checked < self.started
                and running_rel != upgrader.normalize_release(status_live)
                and now - self.started >= AFTER_RUN_SECONDS):
            return True
        if now - self.started < FIRST_CHECK_SECONDS:
            return False
        return now - checked >= CHECK_SECONDS

    # -- the upgrade -----------------------------------------------------------------------------------------------------

    def running(self) -> dict | None:
        """The upgrade from the page under way: ``run.json`` with no end and its wrapper alive."""
        run = read(self.run_path)
        if run.get("state") != RUNNING or "code" in run:
            return None
        if run.get("pid"):
            return run if alive(run["pid"]) else None
        return run if self.clock() - (run.get("started_at") or 0) < SPAWN_SECONDS else None

    def start(self, op_id, status=None, by="page") -> str:
        """Check (or take ``status``, a check made just now), then start ``run`` for the operation ``op_id``: the page's, or
        ``by`` "auto" the daily automatic upgrade's (app/panels/auto_upgrade.py); what the ack says. ValueError: nothing started, and why."""
        cfg = self.config()
        if cfg is None:
            raise ValueError("这台 Covey 没配网页上升级（状态目录和数据根里都没有 upgrade.json）：在终端里按安装说明升级")
        if self.running():
            raise ValueError("已经在升级了：等它做完")
        status = self.check() if status is None else status
        if status.get("error") and not status.get("latest"):
            raise ValueError(f"查不到新版本：{no_paths(status['error'])}")
        if status.get("blocked"):
            raise ValueError(f"现在不能升级：{no_paths(status['blocked'])}")
        if not available(status):
            raise ValueError("已经是最新，不用升级")
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        log = fresh((self.home or data_home()) / "deploy-runs", f"{stamp}-{'auto' if by == 'auto' else 'page'}") / "upgrade.log"
        record = {"state": RUNNING, "op_id": str(op_id), "by": str(by), "started_at": self.clock(), "log": str(log),
                  "from": status.get("live") or "", "to": status.get("latest") or "",
                  "from_version": status.get("live_version") or "", "to_version": status.get("latest_version") or "",
                  "channel": status.get("channel") or ""}
        write(self.run_path, record)
        argv = [sys.executable, "-B", "-I", "-c", WRAPPER, str(self.run_path), str(log), *cfg["run"]]
        try:
            # Its own session: the deploy it does restarts this Bridge, and stopping the Bridge's process group never reaches it.
            process = self.popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 cwd=str(log.parent), start_new_session=True)
        except OSError as exc:
            write(self.run_path, {**record, "code": 127, "finished_at": self.clock(), "tail": [f"{type(exc).__name__}: {exc}"]})
            raise ValueError(f"升级没能开始：{type(exc).__name__}") from None
        threading.Thread(target=process.wait, daemon=True, name="self-upgrade-reaper").start()
        self.log(f"self upgrade: started pid={process.pid} {record['from']} -> {record['to']}")
        target_label = record["to_version"] or record["to"]
        to = f" {target_label}" if target_label else ""
        return f"开始升级到{to}：机器人会重启几秒（在跑的任务不中断），网页要重新部署，几分钟后刷新页面"

    # -- what the page reads ---------------------------------------------------------------------------------------------

    def view(self) -> dict:
        """The ``settings`` item ``upgrade`` (data contract v39, docs/web.md 版本与更新), naming no local path (no_paths, log_name):
        logs under the data home relative to it."""
        status, run = read(self.status_path), read(self.run_path)
        shown = clean_status(status)
        shown["blocked"] = clean_web_text(shown["blocked"], 300)
        running = self.running()
        home = self.home or data_home()
        last = None
        if "code" in run:
            state, message = outcome(run)
            tail = [versions.clip(no_paths(line), 300) for line in run.get("tail") or ()][-TAIL:]
            last_blockers = tail_blockers(run.get("tail") or ()) if state == FAILED else []
            last = {"state": state, "message": clean_web_text(message, 300), "at": run.get("finished_at") or 0,
                    "release": run.get("to") or "", "log": log_name(run.get("log"), home),
                    "tail": tail}
            if last_blockers:
                last["blockers"] = last_blockers
            if run.get("to_version"):
                last["version"] = str(run["to_version"])
        elif run.get("state") == RUNNING and running is None:
            last = {"state": FAILED, "message": "升级进程不见了，没有留下结果（结果不确定）：看日志", "at": run.get("started_at") or 0,
                    "release": run.get("to") or "", "log": log_name(run.get("log"), home), "tail": []}
            if run.get("to_version"):
                last["version"] = str(run["to_version"])
        if last is not None and last["state"] != DONE:
            checked_at = float(status.get("checked_at") or 0)
            run_at = float(last["at"] or 0)
            live = upgrader.normalize_release(shown["live"])
            if live and checked_at > run_at:
                web = shown["web"]
                web_ok = web is None or web["current"] or web["manual"]
                run_from = upgrader.normalize_release(run.get("from"))
                run_to = upgrader.normalize_release(run.get("to"))
                if last["state"] == PARTIAL and (web_ok or (run_to and live != run_to)):
                    last = None
                elif last["state"] == FAILED and (
                    (run_from and live != run_from) or (run_to and live == run_to and web_ok)
                ):
                    last = None
        return {**shown, "available": available(shown) and running is None,
                "checked_at": status.get("checked_at") or 0, "checking": self.checking,
                "error": no_paths(status.get("error") or ""),
                "running": None if running is None else {"op_id": running.get("op_id") or "",
                                                          "started_at": running.get("started_at") or 0,
                                                          "log": log_name(running.get("log"), home)},
                "last": last}

    def stamps(self) -> tuple:
        """What ``view`` reads, by stat: the page's item is built again only when one changed (or a full look)."""
        out = [self.checking]
        for path in (self.status_path, self.run_path):
            try:
                info = path.stat()
                out.append((info.st_mtime_ns, info.st_size, info.st_ino))
            except OSError:
                out.append(None)
        out.append(self.running() is not None)
        return tuple(out)
