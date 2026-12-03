"""What the buttons of a 专项卡 run: stop the project or a task, the pause card's choices, 不要专项, the 分流记录's 不对 form, a deleted library row (the memory's 删 is offline: it only says so).

Each click is checked first: it must belong to the project's lead topic, the topic the card's message routes to (``click``).
``host`` is the component the click came to (its runtime, messenger and voice); app/card_actions.py claims the kinds
(``controls.project_*``, ``steering.project_steer``) and app/project/project_cards.py is the card these buttons are on.
A click decides under the record's lock and is acknowledged (docs/cards.md 卡片动作表与分发): the tasks it stops, the messages
it moves, the cards it redraws and what it says (``say``) come after, in the topic's follow-ups (app/card_lanes.py
``after_ack``); the card itself follows the record (app/project/project_cards.py tick).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace

from covey.app.project import project_end, project_loop
from covey.app.card_lanes import after_ack
from covey.app.card_publish import words
from covey.cards.project_card import ASK_KINDS
from covey.core import dispatch_records as drecords
from covey.core import project_library, projects
from covey.core.jobs import job_key
from covey.core.locks import topic_lock
from covey.core.state import read_object
from covey.core.topics import clear_topic_project, move_topic_message, route_message, topic_file, topic_label

NO_LEAD_JOB = "负责人现在没有在做的一轮。要对它说话，引用这张专项卡直接回复就行。"


def topic_ctx(state_dir, topic_id):
    """What ``topic_lock`` needs of a topic: where its history is, which is the topic's directory."""
    return SimpleNamespace(history_path=topic_file(Path(state_dir), topic_id).parent / "history.jsonl")


def turn_back(ctx, record) -> str:
    """不要专项's first step, the one a click takes before it is acknowledged: the record cancelled as turned back
    (``DOWNGRADED``), under its lock (``project_end.end``; the lead's questions are put away by ``downgrade``, after). What to say
    instead when there is nothing to turn back (done, or cancelled another way, before or since it was read), else '' (turned
    back now, or by a click before that stopped half way)."""
    state, pid = Path(ctx.state_dir), str(record["id"])
    now = projects.read_record(state, pid) or record
    name = words(now.get("name"), 30) or "专项"
    if now.get("state") == projects.DONE:
        return f"专项「{name}」已经做完，没有要降的。"
    if now.get("state") == projects.CANCELLED and now.get("state_reason") != projects.DOWNGRADED:
        return f"专项「{name}」已经取消了。"
    if now.get("state") != projects.CANCELLED:
        try:
            project_end.end(state, pid, projects.CANCELLED, projects.DOWNGRADED, away=False)
        except ValueError:  # Done, or cancelled, since it was read.
            return f"专项「{name}」刚刚已经结束了，没有要降的。"
    return ""


