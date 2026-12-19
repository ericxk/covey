"""话题加入和移出专项 (docs/projects.md 整理专项, COVEY_PROJECTS=1): an ordinary topic becomes a member of a project that is there
(``join_topic``) and a member an ordinary topic again (``leave_topic``), and the existing topics a direct start takes in (``wanted_topics``).

- ``join_topic``: topic.json's ``project`` (under the topic's lock), the record's ``threads`` (so the board and the Pins show it in the
  project's cell), a line of its ``joins`` and a ``joined`` receipt for the lead (app/project/project_lead.py ``add_receipt``). Callers: app/project/projects.py
  (``gather``, a direct start with ``topics``), app/project/project_tidy.py (整理专项), app/project/project_tools.py (the lead's project_topic_add).
- ``leave_topic`` (the owner's 移出, 整理专项's 拆去): the topic leaves the record and the lead gets a ``left`` receipt.

Locks (rules 1 and 2): a topic's lock is taken before LOCK (``set_topic_project`` takes LOCK inside it); no Feishu call is made."""
from __future__ import annotations

import re
from pathlib import Path

from covey.app.panels import revisits
from covey.app.project import project_clicks, project_facts, project_lead, triage as triage_flow
from covey.app.butler.butler_env import arg_text
from covey.app.project.project_clicks import topic_ctx
from covey.core import autonomy_scope, butler_settings, desk_state, night_auto_advance, projects
from covey.core.locks import topic_lock
from covey.core.state import read_object
from covey.core.text import cut
from covey.core.topics import set_topic_project, topic_file, topic_label, topic_title


MAX_JOINED = 10  # Existing topics one direct start takes in.


def topic_line(state, topic) -> str:
    """T31「title」：where its newest job stands, for the lead's start receipt."""
    job = project_facts.newest_job(state, topic) or {}
    now = " ".join(part for part in (str(job.get("status") or ""), str(job.get("status_message") or "")) if part)
    return f"{topic_label(state, topic) or topic[:6]}「{cut(topic_title(state, topic), 30)}」" + (f"：{cut(now, 60)}" if now else "")


def scope_words(state, topic) -> str:
    """``topic``'s 托管 as it holds now, in a few words (core/autonomy_scope.py ``words``): what a move's receipt compares
    (``scope_moved``)."""
    autonomy = night_auto_advance.autonomy_of(butler_settings.load(state))
    return autonomy_scope.words(autonomy_scope.reach(state, topic, autonomy))


def scope_moved(before, after) -> str:
    """What a receipt adds once a topic moved into, out of or between projects changed how 托管 takes it (``before``,
    ``after``: ``scope_words``): a topic that followed a project set to 停托 goes on once out of it, so it is said; '' when
    nothing changed."""
    return f"托管跟着变了（原来：{before}；现在：{after}）" if before != after else ""


def kept_autonomy(state, topics) -> str:
    """What is said of those of ``topics`` with a 托管 setting of their own (core/autonomy_scope.py) as they join a project: they
    keep it, the project's does not reach them ('' for none)."""
    named = []
    for topic in topics:
        mode = autonomy_scope.mode_of(read_object(topic_file(state, topic)))
        if mode != autonomy_scope.INHERIT:
            named.append(f"{topic_label(state, topic) or topic[:6]}（{autonomy_scope.MODE_NAMES[mode]}）")
    return f"其中 {'、'.join(named)}单独设过托管，保留原样，不跟着专项走" if named else ""


def wanted_topics(env, chat, raw):
    """([topic id], [{ref, why}]): the existing topics a direct start takes in, from topic_start's ``topics`` (T numbers or ids,
    a list or one string of them), and the ones it cannot with why (app/butler/butler_topics.py topic_ref's reasons, a lead's, another
    project's, too many)."""
    from covey.app.butler import butler_topics

    if isinstance(raw, str):
        raw = re.split(r"[\s,，、;；]+", raw)
    if not isinstance(raw, (list, tuple)):
        return [], []
    state, joins, refused = Path(env.state_dir), [], []
    for item in raw:
        ref = arg_text(item, 80)
        if not ref:
            continue
        found = butler_topics.topic_ref(env, chat, ref)
        if isinstance(found, str):
            refused.append({"ref": ref, "why": found})
            continue
        topic = found[0]
        if topic in joins:
            continue
        other = projects.topic_project(state, topic)
        if other is not None:
            name = cut(projects.read_record(state, other.id).get("name"), 30) or other.id
            refused.append({"ref": ref, "why": f"是专项「{name}」的负责人" if other.role == projects.LEAD else f"已经在专项「{name}」里"})
        elif len(joins) >= MAX_JOINED:
            refused.append({"ref": ref, "why": f"一次最多收 {MAX_JOINED} 个话题"})
        else:
            joins.append(topic)
    return joins, refused


