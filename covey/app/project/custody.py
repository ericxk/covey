"""带负责人专项子话题的双态托管切换与交回闭环（``delegated`` / ``owner_driven``）：用户进子话题发话或干预时自动接管并释放分流问题卡，用户显式交回时抽取本地进展摘要并高优唤醒负责人。

位于 ``app/project/`` 子包，只向同层与 ``covey/core/`` 导入；持 ``desk-state.json`` 叶级锁期间绝不套取 ``question`` / ``record`` / ``topic_lock`` / ``LOCK``，确保接管与代答并发无死锁、无双提交。

同一话题的交回和接管由 ``switch_lock`` 串成一个一个做：切托管态、把问题卡转给负责人或还给用户（只改问题卡的记录）、写或了结
交回回执都在它里面做完，另一边看不到做了一半的样子（不会落成“亲管 + 问题卡仍转给负责人 + 交回回执还会叫醒负责人”）。它在最外层拿：
先于 ``desk-state.json``、问题卡和记录的锁，持有这些锁时不拿。锁里只改本地记录，不发飞书、不等任务进程：还给用户的问题卡放锁之后
才发（``triage.deliver``）。接管也会在任务进程里发生（任务卡的「停止」转给跑它的任务进程处理，它那唯一的收件线程要拿这把锁），
发实时问题卡又要等这个任务进程回话，锁里等它就会两边互等。所以除了进程内的锁，还要锁话题目录 ``.locks/custody.lock`` 这个文件
（设了本机锁目录时在那里；库模式没设时话题目录不在盘上，
放在状态服务的本机锁目录；都按真实路径算，经软链接进来也是同一把）；不用 ``SharedFileLock``：它会把里面写记录后的通知压到整段做完才发。
"""
from __future__ import annotations

import hashlib
import logging
import threading
from contextlib import contextmanager
from pathlib import Path

from covey.app.project import project_lead, project_loop
from covey.app.project import triage as triage_flow
from covey.core import (board_read, desk_state, memory_words, projects, state_adapter, topic_gist, topics, triage,
                        turn_source, waiting)
from covey.core.checkpoint import read_checkpoint
from covey.core.file_lock import file_lock, runtime_locks_enabled
from covey.core.jobs import find_job_record, topic_job_records
from covey.core.locks import resource_lock
from covey.core.store import directory_store, update_question

logger = logging.getLogger(__name__)

RECEIPT_HANDBACK = "handback"
RECEIPT_TAKEN_OVER = "custody_taken_over"

HANDBACK_NOTE_MAX = 500
HANDBACK_REPLY_MAX = 300
HANDBACK_ARTIFACTS_MAX = 5

OWNER_DRIVEN_SEND_REFUSAL = (
    "{label} 当前由用户亲自跟进，负责人不能直接派活或插话；"
    "如需协作请在专项里告知用户，由用户自行处理或点「交回负责人托管」。"
)
OWNER_DRIVEN_ANSWER_REFUSAL = (
    "{label} 当前由用户亲自跟进，负责人不能替用户答题；问题卡已保留在子话题原对话流里由用户本人处理。"
)
OWNER_DRIVEN_STOP_REFUSAL = (
    "{label} 当前由用户亲自跟进，负责人不能停止它的任务；如需暂停请在专项里告知用户。"
)
OWNER_DRIVEN_FORK_RUNNING_REFUSAL = (
    "{label} 当前由用户亲自跟进且正在运行，不能在运行中分叉；等本轮结束后再只读分叉，或另开新话题。"
)


_switching = threading.local()  # .keys: the topics whose switch_lock this thread holds (it may come back in).


@contextmanager
def switch_lock(state_dir, topic_id: str):
    """One topic's handback and takeover, one at a time, across the Bridge's threads and its task runners (the module
    docstring says why and where it is taken). A thread that holds it already goes on: the file lock is not reentrant. The
    topic is known by its real path, so a state directory reached through a link is the same lock. OSError when its lock
    file cannot be made."""
    folder = Path(state_dir).resolve() / "topics" / topic_id
    key = str(folder)
    held = _switching.__dict__.setdefault("keys", set())
    if key in held:
        yield
        return
    with resource_lock("custody", key):
        lock = folder / ".locks" / "custody.lock"
        if not runtime_locks_enabled():  # Else the lock file is in the runtime lock directory (core/file_lock.py).
            if state_adapter.is_db_mode(state_dir):  # The topic is rows, its folder not made: the host's lock folder.
                name = hashlib.sha256(key.encode()).hexdigest()[:16]
                lock = state_adapter.host_lock_dir(state_dir) / f"custody-{name}.lock"
            lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file_lock(lock):
            held.add(key)
            try:
                yield
            finally:
                held.discard(key)