def downgrade(host, ctx, record, *, spare="") -> str:
    """不要专项: the line said to the owner. The record is cancelled first (``turn_back``; ``ProjectCards`` then shrinks the card
    to "⏹ 专项已降为普通话题") and the lead's questions to the owner put away (app/project/project_end.py put_away); the lead's
    queued and running tasks are stopped; the threads (and the topic the project grew from) lose their
    ``project`` field; the card's message, and the lines of the 派发卡 it took in, go back to the topic the project grew from
    (a direct project's, to its first thread; none when it has none). Every step is safe to repeat, so a click on a project that
    was turned back half way finishes it. ``host`` is the component the click came to (its runtime, messenger and voice).
    ``spare``: the key of the lead's job not to stop, the turn whose own project_downgrade this is (app/project/project_tools.py)."""
    said = turn_back(ctx, record)
    if said:
        return said
    state, pid = Path(ctx.state_dir), str(record["id"])
    now = projects.read_record(state, pid) or record
    name = words(now.get("name"), 30) or "专项"
    chat, lead = str(now.get("chat_id") or ""), str(now.get("lead_topic_id") or "")
    # The lead's questions to the owner are put away with the end (app/project/project_end.py), its cards redrawn by this click's
    # Harness, the lead's: ``host`` is its task controls, ``ctx`` the lead's context (the card's, or project_downgrade's).
    paint = {"app": host, "ctx": ctx} if getattr(host, "questions", None) is not None and ctx.topic_id == lead else {}
    log = getattr(getattr(host, "runtime", None), "log", None)
    project_end.put_away(state, now, spare=spare, log=log, **paint)
    stopped = stop_lead(host, ctx, lead, chat, pid, spare)
    origin = now.get("origin") if isinstance(now.get("origin"), dict) else {}
    topics = [topic for topic in dict.fromkeys([origin.get("topic_id"), *(now.get("threads") or ())])
              if isinstance(topic, str) and topic]
    plain = [topic for topic in topics if release(state, topic, pid)]
    back = origin.get("topic_id") or next(iter(topics), "")
    if back:
        messages = {str((now.get("card") or {}).get("message_id") or "")}
        for path in drecords.live_paths(state):
            saved = read_object(path)
            if saved.get("project_id") == pid:
                messages.add(str(saved.get("card_message_id") or ""))
        card = str((now.get("card") or {}).get("message_id") or "")
        for message in sorted(messages - {""}):
            if message == card:
                move_topic_message(state, back, chat, message)  # Its clicks too: the upgrade made the card the lead's.
            route_message(state, chat, message, back, holder=back)
    label = topic_label(state, back) if back else ""
    return (f"已把专项「{name}」降回普通话题：已请负责人的 {stopped} 个任务停下，{len(plain)} 个话题变回普通话题"
            + (f"；之后引用这张卡回复，会回到 {label or '原话题'}" if back else "；它没有话题，引用这张卡回复也没有话题可回") + "。")


def release(state, topic, pid) -> bool:
    """``topic`` is an ordinary topic again (its ``project`` field of project ``pid`` is gone); whether it is one now. A topic of
    another project, or whose topic.json is gone, is left as it is."""
    found = projects.topic_project(state, topic)
    if found is None:
        return True
    if found.id != pid:
        return False
    try:
        with topic_lock(topic_ctx(state, topic)):
            clear_topic_project(state, topic)
    except OSError:
        return False
    return True


STOP_ALIAS = "project-stop-"  # The Bridge's own message a forwarded stop of a project's task names: an alias of its topic.


def stop_task(host, ctx, topic, chat, job, event_id, by="project") -> None:
    """Ask ``job`` of ``topic`` to stop as a click on its card's 停止 does; ``by`` says who (core/jobs.py STOP_SOURCES),
    RECALLED: the owner recalled the message the task came from (app/steer/source_watch.py), so its card says that instead of
    a click. A job in a live task runner is stopped there, by
    that click forwarded to the runner (app/runner_ipc.py forward_card_action, as app/butler/butler_tracks.py and app/proxy/proxy.py
    stop_job do): the runner owns the job, and a stop set only in this Bridge's copy of it reaches nobody (the
    threads' commands would run on to their end). The click names an alias of the topic's own (``STOP_ALIAS``),
    so the runner routes it to that topic whatever card the job has (a lead's quiet turn has none). Any other job (queued,
    or in this Bridge) is stopped here."""
    from covey.app import runner_ipc
    from covey.core.jobs import JOB_STOP_ACTION_KIND

    target = dataclasses.replace(ctx, topic_id=topic)
    message = STOP_ALIAS + str(topic)
    move_topic_message(ctx.state_dir, topic, chat, message)
    action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(job.job_id), "message_id": job.message_id, "by": by}
    click = {"chat_id": chat, "message_id": message, "event_id": event_id,
             "operator_id": host.runtime.owner_open_id or "", "action_value": action}
    if runner_ipc.forward_card_action(host.runtime, target, click, action):
        host.runtime.log(f"project stop job=#{job.job_id} sent to its task runner")
        return
    host.cancel_reply_job_from_card(target, action, chat, event_id)