GATHERED_NOTE = ("这些话题是整理时收进来的，它们做完不等于专项完成：这一轮写下目标（project_goal），用 project_ask "
                 "说明每个话题做到哪、还剩什么、问用户下一步（进展可顺带记一条 project_note），然后等用户，不要收尾")
JOINED, LEFT = "joined", "left"  # The receipts the lead gets.


# Who took a topic in, in the lead's receipt and on the card's 归入记录 (core/projects.py JOIN_BY; "rule" is 整理专项 going by
# the 话题要点's related topics).
BY_WORDS = {"start": "建专项时", "tidy": "整理专项", "rule": "整理专项", "lead": "负责人加话时", "butler": "管家", "owner": "用户在网页上"}


def join_topic(state, pid, topic, *, why="", by="tidy", log=None, quiet=False) -> dict:
    """An ordinary topic becomes a topic of project ``pid``: ``project`` {id, role thread} in its topic.json (under its topic lock),
    in the record's ``threads`` (so the board and the Pins show it in the project's cell, core/projects.py cells), a line of
    its ``joins`` (the card's 归入记录, ``by`` who took it in) and a ``joined`` receipt in the lead's inbox (omitted when
    ``quiet`` is True so the lead is never woken); a project folded
    away opens again (app/project/project_loop.py reopen). Its running turn goes on and a question waiting for the owner stays his; its
    到点回来看 is dropped (app/panels/revisits.py drop_for_project: a project's topic has none; with 话题优先 on a member's stays),
    told to ``log`` when there is one. A group (core/projects.py is_group) only files it: its topic.json and the record's
    ``threads``, no 归入记录, no receipt (there is no lead) and its 到点回来看 and 长命令 kept, an ordinary topic's still.
    The record; ValueError when the project is over or the topic is a lead's or another project's."""
    from covey.app.project import project_loop

    record = projects.read_record(state, pid)
    if not record or projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError("这个专项已经结束了")
    found = projects.topic_project(state, topic)
    if found is not None and (found.id != pid or found.role != projects.MEMBER):
        raise ValueError("这个话题已经在别的专项里")
    if found is None:
        with topic_lock(topic_ctx(state, topic)):
            set_topic_project(state, topic, pid, projects.MEMBER)
    if projects.is_group(record):
        return projects.add_member(state, pid, topic)
    revisits.drop_for_project(state, topic, log)
    from covey.app.panels import bg_commands
    bg_commands.drop_for_project(state, topic, log)
    if topic not in (record.get("threads") or ()):
        projects.add_member(state, pid, topic)
        entry = desk_state.read_entry(state, topic)
        if entry is None or not entry.custody:
            desk_state.set_custody(state, topic, desk_state.CUSTODY_OWNER, by="topic_move", open_desk=False)
        record = projects.log_join(state, pid, topic, by, why)
        if not quiet:
            title = cut(topic_title(state, topic), 30)
            project_lead.add_receipt(state, pid, JOINED, f"{BY_WORDS.get(by, BY_WORDS['tidy'])}把话题{f'「{title}」' if title else ''}"
                                     "归进了这个专项" + (f"：{cut(why, 120)}" if why else ""), thread=topic)
    if not quiet and projects.folded(record):
        record = projects.update(state, pid, project_loop.reopen)
    return record


def leave_topic(state, pid, topic, *, why="", went="", quiet=False) -> bool:
    """移出: ``topic`` an ordinary topic again (app/project/project_clicks.py release), out of the record's ``threads``, and a ``left``
    receipt for the lead; whether it was the project's. ``went``: where 整理专项 takes it (拆去了新专项「X」), said to the lead
    instead of the owner's 移出 (which keeps it out of projects for good). Out of a group: the topic.json and the record's
    ``threads`` alone (``join_topic``)."""
    record = projects.read_record(state, pid)
    if not record or topic not in (record.get("threads") or ()):
        found = projects.topic_project(state, topic)
        if found is None or found.id != pid:
            return False
    project_clicks.release(state, topic, pid)
    projects.remove_member(state, pid, topic)
    if projects.is_group(record):
        return True
    projects.log_leave(state, pid, topic)
    if not quiet:
        title = cut(topic_title(state, topic), 30)
        named = f"「{title}」" if title else ""
        words = (f"话题{named}{went}，不再归这个专项" if went
                 else f"用户把话题{named}移出了这个专项，以后它不再归进来" + (f"：{cut(why, 120)}" if why else ""))
        project_lead.add_receipt(state, pid, LEFT, words, thread=topic)
    return True


