"""整理记忆, once a day while COVEY_MEMORY is on (docs/butler.md 记忆): the memory's 资料 and 决定 put in order by rules alone (no
model), so a project's 决定 are not a pile of every answer the owner ever gave. ``threads`` runs it (its own worker, none with
the memory off: the first ``tick`` of each day), and the evening digest shows that day's run (app/panels/digest.py daily) with 撤销.

For each project not done or cancelled, the ones with the most such entries first (at most MAX_PROJECTS a day, the others
the next), of its entries in use (core/memstore.py entries: memory.json's lines and decisions.jsonl's) only the 资料 and the
决定 (``TIDIED``): never a 规矩 of anybody's, the owner's, the lead's (负责人记的, however long no turn used it), an older line of
the lead's that is a limit (``KEPT_KINDS``) or the style line:

1. What is not this project's matter goes (core/project_memory.py across): an answer whose question names an entry of another
   project's memory by its id (``FOREIGN``: a card that sorted out that project's memory, as a migration asks how each of its
   lines counts; what the owner chose holds in those lines), and an answer whose question a correction of some line names in
   its origin (``DONE``: it was carried out on that line).
2. 用到才留: an entry written IDLE_DAYS ago that no turn used since (core/memory_usage.py idle: a checkpoint's
   ``memory_used``, ``covey memory show``, a question it answered before; being carried is no use) goes to the history.
3. 常用路径 (T994): the paths the observation ledger saw in two topics or written to, the entries of the map with no 用途 whose own
   guide says one, and the entries whose directory is gone or that no turn used for core/path_memory.py IDLE_DAYS become items
   of 待审核 (type path, core/path_memory.py proposals, at most PER_KIND of each a day): nothing of the map changes until the owner
   says 采纳; a device's entry is never looked at, a device never added, its 可写 never changed. The run's ``paths`` says how
   many went in. One proposed again while still open gets the 用途 its guide says now (core/path_memory.py refresh).
3a. 本机环境 (A5, DESIGN 6.8): a 资料 of 全局 in use whose words are this machine's environment (core/memory_gate.py local_env:
   a path, where a tool is, a port) and let no turn skip asking him (``authorizes``) becomes an AGENTS.md 建议 of 待审核 (type
   env, its ``from_code`` the entry's): 采纳 writes it into the home's AGENTS.md and voids the entry (core/memory_review.py),
   不要 keeps it out of the proposals for good. The entry itself is not touched before that. The run's ``env`` says how many
   went in.
4. Nothing is deleted. A line of memory.json is put away by core/project_memory.py settle (only the ids it was given, only
   those parts) and is one line of 记录 with the others of its run (core/memstore.py ``log_change``, the entries as they
   were); a decision of decisions.jsonl is settled through core/memory_gate.py revise (each its own line, which 记录 leaves
   out as it does every answer's). Either is read back by 查记忆 (core/memory_search.py), and 撤销 puts them back.

The record, <state>/memory-tidy.json: {schema_version, runs: [{id, slot, chat_id, at, projects: [{id, name, settled: [[entry,
before, why]], decided?: [[ref, why]], failed?}], paths?, undone?}]}, the last RUNS_KEPT; a slot (``day``: the date) is tidied once
(an older release's slot was the evening digest's time; its run also lists the evening candidates it let go, ``expired``:
that feature is gone, 撤销 leaves them as they are). A record an older release wrote (``cursors``, a ``rules`` list per
project, why ``superseded``) is read the same: those fields are ignored, a ``superseded`` line counts as ``done``. ``view``
is what the evening digest card shows of the day's run (cards/digest.py memory_elements): how many entries went away and
why, with 撤销. Written under its own lock, never across a Feishu call (rule 1); the owner's words never in a log line.
Never raises into the digest or its worker. The worker's ``round`` then runs 记忆自己长's weekly look when it is due
(app/memory/memory_weekly.py run: the model is that one's, never 整理记忆's; never from the digest)."""
from __future__ import annotations

import re
import secrets
import time
from pathlib import Path

from covey.app.memory import memory_weekly
from covey.core import home as homes
from covey.core import jobs, memory, memory_gate, memory_usage, memstore, path_memory, project_memory, projects, statuses, topics
from covey.core.locks import resource_lock
from covey.core.loops import every
from covey.core.state import epoch_seconds, read_object, write_json