def stop_tasks(host, ctx, topics, chat, event_id, by="project") -> int:
    """Stop the tasks of ``topics`` that are queued or running (``stop_task``, the event id of each is ``event_id`` and its
    job number, ``by`` who stopped them: core/jobs.py STOP_SOURCES); how many."""
    stopped = 0
    for topic in topics:
        for job in host.runtime.jobs.open_in_topic(topic, chat):
            stop_task(host, ctx, topic, chat, job, f"{event_id}-{job.job_id}", by)
            stopped += 1
    return stopped


def stop_lead(host, ctx, lead, chat, pid, spare="") -> int:
    """Stop the lead's tasks that are queued or running (as a stop on a task's own card does, ``stop_task``), but the job of
    key ``spare``; how many."""
    stopped = 0
    for job in host.runtime.jobs.open_in_topic(lead, chat):
        if spare and job_key(job.message_id, job.job_id) == spare:
            continue
        stop_task(host, ctx, lead, chat, job, f"project-downgrade-{pid}-{job.job_id}")
        stopped += 1
    return stopped


def click(ctx, event):
    """(the click's value, the project's record) of a click on a project card: the value's topic must be the one the click
    routed to (the lead's), and the project one that is there, in this chat."""
    from covey.app.card_actions import action_value

    raw = action_value(event)
    if raw.get("topic_id") != ctx.topic_id:
        raise ValueError("操作不属于当前话题")
    record = projects.read_record(ctx.state_dir, str(raw.get("project_id") or ""))
    chat = str(event.get("chat_id") or "")
    if not record or record.get("lead_topic_id") != ctx.topic_id or (chat and record.get("chat_id") != chat):
        raise ValueError("这个专项已经不在了")
    return raw, record


def say(host, ctx, event, text, name) -> bool:
    """``text`` in the topic's thread, once the click is acknowledged (in the topic's follow-ups, after the work queued
    before it); keyed by the click's event and ``name``. True: the click is claimed."""
    event_id = str(event.get("event_id") or event.get("message_id") or "")
    after_ack(lambda: host.messenger.reply(ctx, str(event.get("chat_id") or ""), text, host.voice.key(name, event_id),
                                           voice=host.voice))
    return True


def stopped_project(host, ctx, event, record, name, key) -> bool:
    """After a click that put the project ``record`` (named ``name``) 停住: the tasks of its lead and its threads that are
    queued or running asked to stop (``stop_tasks``) and how many said (``key`` the reply's), both once it is acknowledged:
    a stop for each task, forwarded to its task runner or written on its card, took the click N times as long."""
    chat, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id"))
    topics = [record["lead_topic_id"], *(record.get("threads") or ())]

    def stop():
        stopped = stop_tasks(host, ctx, topics, chat, event_id)
        say(host, ctx, event, f"已停止专项「{name}」，{stopped} 个任务正在停（在跑的命令可能要过一会儿才停）。要接着做，引用这张卡说一句。",
            key)
    after_ack(stop)
    return True


def steer_job(host, ctx, event) -> str:
    """补充: the job of the lead's that the supplement goes to (its running turn), '' when the lead has none."""
    from covey.app.project.dispatch_cards import click_job

    raw, record = click(ctx, event)
    return click_job(host.runtime, ctx.state_dir, ctx.topic_id, str(event.get("chat_id") or ""))


def stop_project(host, ctx, event) -> bool:
    """停止专项: the project is 停住 (``PAUSED``) and every task of its lead and its threads that is queued or running is
    stopped, as a stop on its own card would. A project that is not on says so."""
    raw, record = click(ctx, event)
    name = words(record.get("name"), 30) or "专项"
    def idle():
        return say(host, ctx, event, f"专项「{name}」已经是{'做完' if record.get('state') == projects.DONE else '停住'}的，没有要停的。",
                   "project-stop-idle")
    if record.get("state") != projects.ACTIVE:
        return idle()
    try:
        projects.set_state(ctx.state_dir, record["id"], projects.PAUSED, projects.OWNER_STOP)
    except ValueError:  # Another click or the lead moved it first.
        return idle()
    return stopped_project(host, ctx, event, record, name, "project-stop")