def _clip(text: str, limit: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def on_owner_engage(
    state_dir,
    topic_id: str,
    chat_id: str,
    reason: str = "owner_spoke",
    *,
    env=None,
    now: float | None = None,
) -> bool:
    """用户亲自进入专项子话题发话或干预时切为 ``owner_driven``：了结还没读的交回回执，放 ``desk-state.json`` 锁后把
    ``HELD`` 问题卡转给用户并记被动态势回执，这些和交回在同一把 ``switch_lock`` 里一个一个做；放了 ``switch_lock`` 再发这些问题卡。
    锁建不了（话题目录写不进）时什么都不切，返回 False。"""
    if not state_dir or not isinstance(topic_id, str) or not topic_id:
        return False
    triage_env = env if env is not None else triage_flow.ENV
    # Its callers (the owner's message, a card's click, the page) go on whatever it says: a record or a lock not had
    # now (the state service away or refusing in DB mode) switches nothing, said here.
    try:
        place = projects.managed_place(state_dir, topic_id)
        if place is None or place.role != projects.MEMBER:
            return False
        record = projects.read_record(state_dir, place.id, readonly=True)
        if not record or projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED):
            return False
        with switch_lock(state_dir, topic_id):
            engaged, moved = _engage(state_dir, topic_id, chat_id, reason, place, triage_env, now=now)
    except (OSError, *state_adapter.UNAVAILABLE) as exc:
        logger.warning("custody switch skipped topic=%s: %s", topic_id[-8:], type(exc).__name__)
        return False
    for question in moved:  # Out of the lock: a live card waits on the task runner, which may want the lock for its own stop.
        try:
            triage_flow.deliver(triage_env, question)
        except Exception as exc:  # noqa: BLE001 - the sweep and the owner's next message ask for the card again
            logger.warning("triage card after custody switch failed topic=%s: %s", topic_id[-8:], type(exc).__name__)
    return engaged


def _engage(state_dir, topic_id: str, chat_id: str, reason: str, place, triage_env, *, now: float | None) -> tuple:
    """``on_owner_engage`` under ``switch_lock``, the records only: (whether the topic was switched, the questions handed on to
    the owner, whose cards are sent after)."""
    was_delegated = desk_state.effective_custody(state_dir, topic_id) == desk_state.CUSTODY_DELEGATED
    try:
        if was_delegated or reason == "owner_takeover":
            desk_state.set_custody(
                state_dir,
                topic_id,
                desk_state.CUSTODY_OWNER,
                by=reason,
                open_desk=True,
                now=now,
            )
        else:
            desk_state.reopen_topic(state_dir, topic_id, chat_id, promote_ephemeral=True, now=now)
    except (OSError, *state_adapter.UNAVAILABLE) as exc:
        logger.warning("custody switch skipped topic=%s: %s", topic_id[-8:], type(exc).__name__)
        return False, []
    if was_delegated:
        # A 交回 the lead has not read yet is the owner's again: it wakes the lead no more (nor its turn that took it, if
        # that ends badly), before the cards it held go back to him.
        try:
            project_lead.settle_thread(state_dir, place.id, topic_id, RECEIPT_HANDBACK, "用户已接回")
        except (OSError, *state_adapter.UNAVAILABLE) as exc:
            logger.warning("handback receipt not settled project=%s topic=%s: %s", place.id[:8], topic_id[-8:], type(exc).__name__)
    # Hand any HELD triage questions on AFTER releasing desk-state.json lock (strict lock DAG); their cards go after switch_lock.
    moved = triage_flow.owner_took(triage_env, topic_id, chat_id) if triage_env is not None and chat_id else []
    if not was_delegated:
        return False, moved
    label = topics.topic_label(Path(state_dir), topic_id) or topic_id[:8]
    title = topics.topic_title(Path(state_dir), topic_id)
    named = f"{label}「{title}」" if title else label
    try:
        project_lead.add_passive_receipt(
            state_dir,
            place.id,
            RECEIPT_TAKEN_OVER,
            f"{named} 已切为用户亲自跟进，暂停自动托管和代答。",
            thread=topic_id,
        )
    except (OSError, *state_adapter.UNAVAILABLE) as exc:
        logger.warning("passive takeover receipt failed project=%s topic=%s: %s", place.id[:8], topic_id[-8:], type(exc).__name__)
    return True, moved