FILE = "memory-tidy.json"
SCHEMA = 1
RUNS_KEPT = 14
MAX_PROJECTS = 4
TIDIED = ("note", "decision")  # The kinds 整理记忆 may put away (core/memstore.py KINDS): never a rule.
KEPT_KINDS = ("constraint", "style")  # Lines of memory.json never put away, whatever they are read as: a limit someone set
# (负责人记的 too, one core/memstore.py reads as a 资料 when no turn carried it) and the style line.
IDLE, DONE, FOREIGN, BATCH_DONE = "idle", "done", "foreign", "batch_done"  # Why a line went away; batch_done counts as done in digest.
TICK = 1800  # Seconds between the worker's looks at whether the day's run is done.
MEMBER_BATCH_GRACE_HOURS = 24  # Hours after a member topic finishes before its one-off batch decision is archived as history.
LEAD_BATCH_GRACE_HOURS = 72  # Hours after a lead-asked one-off batch decision and its referenced topics finish.
RECENT_USE_GRACE_HOURS = 24  # Keep a one-off decision active while turns still reference it via USES signals.

# Long-term, cross-batch, design, architecture, division-of-labor, and preference decisions are never auto-archived by the
# one-off batch rule (they remain active until manually retired or naturally idle past IDLE_DAYS).
LONG_TERM_CUES = tuple(memory.CUES) + (
    "长期", "永久", "今后", "后续都", "允许后续", "后续清理", "后续直接", "后续每", "跨批次",
    "常规", "平时", "通用", "全员", "以后都", "每批都", "每次都", "不再保留", "不再问",
    "顺序定为", "怎么分", "默认顺序", "稳跑", "再进 stable", "统一", "必须", "严禁", "禁止", "绝不", "只允许",
)
DESIGN_GUARD_RE = re.compile(
    r"架构|样张|样式|外观|配色|皮肤|肤色|视觉|排版|版式|布局|骨架|风格|交互|动效|组件库"
    r"|路线|规划|方向|分工|口径|主指标|副指标|规范|共识|协议|存储方案|存储分层|分层|开关"
    r"|怎么展示|怎么呈现|怎么吸收|怎么取舍|怎么维护|怎么配|怎么送达|怎么处理名称|怎么算|怎么控节奏"
    r"|按哪套|选哪套|选哪一|哪一套|哪一版|按哪种|走哪条路|分几期|几期|第一期|二期|三期|拍板表|\bU\d{2}\b"
    r"|原则|策略|上限|阈值|边界|准源|水位|放在哪|放哪|主线|怎么处置|按哪边统一|按哪档"
    r"|按哪个|哪种方式|哪些.*母题|怎么推进|怎么衔接|什么时候开|开工顺序|重做|改版|正式重写|开工重写|重写整套|剥离"
    r"|要不要改成|改成按|哪一步|开下一波|评估后定|全套放第|上线前"
)
# Affirmative signals for one-off operational / single-batch approvals (both action and concrete single-instance scope).
ONE_OFF_ACTION_RE = re.compile(
    r"(?<!批量)合入|合进|合并到|(?<!自动)上线(?!前)|部署|发版|切版|切出|推\s*stable|推到\s*stable|热升|升级|升到|升上去"
    r"|切到\s*(?:stable|dev)|刷新一次|重启(?:一次)?|重跑(?:一次)?|补迁移|直接收尾|现在收尾"
    r"|精准清理|按[^，。？]*清理|清掉|改名归档|归档\s*\d+|止血|消警|移走|独享|修回正常"
    r"|配(?:一条|置)?[^，。？]*代理|写回[^，。？]*代理|顺手补上|解除[^，。？]*阻塞"
    r"|试拉|补进来|重授权|发到「|预告怎么发|发给[^，。？]*(?:预告|@)"
    r"|发几张测试卡|请两人扫码|这次就开|尚未恢复前|先临时改用|回退到第\s*\d+\s*代"
    r"|保持不动[^？]*额外做|换哪家模型|重写本机开机配置"
)
ONE_OFF_ANCHOR_RE = re.compile(
    r"现在|立即|马上|立刻|顺手|这次|此次|本次|本批|这批|这一批|这一波|这一轮|这轮|刚推送|刚把|已批准|上面这份"
    r"|今早|今日|今天|上午|夜里|补签|按序合入|是否授权|是否批准|是否允许|要不要现在|要现在"
    r"|请选一下怎么继续|尚未恢复前|先临时|一次\s*Manager|重启一次|重跑一次|直接收尾|已全部|均已上线|已上线验完"
    r"|\bT\d{2,}\b|\bv\d+\.\d+(?:\.\d+)?\b|\b(?:M\d+-P\d+(?:\.\d+)?|1[a-z](?:-\d+)?)\b"
    r"|\bn\d{2,}-\d{2,}-\d{2,}\b|开发机|的机器|本机|Mac\s*mini|第\s*\d+\s*(?:批|代|轮)|\b\d{1,2}:\d{2}\b"
)
COMMIT_HEX_RE = re.compile(r"(?<![0-9a-fA-F])(?=[0-9a-f]{7,8}(?![0-9a-fA-F]))(?=[0-9]*[a-f])(?=[a-f]*[0-9])[0-9a-f]{7,8}")
TOPIC_NUM_RE = re.compile(r"\bT(\d{2,})\b")


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def lock(state_dir):
    return resource_lock("memory-tidy", str(path(state_dir)))