def stop_lead_turn(host, ctx, event) -> bool:
    """停这一轮 on a 专项卡: the lead's turn that runs now stops, as a stop on its own card would (``stop_task``, the owner's
    stop); the project stays on and its threads go on. A lead with no turn running says so."""
    raw, record = click(ctx, event)
    chat, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id"))

    def stop():
        running = [job for job in host.runtime.jobs.open_in_topic(ctx.topic_id, chat) if job.execution_started]
        for job in running:
            stop_task(host, ctx, ctx.topic_id, chat, job, f"{event_id}-{job.job_id}")
        say(host, ctx, event, "已请负责人这一轮停下；专项和成员话题照常，有新回执时负责人照常接着看。" if running
            else "负责人现在没有在做的一轮，没有要停的。", "project-stop-turn")
    after_ack(stop)
    return True


ASK_REFUSED = {"none": "专项「{name}」当前未处于待决定的暂停状态。", "answered": "专项「{name}」此次暂停已处理。",
               "stale": "该暂停确认卡已过期。",
               "moved": "专项「{name}」状态已变更，无需处理。"}


def ask_choice(host, ctx, event) -> bool:
    """继续, 收尾 or 停 on the pause card (COVEY_PROJECT_ASK=1): the choice is kept in the record under its lock first
    (``project_loop.answer_pause``; ``ProjectCards`` then writes the card as one line and the project card follows the state).
    继续 and 收尾 leave the lead a receipt that wakes it; 停 stops the tasks of the lead and the member topics as 停止专项 does."""
    raw, record = click(ctx, event)
    choice = next((name for name, kind in ASK_KINDS.items() if kind == raw.get("kind")), "")
    if not choice:
        raise ValueError("不认识的按钮")
    pid, name = str(record["id"]), words(record.get("name"), 30) or "专项"
    outcome = project_loop.answer_pause(ctx.state_dir, pid, choice, str(event.get("message_id") or ""))
    if outcome != "ok":
        return say(host, ctx, event, ASK_REFUSED[outcome].format(name=name), "project-ask-" + outcome)
    ask = (projects.read_record(ctx.state_dir, pid) or {}).get("pause_ask") or {}
    if choice != "stop":
        project_loop.pause_receipt(ctx.state_dir, pid, choice, ask)
        return True
    return stopped_project(host, ctx, event, record, name, "project-ask-stop")


def downgrade_project(host, ctx, event) -> bool:
    """不要专项 on a 专项卡: the record turned back in the click (``turn_back``), the rest of ``downgrade`` (the lead's questions
    put away, its tasks stopped, the threads plain again, the messages moved back) and the line said once it is acknowledged."""
    raw, record = click(ctx, event)
    said = turn_back(ctx, record)
    if said:
        return say(host, ctx, event, said, "project-down")
    after_ack(lambda: say(host, ctx, event, downgrade(host, ctx, record), "project-down"))
    return True


def delete_library(host, ctx, event) -> bool:
    """删 on a row of 资料库: an entry of the index (and its copy in library/) or, for a file the index does not name, the file
    (a plain name inside library/, nothing else)."""
    raw, record = click(ctx, event)
    name = str(raw.get("name") or "")
    if name and project_library.delete(ctx.state_dir, record["id"], name):
        return say(host, ctx, event, "已从资料库删掉这一条。", "project-lib-del")
    path = projects.folder(ctx.state_dir) / record["id"] / "library" / name
    if not name or "/" in name or name.startswith(".") or not path.is_file() or path.is_symlink():
        return say(host, ctx, event, "这份资料已经不在了。", "project-lib-gone")
    path.unlink()
    return say(host, ctx, event, f"已删掉资料「{words(name, 40)}」。", "project-lib-del")