def build_handback_summary(state_dir, topic_id: str, chat_id: str, note: str = "") -> str:
    """零模型调用的本地交接摘要：拼装用户附言、话题要点、最近一轮实测结论、产物清单与用户亲管轮数。"""
    state = Path(state_dir)
    label = topics.topic_label(state, topic_id) or topic_id[:8]
    title = topics.topic_title(state, topic_id)
    named = f"{label}「{title}」" if title else label
    lines = [f"{named} 已由用户交回负责人托管："]
    cleaned_note = _clip(note, HANDBACK_NOTE_MAX)
    if cleaned_note:
        lines.append(f"用户附言：{cleaned_note}")
    gist = topic_gist.gist_of(topic_gist.read(state, topic_id))
    if gist:
        gist_parts = [gist[field] for field in ("essence", "goal", "changed") if gist.get(field)]
        if gist_parts:
            lines.append("话题要点：" + "；".join(gist_parts))
    records = sorted(
        topic_job_records(state, topic_id, readonly=True, chat_id=chat_id or None),
        key=board_read.job_number,
    )
    entry = desk_state.read_entry(state, topic_id)
    since = entry.custody_at if entry is not None and entry.custody_at > 0 else 0.0
    owner_turns = sum(
        1
        for rec in records
        if not board_read.unrun(rec)
        and turn_source.behavior(rec).owner_words
        and (since <= 0 or board_read.started_at(rec) >= since)
    )
    if owner_turns > 0:
        lines.append(f"亲管期间用户共推进 {owner_turns} 轮。")
    latest = next(
        (
            rec
            for rec in reversed(records)
            if not board_read.unrun(rec) and rec.get("status") in ("done", "failed", "interrupted", "cancelled")
        ),
        None,
    )
    if latest is not None:
        raw_reply = str(latest.get("final_text") or "") if latest.get("status") == "done" else board_read.ended_line(latest)
        if raw_reply.strip():
            readable = memory_words.for_chat(raw_reply, state, chat_id, url="") if chat_id else raw_reply
            lines.append(f"最近一轮结论（#{latest.get('job_id')}）：{_clip(readable, HANDBACK_REPLY_MAX)}")
        cp_path = str(latest.get("checkpoint_path") or "")
        cp = read_checkpoint(Path(cp_path)) if cp_path else {}
        raw_artifacts = cp.get("artifacts") if isinstance(cp, dict) else None
        if isinstance(raw_artifacts, list):
            names = [Path(str(item)).name for item in raw_artifacts if str(item or "").strip()]
            if names:
                shown = names[:HANDBACK_ARTIFACTS_MAX]
                extra = f" 等 {len(names)} 个" if len(names) > HANDBACK_ARTIFACTS_MAX else ""
                lines.append("产物：" + "、".join(shown) + extra)
    lines.append("请评估下一步推进或收尾。")
    return "\n".join(lines)


def handback_to_lead(
    state_dir,
    topic_id: str,
    chat_id: str,
    note: str = "",
    *,
    env=None,
    now: float | None = None,
) -> tuple[dict, str]:
    """将亲管子话题交回负责人托管：4 项前置校验、原子切态、抽取摘要并写入高优 ``handback`` 回执唤醒负责人；校验到写回执
    都在 ``switch_lock`` 里，和接管一个一个做（话题和专项先只读校验一遍，不合格的不去建锁）。已经是负责人托管、又没带新附言的，
    什么都不改：返回专项记录和空摘要。"""
    cleaned_note = str(note or "").strip()
    if len(cleaned_note) > HANDBACK_NOTE_MAX:
        raise ValueError(f"交接附言太长（最多 {HANDBACK_NOTE_MAX} 字）")
    _handback_project(state_dir, topic_id, readonly=True)
    with switch_lock(state_dir, topic_id):
        return _hand_back(state_dir, topic_id, chat_id, cleaned_note, now=now)


def _handback_project(state_dir, topic_id: str, readonly: bool = False) -> tuple:
    """(the topic's place, its project's record and state) when ``topic_id`` may be handed back to its lead: a member topic of
    a project with a lead that runs, or rests idle. ValueError saying why not."""
    place = projects.managed_place(state_dir, topic_id)
    if place is None or place.role != projects.MEMBER:
        container = projects.topic_container(state_dir, topic_id)
        if projects.is_group(container):
            raise ValueError("普通分组没有负责人，无法交回负责人托管；先开启负责人再托管")
        raise ValueError("只有带负责人专项下的子话题才能交回负责人托管")
    record = projects.read_record(state_dir, place.id, readonly=readonly)
    st = projects.state_of(record)
    if st == projects.PAUSED:
        if record.get("state_reason") != projects.IDLE:
            raise ValueError("专项当前已暂停，先恢复专项再交回")
    elif st != projects.ACTIVE:
        raise ValueError("专项已经结束，无法交回负责人托管")
    return place, record, st