def load(state_dir) -> dict:
    data = read_object(path(state_dir))
    runs = [run for run in data.get("runs") or () if isinstance(run, dict) and run.get("id")]
    return {"schema_version": SCHEMA, "runs": runs}


def _save(state_dir, data) -> None:
    write_json(path(state_dir), {"schema_version": SCHEMA, "runs": data["runs"][-RUNS_KEPT:]}, ensure_ascii=False, indent=1)


def day(now) -> str:
    """The slot of the day ``now`` is in (local time): a day is tidied once."""
    return time.strftime("%Y-%m-%d", time.localtime(now))


def carried_lines(state_dir, project_id) -> list:
    """The project's entries in use 整理记忆 may put away (``TIDIED``: its 资料 and 决定, never a 规矩), each {id, ref, kind, at,
    text, origin, legacy}: ``legacy`` for a line of memory.json (core/project_memory.py settle puts it away), else a decision
    of decisions.jsonl (core/memstore.py settle)."""
    rows = [row for row in project_memory.stored(state_dir, project_id) if not row["deleted"]]
    stored = {row["id"]: row for row in rows if row["kind"] not in KEPT_KINDS}
    held = {row["id"] for row in rows if row["kind"] in KEPT_KINDS}
    found = []
    for entry in memstore.entries(state_dir, scope="project", owner_key=project_id, kinds=TIDIED, statuses=("active",)):
        store, _, entry_id = memstore.parse_ref(entry.ref)
        legacy = entry_id in stored  # A line of memory.json (an old answer's id is its card's token and place).
        if entry_id in held or (not legacy and store != "decision"):
            continue  # A limit or the style line; or neither memory.json's nor decisions.jsonl's: nothing here puts it away.
        found.append({"id": entry_id, "ref": entry.ref, "kind": entry.kind, "at": entry.at, "text": entry.text,
                      "origin": dict(entry.origin or {}), "legacy": legacy,
                      "applies": str(stored[entry_id].get("applies") or "") if legacy else ""})
    return found


def refs_of(line, project_id) -> list:
    """The refs a line's use is counted under: its own, and for a line of memory.json the one core/memory.py gave it."""
    return list(dict.fromkeys([line["ref"], *([f"project:{project_id}:{line['id']}"] if line.get("legacy") else [])]))


def foreign(line, known, project_id) -> list:
    """The other projects an answer ``line``'s question (its id and the line up to the answer) names an entry of by its id
    (core/project_memory.py quoted, ``known`` its ids); [] for a line that is not an answer (a decision), or whose answer alone
    names one (that is the owner choosing to follow another project's line here)."""
    if line.get("kind") != "decision":
        return []
    asked = f"{(line.get('origin') or {}).get('item') or ''} {str(line.get('text') or '').split('→', 1)[0]}"
    return project_memory.quoted(known, project_id, asked)