def move_topic(state, topic, target_pid, *, by="owner", log=None) -> tuple[bool, str | None, str | None]:
    """Move an ordinary topic into project ``target_pid``, between projects, or out to independent (``target_pid`` empty/None);
    a group is a project here. Validates both old and target projects before mutating either side so a rejected move never
    leaves the topic stranded; with 专项 off neither may be a project with a lead. Out of a project for good (``never_auto``:
    整理专项 never takes it in again) only when it goes out of a project with a lead to no group or project: one taken out of a
    group was only filed there.
    Returns ``(changed, old_pid, new_pid)``."""
    import time
    from covey.core import project_proposals as proposals

    found = projects.topic_project(state, topic)
    if found is not None and found.role == projects.LEAD:
        raise ValueError("专项负责人主话题不能移动归属")
    if any(r.get("lead_topic_id") == topic for r in projects.records(state)):
        raise ValueError("专项负责人主话题不能移动归属")
    old_pid = found.id if found is not None else None
    new_pid = str(target_pid or "") or None
    if old_pid == new_pid:
        return False, old_pid, new_pid
    old_rec = projects.read_record(state, old_pid) if old_pid is not None else {}
    if old_rec and projects.state_of(old_rec) not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError("已结束的专项不能移出话题")
    new_rec = None
    if new_pid is not None:
        new_rec = projects.read_record(state, new_pid)
        if not new_rec or projects.state_of(new_rec) not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError("目标专项不存在或已经结束")
    if not projects.enabled() and (projects.is_managed(old_rec) or projects.is_managed(new_rec)):
        # With 专项 off a project with a lead is no one's to change: no receipt is written for a lead that never reads it.
        raise ValueError("专项功能未开启，带负责人的专项里的话题不能移动")
    from covey.core.topics import is_branch_quiet
    quiet_branch = is_branch_quiet(state, topic)
    was_delegated = desk_state.effective_custody(state, topic) == desk_state.CUSTODY_DELEGATED
    prev_entry = desk_state.read_entry(state, topic)
    was_ephemeral = (
        (prev_entry is not None and prev_entry.desk_state == desk_state.STATE_EPHEMERAL)
        or (prev_entry is None and desk_state.default_desk_state(state, topic) == desk_state.STATE_EPHEMERAL)
    )
    should_open = was_delegated or was_ephemeral
    if old_pid is not None:
        went = f"被用户移到了专项「{cut(new_rec.get('name') or new_pid, 30)}」" if new_pid else ""
        leave_topic(state, old_pid, topic, went=went, quiet=quiet_branch)
        if projects.is_managed(old_rec):
            desk_state.set_custody(state, topic, desk_state.CUSTODY_OWNER, by="topic_move", open_desk=should_open)
            if triage_flow.ENV is not None:
                old_chat = str(old_rec.get("chat_id") or "")
                if old_chat:
                    triage_flow.owner_spoke(triage_flow.ENV, topic, old_chat)
        if new_pid is None and not projects.is_group(old_rec):
            proposals.change_topic(state, topic, lambda flags: flags.update(
                never_auto=True,
                left=[*(flags.get("left") or []), {"project": old_pid, "at": time.time()}],
            ))
    if new_pid is not None:
        join_topic(state, new_pid, topic, by=by, log=log, quiet=quiet_branch)
        if projects.is_managed(new_rec):
            desk_state.set_custody(state, topic, desk_state.CUSTODY_OWNER, by="topic_move", open_desk=should_open)
        else:
            entry = desk_state.read_entry(state, topic)
            if (entry is not None and entry.desk_state == desk_state.STATE_EPHEMERAL) or (
                entry is None and desk_state.default_desk_state(state, topic) == desk_state.STATE_EPHEMERAL
            ):
                desk_state.set_desk(state, topic, desk_state.STATE_OPEN)
        if not projects.is_group(new_rec):
            proposals.change_topic(state, topic, lambda flags: flags.pop("never_auto", None))
    return True, old_pid, new_pid
