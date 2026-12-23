"""普通话题自动备用: which equivalent model an ordinary topic moves to when its route is out, and the records that say so.

The rules are the owner's (core/butler_settings.py WorkerFailover, off by default, set on the web page's 设置 「模型」). A
topic whose turn failed on a lasting limit of its route moves to the target of the first rule that matches the route
(``rule_for``): a quota spent or a rate limit that holds on, judged as the butler's backup is (core/scheduler_failover.py
``should_failover``: the error is the route's own pool, the limit was retried already or resets minutes off), or a server
fault (404, 5xx, a dropped connection) twice in a row (``decide``). The route it left rests for a while (``rest``,
``<state>/worker-failover.json``), and no topic moves onto a route that rests. A topic moves once a round at most: the
turns that retried one another (``retry_of``) are one round, and one of them that moved already (``switched_in_round``)
keeps the rest where they are, so a topic never goes back and forth. One that would move to another Harness while a
repository it writes has uncommitted changes (``unsaved``) does not move by itself: its card says what to check first,
and 用备用模型接着做 moves it with that check in the handoff (app/launch/switch_handoff.py).

On record: the topic's ``worker_failover`` (FIELD: the binding it left and the one it is on, why, when, whether by
itself; the web page's bar and 切回原模型 read it through ``status``), the failed job's ``worker_failover_state`` (STATE:
switched, held, skipped) with ``worker_failover_note``. The Bridge's side (the move itself, the clicks) is
app/turns/worker_failover.py.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import time
from pathlib import Path

from covey.core import butler, butler_settings, devices, failure, first_output, model_config_scope, scheduler_failover, turn_source
from covey.core.butler_settings import WorkerFailover, WorkerRoute, WorkerRule
from covey.core.jobs import find_job_record, update_job_record_if
from covey.core.locks import resource_lock
from covey.core.model_names import model_name
from covey.core.process import kill_group
from covey.core.state import Unreadable, read_for_write, read_object, write_json
from covey.core.topic_repos import of_topic
from covey.core.topics import topic_file

FILE = "worker-failover.json"
LOCK_NAME = "worker-failover"
FIELD = "worker_failover"  # topic.json: the move a topic is on now.
STATE, NOTE = "worker_failover_state", "worker_failover_note"  # The failed job's record: what became of its move.
SWITCHED, HELD, SKIPPED = "switched", "held", "skipped"
LIMITS = ("rate_limited", "quota_exhausted", "server_fault")
REFUSALS = scheduler_failover.REFUSALS
# A turn whose request hung: nothing moves an ordinary topic for it by itself, a click does (用备用模型接着做, or 切备用重试 while it
# still waited: core/first_output.py SWITCH).
HUNG = "request_hung"
# How long a route rests after a topic moved off it, when its limit said no reset time.
REST_SECONDS = {"rate_limited": 15 * 60, "server_fault": 10 * 60, "request_hung": 10 * 60, "quota_exhausted": 60 * 60}
CHAIN_STEPS = 40  # Of a round's turns (``chain``), at most these are read back.
STATUS_SECONDS = 5  # One ``git status`` of a repository a topic writes.
REASONS = {"rate_limited": "限流", "quota_exhausted": "额度用完", "server_fault": "上游连续出错", "request_hung": "一直没有回应",
           "policy": "安全拒答", "policy_refusal": "安全拒答"}


def triple(route) -> dict:
    """{harness, model, effort} of a WorkerRoute, as the records and the web page hold a binding."""
    return {"harness": route.harness, "model": route.model, "effort": route.effort}


def rule_for(pool: WorkerFailover, harness: str, model: str) -> WorkerRule | None:
    """The first of ``pool``'s legacy rules whose source is ``harness`` with ``model`` (a source with no model: any of its
    models) and whose target is another route; None when none is."""
    for rule in pool.rules:
        if rule.source.harness != harness or (rule.source.model and rule.source.model != model):
            continue
        if (rule.target.harness, rule.target.model) != (harness, model):
            return rule
    return None


def candidates_for(pool: WorkerFailover, harness: str, model: str, *, state_dir=None) -> tuple:
    """Ordered backup routes eligible for ``(harness, model)``: when ``pool.chain`` is set, walk the priority list skipping
    the current route (and any route on the same subpool when ``state_dir`` is given); else collect targets of matching
    legacy ``pool.rules`` in order."""
    current_pool = _pool_key(state_dir, harness, model) if state_dir is not None and pool.chain and harness else ""
    found, seen = [], set()
    routes = pool.chain if pool.chain else tuple(
        rule.target for rule in pool.rules
        if rule.source.harness == harness and (not rule.source.model or rule.source.model == model)
    )
    for route in routes:
        if (route.harness, route.model) == (harness, model) or (route.harness, route.model) in seen:
            continue
        if current_pool and _pool_key(state_dir, route.harness, route.model) == current_pool:
            continue
        seen.add((route.harness, route.model))
        found.append(route)
    return tuple(found)


def offers(pool: WorkerFailover, record, state_dir=None) -> tuple:
    """All candidate backup routes for failed ``record`` in priority order (empty tuple when disabled or ineligible)."""
    if not pool.enabled or not record or record.get("retried_by"):
        return ()
    if failure.failure_code(record) not in (*LIMITS, *REFUSALS, HUNG):
        return ()
    if not (record.get("topic_id") and record.get("backend") and record.get("binding_revision")):
        return ()
    return candidates_for(pool, str(record["backend"]), str(record.get("model") or ""), state_dir=state_dir)


def offer(pool: WorkerFailover, record, *, state_dir=None, now=None) -> WorkerRoute | None:
    """The first candidate route 用备用模型接着做 moves ``record``'s topic to, or None; prefers a non-resting route when
    ``state_dir`` is supplied."""
    found = offers(pool, record, state_dir=state_dir)
    if not found:
        return None
    if state_dir is not None:
        awake = next((cand for cand in found if not resting(state_dir, cand.harness, cand.model, now)), None)
        if awake is not None:
            return awake
    return found[0]


STALE = "switched since"  # ``unfit``: the topic changed its binding after the turn ran (its card is stale).
NOT_ORDINARY = "not an ordinary topic"  # ``unfit``: the butler's, a lead's with the butler off, a 咨询通道.
LEAD_FOLLOWS = "a lead on the butler's setting"  # ``unfit``: its backup is the 备用调度模型 (app/turns/scheduler_failover.py).
# What ``unfit`` says of a topic another backup takes, or none does by its row: nothing of the 备用池 is written on its turn.
ELSEWHERE = frozenset({NOT_ORDINARY, LEAD_FOLLOWS})


def unfit(state_dir, record, topic) -> str:
    """Why ``record``'s topic (its topic.json, ``topic``; its row read in ``state_dir``) is none the 备用池 moves; '' when it
    is an ordinary topic still on the binding the turn ran on. The butler, a project's lead (their backup is the 备用调度模型,
    app/turns/scheduler_failover.py), a 咨询通道, a 代答 topic (its model is the 代答 setting's), one on a device (its Harnesses
    are the device's), a frozen one and a 协作 ask's turn are not; nor a topic switched since (STALE). A lead given its own
    (core/model_config_scope.py) is moved as an ordinary topic is (Traits ``failover_scope`` "scheduler_or_topic"); one on the
    butler's setting is not (LEAD_FOLLOWS)."""
    scope = butler.traits_at(state_dir, record.get("topic_id"), record.get("chat_id")).failover_scope
    if scope not in ("topic", "scheduler_or_topic"):
        return NOT_ORDINARY
    if not turn_source.behavior(record).own_delivery:
        return "a collaboration ask"
    if not topic:
        return "no topic"
    if scope == "scheduler_or_topic" and not model_config_scope.explicit(topic):
        return LEAD_FOLLOWS
    if topic.get("proxy"):
        return "a proxy topic"
    if topic.get("retired"):
        return "a retired topic"
    if devices.device_shaped(str(topic.get("workdir") or "")):  # Whether the device switch is on now or not.
        return "on a device"
    if (topic.get("harness_id") != record.get("backend")
            or int(topic.get("binding_revision") or 1) != int(record.get("binding_revision") or 0)):
        return STALE
    return ""


def chain(state_dir, record) -> list:
    """``record`` and the turns it retried, back to the round's first (``retry_of``), at most CHAIN_STEPS."""
    found, seen = [record], {record.get("key")}
    while len(found) < CHAIN_STEPS:
        earlier = str(found[-1].get("retry_of") or "")
        if not earlier or earlier in seen:
            break
        previous = find_job_record(Path(state_dir), earlier)
        if not isinstance(previous, dict):
            break
        seen.add(earlier)
        found.append(previous)
    return found


def switched_in_round(state_dir, record) -> bool:
    """Whether a turn of ``record``'s round (``chain``) already moved its topic to a backup model."""
    return any(item.get(STATE) == SWITCHED for item in chain(state_dir, record))


def stay(state_dir, key) -> bool:
    """The turn of job ``key`` was stopped after its model hung or its route failed: it goes on on no backup by itself, neither
    its topic's (app/turns/worker_failover.py) nor the butler's (app/turns/scheduler_failover.py), and a 切备用重试 asked of it
    is taken back; whether one was. Written on the record, not kept in memory: the end is acted on once its task process is
    gone, by a new Bridge too. A move made already stays."""
    asked = []

    def open_to_a_move(record) -> bool:
        asked.append(bool(record.get(first_output.SWITCH)))
        return not record.get(STATE) and (asked[-1] or record.get("status") in ("running", "failed"))

    stayed = update_job_record_if(Path(state_dir), key, open_to_a_move,
                                  **{first_output.SWITCH: None, STATE: SKIPPED, NOTE: "stopped"})
    return stayed is not None and asked[-1]


def decide(state_dir, record, target: WorkerRoute, *, claude_snapshot=None, now=None) -> tuple[bool, str]:
    """(whether ``record``'s failure takes its topic off its route to ``target``, why): a spent quota or a lasting rate limit of
    the route's own pool, or the route's second server fault in a row (core/scheduler_failover.py ``should_failover``,
    ``lasting``)."""
    now = time.time() if now is None else now
    harness, model = str(record.get("backend") or ""), str(record.get("model") or "")
    code = failure.failure_code(record)
    if code in ("quota_exhausted", "rate_limited"):
        return scheduler_failover.should_failover(state_dir, harness, model, record, triple(target),
                                                  claude_snapshot=claude_snapshot, now=now)
    if code != "server_fault":
        return False, f"unsupported_code:{code or 'none'}"
    active = scheduler_failover.pool_identity(state_dir, harness, model)
    if active["key"] and active["key"] == scheduler_failover.pool_identity(state_dir, target.harness, target.model)["key"]:
        return False, "same_pool_backup"
    return scheduler_failover.lasting(state_dir, harness, model, record, code, now=now)


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def _pool_key(state_dir, harness, model) -> str:
    return scheduler_failover.pool_identity(state_dir, harness, model)["key"] or f"{harness}:{model}"


def rests(state_dir, saved=None, now=None) -> dict:
    """{pool key: entry} of the routes resting now (``rest``), each under the key its own ``harness``/``model`` has in this
    release: a release that split a pool (an ACP agent's models by family) finds what an older one wrote under the whole
    agent's key in the family of the model that rested, not in every family behind the agent. Two that land on one key keep
    the later ``until``. ``saved``: the file already read (``rest`` holds its lock); entries without a number ``until`` or
    the strings ``harness`` and ``model`` are not rests."""
    now = time.time() if now is None else now
    saved = read_object(path(state_dir)) if saved is None else saved
    found = {}
    for entry in (saved.get("resting") if isinstance(saved.get("resting"), dict) else {}).values():
        if not isinstance(entry, dict) or not isinstance(entry.get("harness"), str) or not isinstance(entry.get("model"), str):
            continue
        until = entry.get("until")
        if isinstance(until, bool) or not isinstance(until, (int, float)) or until <= now:
            continue
        key = _pool_key(state_dir, entry["harness"], entry["model"])
        if key not in found or until > found[key]["until"]:
            found[key] = entry
    return found


def rest(state_dir, harness: str, model: str, code: str, reset_at=None, now=None) -> float:
    """Put the route ``harness``/``model`` to rest after a topic moved off it on ``code``: until its limit's reset when one is
    known, else REST_SECONDS; until when. The file is written back as ``rests`` reads it (rests over dropped, an older
    release's keys moved to this one's). 0 when the file cannot be read now."""
    now = time.time() if now is None else now
    known = isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool) and float(reset_at) > now
    until = float(reset_at) if known else now + REST_SECONDS.get(code, REST_SECONDS["rate_limited"])
    with resource_lock(LOCK_NAME, state_dir):
        try:
            saved = read_for_write(path(state_dir))
        except Unreadable:
            return 0.0
        resting_now = rests(state_dir, saved, now)
        key = _pool_key(state_dir, harness, model)
        if key not in resting_now or until >= resting_now[key]["until"]:
            resting_now[key] = {"until": until, "code": code, "at": now, "harness": harness, "model": model}
        write_json(path(state_dir), {"schema_version": 1, "resting": resting_now}, ensure_ascii=False, indent=1)
    return resting_now[key]["until"]