def carried(line, done, project_id) -> bool:
    """Whether an answer ``line``'s question was carried out on a line other than itself (``done`` is core/project_memory.py
    carried_out's)."""
    origin = line.get("origin") or {}
    if line.get("kind") != "decision" or not origin.get("question"):
        return False
    refs = set()
    for key in (origin.get("item"), origin.get("index")):
        if key:
            refs |= done.get((origin["question"], key), set())
    return bool(refs - {f"{project_id}:{line['id']}"})


def one_off_batch(text, applies="") -> bool:
    """Whether a decision's wording represents a one-off batch or single-instance operational approval rather than a
    reusable long-term direction, design, preference, or division-of-labor decision."""
    if str(applies or "").strip() == project_memory.ONCE:
        return True
    full = str(text or "")
    question = full.split("→", 1)[0]
    if not question.strip():
        return False
    if any(cue in full for cue in LONG_TERM_CUES) or DESIGN_GUARD_RE.search(question):
        return False
    if not (ONE_OFF_ACTION_RE.search(question) or ONE_OFF_ACTION_RE.search(full)):
        return False
    return bool(ONE_OFF_ANCHOR_RE.search(question) or COMMIT_HEX_RE.search(question))


def topic_activity(state_dir, topic_id, cache) -> tuple[bool, float, bool]:
    """Return ``(is_live, last_activity_at, has_records)`` for one topic from its job records, cached per tidy run."""
    if topic_id in cache:
        return cache[topic_id]
    try:
        records = jobs.topic_job_records(Path(state_dir), topic_id, readonly=True)
    except (OSError, ValueError):
        records = []
    live, last_at = False, 0.0
    for rec in records:
        status = str(rec.get("status") or "")
        if status in statuses.RUNNING or status in ("queued", "waiting_user") or statuses.retry_pending(rec):
            live = True
        for key in ("finished_at", "updated_at", "created_at"):
            ts = epoch_seconds(rec.get(key)) if isinstance(rec.get(key), str) else None
            if ts:
                last_at = max(last_at, ts)
                break
        timings = rec.get("timings")
        if isinstance(timings, dict):
            fin = timings.get("execution_finished")
            if isinstance(fin, (int, float)) and not isinstance(fin, bool):
                last_at = max(last_at, float(fin))
    result = (live, last_at, bool(records))
    cache[topic_id] = result
    return result


def batch_done(state_dir, project_id, line, *, now, usage, lead_topic="", project_threads=(), topic_cache=None) -> bool:
    """Whether ``line`` is a completed one-off batch decision ready to be marked historical (status ``done``) without
    deleting its text: affirmatively matched by ``one_off_batch``, not recently used, with neither its asking topic nor
    any project topic named by T-number still live, and past its completion grace window."""
    if line.get("kind") != "decision":
        return False
    if not one_off_batch(line.get("text") or "", line.get("applies") or ""):
        return False
    last_used = max(((usage.get(ref) or {}).get("last", 0.0) for ref in refs_of(line, project_id)), default=0.0)
    if last_used and now - last_used < RECENT_USE_GRACE_HOURS * 3600:
        return False
    origin = line.get("origin") or {}
    asked = str(origin.get("topic" if line.get("legacy") else "topic_key") or "")
    line_at = float(line.get("at") or 0.0)
    base_anchor = max(line_at, last_used)
    min_grace = MEMBER_BATCH_GRACE_HOURS * 3600 if (asked and asked != lead_topic) else LEAD_BATCH_GRACE_HOURS * 3600
    if not base_anchor or now - base_anchor < min_grace:
        return False
    cache = {} if topic_cache is None else topic_cache
    threads = set(project_threads or ())
    ref_last = 0.0
    for num in set(TOPIC_NUM_RE.findall(str(line.get("text") or ""))):
        matched = topics.find_topic_by_number(state_dir, f"T{num}")
        tid = str((matched or {}).get("topic_id") or "")
        if tid and tid in threads:
            live, last_at, _ = topic_activity(state_dir, tid, cache)
            if live:
                return False
            ref_last = max(ref_last, last_at)
    if asked and asked != lead_topic:
        live, last_at, has_records = topic_activity(state_dir, asked, cache)
        if live:
            return False
        grace = MEMBER_BATCH_GRACE_HOURS * 3600 if has_records else LEAD_BATCH_GRACE_HOURS * 3600
        return now - max(base_anchor, last_at, ref_last) >= grace
    return now - max(base_anchor, ref_last) >= LEAD_BATCH_GRACE_HOURS * 3600