def _hand_back(state_dir, topic_id: str, chat_id: str, cleaned_note: str, *, now: float | None) -> tuple[dict, str]:
    place, record, st = _handback_project(state_dir, topic_id)
    if not cleaned_note and desk_state.effective_custody(state_dir, topic_id) == desk_state.CUSTODY_DELEGATED:
        return record, ""  # Handed back already, with nothing new to say: no second receipt, no second wake-up.

    state = Path(state_dir)
    stamp = float(now) if now is not None else __import__("time").time()
    open_rows = directory_store(state / "questions").query(
        topic_id=topic_id, chat_id=chat_id, status=frozenset({"pending", "submitting", "uncertain"})
    )
    low_risk_pending: list[tuple[Path, dict]] = []
    for q_path, row in open_rows:
        q_status = str(row.get("status") or "pending")
        if q_status in ("submitting", "uncertain"):
            raise ValueError("这个话题有正在提交的问题，先等提交完成再交回负责人")
        q_job = find_job_record(state, str(row.get("job_key") or "")) if row.get("native_live_question") is True else None
        if waiting.classify_question(row, job=q_job, job_checked=row.get("native_live_question") is True).orphaned_live:
            continue
        if not triage_flow.holdable(row):
            raise ValueError("这个话题还有必须你本人拍板的问题，先答完再交回负责人")
        low_risk_pending.append((Path(q_path), row))

    summary = build_handback_summary(state, topic_id, chat_id, note=cleaned_note)
    if low_risk_pending:
        summary += f"\n提示：该子话题还有 {len(low_risk_pending)} 张低危选择题待处理，请在接手后核对或推进。"

    prev_entry = desk_state.read_entry(state, topic_id)
    desk_state.set_custody(
        state,
        topic_id,
        desk_state.CUSTODY_DELEGATED,
        by=desk_state.OWNER_HANDOFF,
        clear_unseen=True,
        now=stamp,
    )
    reheld_snapshots: list[tuple[Path, dict | None, bool, object]] = []
    reopened_idle = False
    try:
        for q_path, _ in low_risk_pending:
            snap_box: list[tuple[dict | None, bool, object]] = []

            def _rehold(cur):
                if cur.get("status", "pending") != "pending" or not triage_flow.holdable(cur):
                    return None
                if triage.held(cur):
                    return None
                snap_box.append((
                    dict(cur["triage"]) if isinstance(cur.get("triage"), dict) else None,
                    bool(cur.get("display_pending")),
                    cur.get("mirror_state"),
                ))
                updated_q = {
                    **cur,
                    "display_pending": True,
                    "triage": {
                        "state": triage.HELD,
                        "at": stamp,
                        "deadline": stamp + triage.DEADLINE,
                        "project": place.id,
                        "receipt": False,
                    },
                }
                # Only drop mirror_state when no top-level copy exists yet; an existing copy repaints via PUT.
                if not cur.get("mirror_message_id"):
                    updated_q.pop("mirror_state", None)
                return updated_q

            with resource_lock("question-card", str(Path(q_path).absolute())):
                moved_q = update_question(q_path, _rehold)
            if moved_q is not None and snap_box:
                reheld_snapshots.append((q_path, *snap_box[0]))
        prev_idle = record.get("idle")
        prev_idle_reopened = record.get("idle_reopened_at")
        if st == projects.PAUSED and record.get("state_reason") == projects.IDLE:
            record = projects.update(state, place.id, project_loop.reopen)
            reopened_idle = True
        project_lead.add_receipt(state, place.id, RECEIPT_HANDBACK, summary, thread=topic_id, at=stamp)
    except Exception:
        for q_path, old_triage, old_dp, old_mirror in reversed(reheld_snapshots):
            def _restore_q(cur, _ot=old_triage, _odp=old_dp, _om=old_mirror):
                if cur.get("status", "pending") != "pending":
                    return None
                restored = {**cur, "display_pending": _odp}
                if _ot is None:
                    restored.pop("triage", None)
                else:
                    restored["triage"] = dict(_ot)
                if _om is not None:
                    restored["mirror_state"] = _om
                return restored

            try:
                with resource_lock("question-card", str(Path(q_path).absolute())):
                    update_question(q_path, _restore_q)
            except Exception:  # noqa: BLE001 - best-effort rollback
                pass
        if reopened_idle:
            def _restore_idle(data):
                data["state"] = projects.PAUSED
                data["state_reason"] = projects.IDLE
                if prev_idle is None:
                    data.pop("idle", None)
                else:
                    data["idle"] = prev_idle
                if prev_idle_reopened is None:
                    data.pop("idle_reopened_at", None)
                else:
                    data["idle_reopened_at"] = prev_idle_reopened

            try:
                projects.update(state, place.id, _restore_idle)
            except Exception:  # noqa: BLE001 - best-effort rollback
                pass

        def _restore_desk(entries, _stamp):
            if prev_entry is None:
                if topic_id in entries:
                    entries.pop(topic_id, None)
                    return True, [topic_id]
                return False, []
            entries[topic_id] = prev_entry
            return True, [topic_id]

        try:
            desk_state._mutate(state, _restore_desk, now=stamp)
        except Exception:  # noqa: BLE001 - best-effort rollback
            pass
        raise
    return record, summary