def resting(state_dir, harness: str, model: str, now=None) -> float:
    """Until when the route ``harness``/``model`` rests (``rests``); 0 when it does not."""
    entry = rests(state_dir, now=now).get(_pool_key(state_dir, harness, model))
    return float(entry["until"]) if entry else 0.0


def _status(directory: str) -> dict:
    """What ``git status`` says of ``directory``: ``changes`` (entries in all), ``staged``, ``unstaged`` (a conflict among
    them), ``untracked`` and ``head`` (its commit's first 8 characters, '' before the first commit); {"changes": -1} when git
    could not tell. It takes no lock (``--no-optional-locks``: the directory may be a checkout another topic is committing
    in), and at STATUS_SECONDS its whole process group is stopped."""
    unread = {"changes": -1}
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = subprocess.Popen(["git", "--no-optional-locks", "-C", directory, "status", "--porcelain=v2", "--branch"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                env=env, start_new_session=True)
    except OSError:
        return unread
    try:
        out, _ = proc.communicate(timeout=STATUS_SECONDS)
    except subprocess.TimeoutExpired:
        kill_group(proc.pid)
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            proc.communicate(timeout=5)
        return unread
    if proc.returncode != 0:
        return unread
    found = {"changes": 0, "staged": 0, "unstaged": 0, "untracked": 0, "head": ""}
    for line in (out or "").splitlines():
        if line.startswith("# branch.oid "):
            head = line.split()[-1]
            found["head"] = "" if head == "(initial)" else head[:8]
        elif line.startswith("? "):
            found["changes"] += 1
            found["untracked"] += 1
        elif line[:2] in ("1 ", "2 ", "u ") and len(line) > 4:
            found["changes"] += 1
            found["staged"] += line[2] != "." and line[0] != "u"
            found["unstaged"] += line[3] != "." or line[0] == "u"
    return found


def unsaved(topic) -> list:
    """The repositories the topic (its topic.json, ``topic``) writes that have uncommitted changes now: its write worktrees
    (core/topic_repos.py) and its own directory when that is a git checkout; [{name, path, changes, staged, unstaged,
    untracked, head}] (``_status``: what the handoff tells apart, and the commit they sat on when the move was made),
    ``changes`` -1 alone where git could not tell (counted as changed: nothing moves blind). Directories that are gone are
    left out."""
    places = [(repo.name, repo.worktree or repo.path) for repo in of_topic(topic) if repo.mode == "write"]
    workdir = str(topic.get("workdir") or "")
    if workdir and (Path(workdir) / ".git").exists():
        places.append((Path(workdir).name, workdir))
    found, seen = [], set()
    for name, where in places:
        if not where or where in seen or not Path(where).is_dir():
            continue
        seen.add(where)
        state = _status(where)
        if state["changes"]:
            found.append({"name": name, "path": where, **state})
    return found


def tree_words(trees) -> str:
    """Where the changes to check are, in a few words: 'covey（3 处没提交）、notes（状态未读到）'."""
    return "、".join(f"{tree['name']}（{'状态未读到' if tree['changes'] < 0 else str(tree['changes']) + ' 处没提交'}）"
                    for tree in trees)


def _kinds(tree) -> str:
    """A repository's uncommitted entries by kind and the commit they sat on, as a move recorded them (one recorded before
    the kinds were has its count alone: a topic.json's ``failover`` outlives the release that wrote it)."""
    if "staged" not in tree:
        return f"{tree['changes']} 处"
    kinds = "、".join(f"{word} {tree[key]} 处" for key, word in (("staged", "已暂存"), ("unstaged", "未暂存"),
                                                                ("untracked", "未跟踪的新文件")) if tree[key])
    return kinds + (f"，切换时 HEAD 在 {tree['head']}" if tree.get("head") else "")


def check_line(trees) -> str:
    """The handoff's lines (app/launch/switch_handoff.py failover_lines) for the write repositories the move found not
    clean. Whose the changes are is not known: the turn before may have left them, or the owner's hand, or another topic
    sharing the checkout. So they are never said to be the previous model's: the next one sorts them against this task,
    staged, unstaged and new files apart, and goes on only with what it can tell is this task's. A repository whose state
    git could not read (``changes`` -1) is said apart: nothing is known of it."""
    read = [tree for tree in trees if tree["changes"] > 0]
    unread = [tree for tree in trees if tree["changes"] < 0]
    lines = ""
    if read:
        places = "；".join(f"{tree['name']}：{tree['path']}（{_kinds(tree)}）" for tree in read)
        lines += ("- 这些写仓里有没提交的内容，来源待核实，不一定是上一个模型留的（" + places + "）。开工前在每个目录分别看"
                  "已暂存（git diff --cached）、未暂存（git diff）和未跟踪的新文件（git status），对照本轮任务只续做能确认属于"
                  "本任务的部分；确认不了的不动，也不要整个回滚或覆盖。\n")
    if unread:
        places = "；".join(f"{tree['name']}：{tree['path']}" for tree in unread)
        lines += ("- 这些写仓的状态未读到（" + places + "）：开工前先跑 git status 看有没有没提交的内容，有就照样对照本轮任务"
                  "核实归属。\n")
    return lines


BINDING = (("harness", "harness_id"), ("model", "model"), ("effort", "effort"), ("work_mode", "work_mode"))


def mark(outgoing: dict, incoming: dict, code: str, *, automatic: bool, job_id, now=None) -> dict:
    """The topic.json FIELD of a move from the binding ``outgoing`` to ``incoming`` (app/binding.py switch_topic's), each
    side's work mode too, so 切回原模型 puts back the mode it left."""
    return {"from": {key: str(outgoing.get(name) or "") for key, name in BINDING},
            "to": {key: str(incoming.get(name) or "") for key, name in BINDING},
            "reason": code, "auto": bool(automatic), "job_id": job_id, "at": time.time() if now is None else now}


def status(topic) -> dict | None:
    """The move ``topic`` (its topic.json) is on now: its FIELD while the topic still runs on the backup it moved to, else
    None (it was switched back, or the owner switched it to something else since)."""
    found = topic.get(FIELD) if isinstance(topic, dict) else None
    if not isinstance(found, dict) or not isinstance(found.get("to"), dict) or not isinstance(found.get("from"), dict):
        return None
    if (str(topic.get("harness_id") or ""), str(topic.get("model") or "")) != (found["to"].get("harness"),
                                                                                found["to"].get("model")):
        return None
    return found


def route_words(harness: str, model: str) -> str:
    """A route as cards name it: 'Antigravity · Gemini 4 Neon', a provider's route kept ('Antigravity · flux/Gemini 4 Neon')
    so two routes of one model read apart."""
    name = model_name(model) or model
    prefix = model.rsplit("/", 1)[0] + "/" if "/" in model else ""
    return " · ".join(part for part in (failure.HARNESS_NAMES.get(harness, harness), prefix + name) if part)


def offered_candidates(state_dir, record) -> tuple:
    """All candidate routes by main-thread.json's failover pool for ``record`` when its topic is eligible (``unfit``)."""
    found = offers(butler_settings.load(state_dir).worker_failover, record, state_dir=state_dir)
    if not found or unfit(state_dir, record, read_object(topic_file(state_dir, record["topic_id"]))):
        return ()
    return found


def offered(state_dir, record, now=None) -> WorkerRoute | None:
    """First preferred route (skipping resting routes when another candidate is awake) for ``record``'s eligible topic."""
    found = offered_candidates(state_dir, record)
    if not found:
        return None
    awake = next((cand for cand in found if not resting(state_dir, cand.harness, cand.model, now)), None)
    return awake if awake is not None else found[0]