def undone_refs(state_dir) -> set[str]:
    """Refs restored by the owner clicking 撤销 on recent tidy runs, so batch auto-archival does not immediately re-hide them."""
    found: set[str] = set()
    for run in load(state_dir)["runs"]:
        if not run.get("undone"):
            continue
        for item in run.get("projects") or ():
            pid = str(item.get("id") or "")
            for entry_id, _, _ in item.get("settled") or ():
                if pid and entry_id:
                    found.add(f"project:{pid}:{entry_id}")
            for ref, _ in item.get("decided") or ():
                if ref:
                    found.add(str(ref))
    return found


class MemoryTidy:
    """整理记忆's worker (``threads``, app/unified.py features) and the digest's hook (app/panels/digest.py ``memory_tidy``):
    ``runtime`` for the log and the shutdown."""

    def __init__(self, runtime, topics=None):
        self.runtime = runtime
        self.topics = topics  # The 辅助模型's way to a Harness for 记忆自己长's weekly look (app/memory/memory_weekly.py run).

    def threads(self):
        """Its worker, only while COVEY_MEMORY is on (app/unified.py worker_targets): the day's run, once a day, then
        记忆自己长's weekly look on the same clock (``round``)."""
        if not memory.enabled():
            return ()
        return (("memory-tidy", lambda ctx: every(self.runtime, TICK, self.round, args=(ctx,), isolate="memory-tidy")),)

    def round(self, ctx, now=None) -> dict:
        """The worker's one look: the day's run (``tick``), then, outside its lock and never from the digest, 记忆自己长's
        weekly look when it is due (app/memory/memory_weekly.py run: its own model calls, its own record). Never raises."""
        found = self.tick(ctx, now)
        if memory.enabled():
            memory_weekly.run(self.runtime, self.topics, Path(ctx.state_dir), home_of(ctx), now=now)
        return found

    def tick(self, ctx, now=None) -> dict:
        """The day's run, tidied first when it was not (the module's docstring); {} with the memory off. Never raises."""
        if not memory.enabled():
            return {}
        now = time.time() if now is None else now
        try:
            return self.run(ctx, None, day(now), now)
        except Exception as exc:  # noqa: BLE001 - the next tick tries again
            self.runtime.log(f"memory tidy failed: {type(exc).__name__}")
            return {}

    def view(self, ctx, chat, slot, now=None) -> dict:
        """The day's run as the evening digest shows it (``slot``, the digest's, is not the run's: a day is tidied once,
        whoever comes first), tidied first when it was not; {} when nothing was put in order. Never raises."""
        try:
            return view_of(self.tick(ctx, now))
        except Exception as exc:  # noqa: BLE001 - the digest goes out without it
            self.runtime.log(f"memory tidy failed: {type(exc).__name__}")
            return {}

    def run(self, ctx, chat, slot, now=None) -> dict:
        """The run of ``slot``: the one kept when there is one, else tidied now (every project not done or cancelled, of
        ``chat`` alone when given) and kept. Under the run's lock, so the worker and the digest never tidy the same slot twice."""
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        with lock(state):
            kept = next((run for run in load(state)["runs"] if run.get("slot") == slot), None)
            if kept is not None:
                return kept
            run = self._tidy(state, chat, slot, now)
            found = self._paths(state, home_of(ctx), now)
            if found:
                run["paths"] = found
            moved = self._env(state, now)
            if moved:
                run["env"] = moved
            data = load(state)
            data["runs"].append(run)
            _save(state, data)
        return run

    def _tidy(self, state, chat, slot, now) -> dict:
        usage = memory_usage.idle_view(state)  # Both use files (core/memory_usage.py counts).
        restored = undone_refs(state)
        found = []
        live = [record for record in projects.records(state, chat or None)
                if record.get("state") not in (projects.DONE, projects.CANCELLED)]
        sized = sorted(((record, carried_lines(state, record["id"])) for record in live), key=lambda item: -len(item[1]))
        memories = project_memory.across(state)
        ids, done = project_memory.ids(memories), project_memory.carried_out(memories)
        for record, tidied in sized[:MAX_PROJECTS]:
            if not tidied:
                continue
            pid = record["id"]
            lead_topic = str(record.get("lead_topic_id") or "")
            project_threads = tuple(str(tid) for tid in record.get("threads") or () if isinstance(tid, str) and tid)
            topic_cache = {}
            changes, decided = [], []
            for line in tidied:
                refs = refs_of(line, pid)
                if foreign(line, ids, pid):
                    reason = FOREIGN
                elif carried(line, done, pid):
                    reason = DONE
                elif not any(ref in restored for ref in refs) and batch_done(
                        state, pid, line, now=now, usage=usage, lead_topic=lead_topic,
                        project_threads=project_threads, topic_cache=topic_cache):
                    reason = BATCH_DONE
                elif all(memory_usage.idle(usage, ref, line["at"], now=now) for ref in refs):
                    reason = IDLE
                else:
                    reason = ""
                if not reason:
                    continue
                if line["legacy"]:
                    changes.append({"id": line["id"], "valid": "done", "why": reason})
                else:
                    decided.append([line["ref"], reason])
            why = {change["id"]: change["why"] for change in reversed(changes)}
            before_logged = self._snapshots(state, pid, changes)
            settled = project_memory.settle(state, pid, changes, now=now) if changes else []
            self._record(state, pid, settled, why, before_logged, now)
            decided = [[ref, reason] for ref, reason in decided if self._settle(state, ref, reason)]
            found.append({"id": pid, "name": str(record.get("name") or ""),
                          "settled": [[entry, before, why.get(entry, DONE)] for entry, before in settled],
                          **({"decided": decided} if decided else {})})
            self.runtime.log(f"memory tidy project={pid} put_away={len(settled) + len(decided)}")
        return {"id": "t" + secrets.token_hex(4), "slot": slot, "chat_id": chat or "", "at": now,
                "projects": [item for item in found if item["settled"] or item.get("decided")]}

    def _paths(self, state, home, now) -> int:
        """常用路径's items of 待审核 for the day (the module's docstring, 3.): how many are new. Never raises."""
        try:
            items = path_memory.proposals(state, home, now=now)
            put = memstore.review_put_many(state, items, now=now)
            redrafted = path_memory.refresh(state, items, put, now=now)
        except Exception as exc:  # noqa: BLE001 - the memory's tidying stands without it
            self.runtime.log(f"memory tidy paths failed: {type(exc).__name__}")
            return 0
        count = sum(1 for _, new in put if new)
        if count or redrafted:
            self.runtime.log(f"memory tidy paths proposed={count} redrafted={redrafted}")
        return count

    def _env(self, state, now) -> int:
        """本机环境's items of 待审核 for the day (the module's docstring, 3a.): how many are new. Never raises."""
        try:
            rows = [memory_gate.env_row(entry.text, kind=entry.kind, title=entry.title, source="tidy",
                                        why=memory_gate.local_env(entry.text), from_code=entry.code, now=now)
                    for entry in memstore.entries(state, scope="global", kinds=("note",))
                    if entry.code and memory_gate.local_env(entry.text) and not memory_gate.authorizes(entry.text, entry.title)]
            put = memstore.review_put_many(state, rows, now=now) if rows else []
        except Exception as exc:  # noqa: BLE001 - the memory's tidying stands without it
            self.runtime.log(f"memory tidy env failed: {type(exc).__name__}")
            return 0
        count = sum(1 for _, new in put if new)
        if count:
            self.runtime.log(f"memory tidy env proposed={count}")
        return count

    def _settle(self, state, ref, reason) -> bool:
        """A decision of decisions.jsonl done (core/memory_gate.py revise: its own line of 记录, which the page leaves out as
        it does every answer's); whether it was."""
        try:
            memory_gate.revise(state, ref, "settle", proof=None, by="butler", source=f"tidy:{reason}")
            return True
        except (OSError, ValueError) as exc:
            self.runtime.log(f"memory tidy settle failed: {type(exc).__name__}")
            return False

    @staticmethod
    def _snapshots(state, pid, changes) -> dict:
        """{line id: (ref, core/memstore.py ``snapshot``)} of the lines ``changes`` name, before they are put away (the change
        log's ``before``)."""
        found = {}
        for change in changes:
            try:
                entry = memstore.find(state, f"project:{pid}:{change['id']}")
            except (OSError, ValueError):
                entry = None
            if entry is not None:
                found[change["id"]] = (entry.ref, memstore.snapshot(entry))
        return found

    def _record(self, state, pid, settled, why, before, now) -> None:
        """What was put away, one line in 记录 (core/memstore.py ``log_change``, as ``archive``) with the entries as they were and
        are, so that line's own 撤销 can put them back; never raises."""
        try:
            done = [entry for entry, _ in settled if entry in before]
            if not done:
                return
            after = {before[entry][0]: memstore.snapshot(memstore.find(state, before[entry][0])) for entry in done}
            memstore.log_change(state, who="butler", action="archive", refs=[before[entry][0] for entry in done],
                                title="整理记忆收起了几条", before={before[entry][0]: before[entry][1] for entry in done},
                                after=after, because={"reason": sorted({why.get(entry, DONE) for entry in done})}, now=now)
        except Exception as exc:  # noqa: BLE001 - the record is not the tidying
            self.runtime.log(f"memory tidy log failed: {type(exc).__name__}")

    def decide(self, ctx, run_id, op, *, now=None) -> dict | None:
        """A click on the digest's 整理记忆 (the owner's): ``op`` undo (撤销: every line the run put away back). The run as it is
        then; None when there is none. A run undone before, or any other ``op`` (the
        retired 确认长期 and 不对), is left as it is (a click delivered twice)."""
        state = Path(ctx.state_dir)
        with lock(state):
            run = next((run for run in load(state)["runs"] if run.get("id") == run_id), None)
        if run is None or op != "undo" or run.get("undone"):
            return run
        token = "u-" + secrets.token_hex(6)  # The run's 撤销 is one step of 记录 (its lines put back, each logged).
        for item in run.get("projects") or ():
            refs = [f"project:{item['id']}:{entry_id}" for entry_id, _, _ in item.get("settled") or ()]
            was = {ref: memstore.find(state, ref) for ref in refs}
            try:
                project_memory.unsettle(state, item["id"], [(entry_id, before) for entry_id, before, _ in item.get("settled") or ()],
                                        now=now)
            except KeyError:
                pass
            for ref in refs:
                if was[ref] is not None:
                    memstore.noted(state, was[ref], ref, who="owner", action="restore", because={"source": "tidy_undo"},
                                   token=token, now=now)
            for ref, _ in item.get("decided") or ():
                entry = memstore.find(state, ref)
                if entry is not None and entry.status == "done":  # Not one changed since (voided, answered anew).
                    memstore.restore(state, ref, who="owner", because={"source": "tidy_undo"}, token=token, now=now)
        with lock(state):
            data = load(state)
            for old in data["runs"]:
                if old.get("id") == run_id:
                    old["undone"] = True
                    run = old
            _save(state, data)
        self.runtime.log(f"memory tidy undo run={run_id}")
        return run


def home_of(ctx) -> str:
    """The home of ``ctx``'s deployment (core/home.py service: 整理记忆 is the deployment's, never a topic's, so an old
    topic's home from before the service moved never stands in for it), '' when it has none."""
    try:
        return str(homes.service(ctx))
    except Exception:  # noqa: BLE001 - the paths are then checked without the home's roots
        return ""


def view_of(run) -> dict:
    """What the digest card shows of ``run``: {run, away {idle, done, foreign}, undone}; {} when it put nothing in order. A line
    an older release put away as ``superseded`` counts as ``done``."""
    if not isinstance(run, dict):
        return {}
    away = {IDLE: 0, DONE: 0, FOREIGN: 0}
    for item in run.get("projects") or ():
        for why in [why for _, _, why in item.get("settled") or ()] + [why for _, why in item.get("decided") or ()]:
            away[why if why in away else DONE] += 1
    if not sum(away.values()):
        return {}
    return {"run": run.get("id") or "", "away": away, "undone": bool(run.get("undone"))}
