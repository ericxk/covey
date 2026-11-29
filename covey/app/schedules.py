"""周期任务 at the Bridge (COVEY_SCHEDULES, on unless 0; docs/usage.md 周期任务): at each time of a schedule's rule the Bridge
starts one turn of the butler or of an ordinary topic with what the schedule says to do. The record and the rule are
core/schedules.py's. Off: no thread, no tool listed, nothing read or written, the page draws no entry.

- Due (the ``schedules`` thread, every TICK seconds): a schedule on whose ``next_at`` has come. The time it runs for is the
  last of its rule so far: the times before it since ``next_at`` (the Bridge was down) are missed, counted in the run
  (``missed``), not run; the one it runs for is ``late`` when it is more than LATE seconds ago.
- Skipped (``unfinished``): the turn the schedule queued last has not ended (queued, running, waiting for the owner's
  answer): this time is not run, its run says why, the next one is as the rule says.
- Who (``target`` read when the time comes): ``butler`` is the butler of the schedule's chat as it is then (core/butler.py
  butler_topic_id; app/butler.py Butler.app_for and keep_topic pick its Harness and session), so a new session, another
  Harness or its compaction changes nothing. A topic is to be an ordinary one still (app/revisits.py ordinary: not the
  butler's family, not a project's, not 代答's): one that is not is turned off with why (``paused_why``). A topic that has a
  turn of its own queued, running or waiting for the owner holds the time until it is free (``held``); still held when the
  next time comes, the one held is skipped with why.
- Queued (``fire``): under the record's lock first, ``current`` (the time, the message, when) and the next ``next_at``; then,
  outside it, for the butler a line from the bot at the top level of the chat (``SHOWN``) and the butler's turn on it (as
  app/butler_asks.py queue_turn hands a topic's request to it), for a topic a turn of it (as app/revisits.py queues a
  revisit). The turn source is ``schedule`` (core/turn_source.py): not the owner's words now. A line that was not sent or a
  turn that was not queued makes the run FAILED with why, and nothing is sent again (rule 1).
- Set (``save``, ``remove``): the web page's ``schedule_save`` and ``schedule_remove`` (app/web_ops.py) and the butler's
  ``schedule_set`` (``TOOLS``) change records through the same two; ``view`` is the page's ``schedules`` item.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.app.butler_env import arg_text, reply
from covey.app.revisits import ordinary
from covey.core import butler, turn_source
from covey.core import schedules as records
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, topic_job_records
from covey.core.loops import every
from covey.core.statuses import NOT_ENDED
from covey.core.text import cut
from covey.core.topics import label_title, load_topic, remember_topic_message

TICK = 30
START_WAIT = 25  # After the Bridge starts: its own recovery of interrupted turns goes first.
LATE = 300  # A run more than this many seconds after its time is a catch-up (补跑): the Bridge was down then.
LOST = 120  # Seconds a queued turn may have no job record before the run counts as lost (not to wait for).
RUNS_SHOWN = 10
BUTLER_LABEL = "管家"
# The line the bot sends at the top level for a schedule of the butler's: the owner sees it, the butler's turn is on it.
SHOWN = "⏰ 周期任务「{title}」到点了（{rule}），交给管家：{prompt}"
SHOWN_TOPIC = "⏰ 周期任务「{title}」到点了（{rule}）：{prompt}"  # A topic's turn's line on its card and in its history.
SHOWN_CHARS = 120
# What the turn reads: its words (the schedule's prompt, with the background the owner wrote in), how it started.
WAKE = ("[Bridge 周期任务] 到了主人设的周期任务「{title}」（{rule}）的时间。这一轮是 Bridge 按时发起的，不是主人刚说的话，"
        "主人这会儿不一定在看。{late}\n要做的事（主人设这个周期任务时写下的，背景都在里面；之前的对话可能看不到）：\n{prompt}")
LATE_NOTE = "本该 {at} 跑，Covey 那时停着，这是补的一次{missed}。"
MISSED_NOTE = "；之前还错过 {n} 次，没有补"
BUTLER_OFF = "管家没开，或它的 Harness 用不了"


def word_at(at, now=None) -> str:
    return records.when(at, now)


# -- what became of a run --------------------------------------------------------------------------------------------------

def job_of(state, message):
    return find_job_record(Path(state), str(message)) if message else None


def unfinished(state, record, now) -> str:
    """Why the turn the schedule queued last has not ended ('' when it has, or there is none): it is queued, running or
    waits for the owner's answer; queued less than LOST seconds ago with no job record yet counts as queued."""
    current = record.get("current") or {}
    message = str(current.get("message") or "")
    if not message:
        return ""
    job = job_of(state, message)
    at = word_at(float(current.get("occurrence") or current.get("fired_at") or now), now)
    if job is None:
        return f"上一次（{at}）还没开始" if now - float(current.get("fired_at") or 0) < LOST else ""
    status = str(job.get("status") or "")
    if status not in NOT_ENDED:
        return ""
    return f"上一次（{at}）{'在等你回答' if status == 'waiting_user' else '还没跑完'}"


def run_view(state, entry, now) -> dict:
    """One run as the page reads it: {at, fired_at, state, why, late, missed, topic_key}; the state of a fired one from its
    job: queued, running (its why says when it waits for the owner), done, failed, stopped."""
    state_, why = str(entry.get("state") or ""), str(entry.get("why") or "")
    if state_ == records.FIRED:
        job = job_of(state, entry.get("message"))
        status = str((job or {}).get("status") or "")
        if job is None:
            state_ = "queued" if now - float(entry.get("fired_at") or 0) < LOST else records.FAILED
            why = why if state_ == "queued" else "没有排上"
        elif status in ("queued", "waiting_workspace"):
            state_ = "queued"
        elif status in ("running", "cancel_requested"):
            state_ = "running"
        elif status == "waiting_user":
            state_, why = "running", "在等你回答"
        elif status in ("done", "continued"):
            state_ = "done"
        elif status == "cancelled":
            state_ = "stopped"
        else:
            state_, why = records.FAILED, why or "没做成"
    return {"at": entry.get("at"), "fired_at": entry.get("fired_at"), "state": state_, "why": why,
            "late": bool(entry.get("late")), "missed": int(entry.get("missed") or 0),
            "topic_key": str(entry.get("topic_id") or "")}


def target_label(state, record) -> tuple:
    """(key, label, gone) of a schedule's target: the butler, or a topic as "T12 标题" (gone: not an ordinary topic now)."""
    target = record.get("target") or {}
    if target.get("kind") == records.BUTLER:
        return records.BUTLER, BUTLER_LABEL, False
    topic = str(target.get("topic_id") or "")
    label, title = label_title(state, topic, "（话题未知）")
    return topic, " ".join(part for part in (label, title) if part), not ordinary(state, topic, str(record.get("chat_id") or ""))


def item(state, record, now) -> dict:
    """One schedule as the page reads it (docs/web.md 周期任务, data contract v48)."""
    key, label, gone = target_label(state, record)
    rule = record.get("rule") or {}
    return {"id": record["id"], "title": str(record.get("title") or ""), "prompt": str(record.get("prompt") or ""),
            "target": {"key": key, "label": label, "gone": gone}, "rule": rule, "rule_text": records.text(rule),
            "enabled": bool(record.get("enabled")), "paused_why": str(record.get("paused_why") or ""),
            "next_at": record.get("next_at") if record.get("enabled") else None,
            "running": bool(unfinished(state, record, now)), "created_at": record.get("created_at"),
            "updated_at": record.get("updated_at"), "created_by": str(record.get("created_by") or ""),
            "runs": [run_view(state, entry, now) for entry in (record.get("runs") or [])[:RUNS_SHOWN]]}


def view(state, chat, now) -> dict:
    """The page's ``schedules`` item: {on, limits, items}; {on: false} with the switch off. Who a schedule may be for the page
    reads of its own snapshot (the butler, the ordinary topics); ``save`` checks it."""
    if not records.enabled():
        return {"on": False}
    return {"on": True, "limits": {"title": records.TITLE_CHARS, "prompt": records.PROMPT_CHARS, "count": records.COUNT,
                                   "hours_max": records.HOURS_MAX},
            "items": [item(state, record, now) for record in records.records(state, chat)]}


# -- set, changed, removed ------------------------------------------------------------------------------------------------

def checked_target(state, chat, raw):
    """The target record of ``raw`` for a schedule of ``chat``; ValueError when it may not be one."""
    target = records.target_of(raw)
    if isinstance(target, str):
        raise ValueError(target)
    if target["kind"] == records.BUTLER:
        if not butler.enabled():
            raise ValueError("管家没开，周期任务只能交给话题")
        return target
    topic = target["topic_id"]
    try:
        data = load_topic(Path(state), topic)
    except (OSError, ValueError):
        data = {}
    if data.get("chat_id") != chat:
        raise ValueError("这个话题不认识，或不在你的私聊里")
    if not ordinary(state, topic, chat):
        raise ValueError("这个话题不能设周期任务（专项的话题、管家和负责人、代答的话题都不行），交给管家或普通话题")
    return target


def save(state, chat, payload, *, by, now=None) -> str:
    """A schedule set (no ``id``) or changed (its ``id``, only the fields ``payload`` has) for ``chat``: what to tell the
    owner. ValueError, nothing written, when it may not be."""
    if not records.enabled():
        raise ValueError("周期任务没开（COVEY_SCHEDULES=0）")
    now = time.time() if now is None else now
    known = {"id", "title", "prompt", "target", "rule", "enabled"}
    if not isinstance(payload, dict) or set(payload) - known:
        raise ValueError("只认 id、title、prompt、target、rule、enabled")
    fields = {}
    if "title" in payload:
        title = " ".join(str(payload.get("title") or "").split())[:records.TITLE_CHARS]
        if not title:
            raise ValueError("要有标题")
        fields["title"] = title
    if "prompt" in payload:
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("要写要做的事")
        if len(prompt) > records.PROMPT_CHARS:
            raise ValueError(f"要做的事最多 {records.PROMPT_CHARS} 字")
        fields["prompt"] = prompt
    if "target" in payload:
        fields["target"] = checked_target(state, chat, payload.get("target"))
    if "rule" in payload:
        rule = records.rule_of(payload.get("rule"))
        if isinstance(rule, str):
            raise ValueError(rule)
        fields["rule"] = rule
    if "enabled" in payload:
        if not isinstance(payload.get("enabled"), bool):
            raise ValueError("enabled 是 true 或 false")
        fields["enabled"] = payload["enabled"]
    schedule_id = payload.get("id")
    if schedule_id in (None, ""):
        missing = [name for name, word in (("title", "标题"), ("prompt", "要做的事"), ("target", "交给谁"), ("rule", "什么时候"))
                   if name not in fields]
        if missing:
            raise ValueError("新建要写" + "、".join(dict((("title", "标题"), ("prompt", "要做的事"), ("target", "交给谁"),
                                                          ("rule", "什么时候")))[name] for name in missing))
        if len(records.records(state, chat)) >= records.COUNT:
            raise ValueError(f"最多 {records.COUNT} 个周期任务，先删掉不用的")
        new = records.made(chat, fields["title"], fields["prompt"], fields["target"], fields["rule"], by=by, now=now,
                           enabled_=fields.get("enabled", True))
        written = records.change(state, new["id"], lambda data: data or new)
        if written is not new:
            raise ValueError("没建成，再试一次")  # The id was taken (one in four billion): nothing of the other is changed.
        return f"已建好：{records.text(new['rule'])}" + (f"，下一次 {word_at(new['next_at'], now)}" if new["enabled"] else "，先停着")
    if not isinstance(schedule_id, str) or not records.ID.fullmatch(schedule_id):
        raise ValueError("周期任务的 id 不对")
    if not fields:
        raise ValueError("没有要改的")
    gone, said = [], []

    def edit(data):
        if not data or data.get("chat_id") != chat:
            gone.append(True)
            return data or None
        data = {**data, **fields, "updated_at": now}
        if data.get("enabled"):
            data["paused_why"] = ""
            if "rule" in fields or "enabled" in fields or not data.get("next_at"):
                data["next_at"] = records.next_after(data["rule"], now)
            data.pop("held", None)
        else:
            data["next_at"] = None
            data.pop("held", None)
        said.append(data)
        return data
    records.change(state, schedule_id, edit)
    if gone:
        raise ValueError("找不到这个周期任务（可能已经删了）")
    data = said[0]
    if set(fields) == {"enabled"}:
        return f"已启用，下一次 {word_at(data['next_at'], now)}" if data["enabled"] else "已停用"
    return f"已保存：{records.text(data['rule'])}" + (f"，下一次 {word_at(data['next_at'], now)}" if data["enabled"] else "，停着")


def remove(state, chat, schedule_id) -> str:
    """A schedule of ``chat`` removed: what to tell the owner (done also when it is gone already)."""
    if not isinstance(schedule_id, str) or not records.ID.fullmatch(schedule_id):
        raise ValueError("周期任务的 id 不对")
    removed = []

    def edit(data):
        if data and data.get("chat_id") == chat:
            removed.append(data)
            return None
        return data or None
    records.change(state, schedule_id, edit)
    return f"已删除周期任务「{removed[0].get('title')}」" if removed else "这个周期任务已经没有了"


# -- the thread ------------------------------------------------------------------------------------------------------------

class Schedules:
    """The feature object (app/unified.py PARTS ``schedules``): its thread, none with the switch off. ``topics``: app/topics.py
    Topics; ``butler``: app/butler.py Butler (its app and topic.json when the time comes)."""
    name = "schedules"

    def __init__(self, runtime, topics, messenger, voice, butler_) -> None:
        self.runtime, self.topics, self.messenger, self.voice, self.butler = runtime, topics, messenger, voice, butler_

    def threads(self):
        return ((self.name, self.run),) if records.enabled() else ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> None:
        """One look at every schedule."""
        if not records.enabled():
            return
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        for record in records.records(state):
            try:
                self.look(state, record, now)
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                self.runtime.log(f"schedule failed id={record.get('id')}: {type(exc).__name__}")

    def look(self, state, record, now) -> None:
        if not record.get("enabled") or not record.get("next_at") or float(record["next_at"]) > now:
            return
        rule = record["rule"]
        due = records.latest(rule, now)
        start = float(record["next_at"])
        if due is None or due < start:
            due = start
        held = record.get("held") or {}
        if held and float(held.get("at") or 0) < due:
            # Still held when the next time came: the one held is skipped, the new one counts from after it.
            self.note(state, record, {"at": held["at"], "state": records.SKIPPED, "why": f"到下一次时还在等：{held.get('why')}"},
                      keep_held=False)
            start = float(held["at"]) + 1
        missed = records.between(rule, start, due) if due > start else 0
        why = unfinished(state, record, now)
        if why:
            self.skip(state, record, due, why + "，这一次跳过", missed, now)
            return
        target = record.get("target") or {}
        chat = str(record.get("chat_id") or "")
        if target.get("kind") == records.BUTLER:
            if not butler.enabled():
                self.skip(state, record, due, BUTLER_OFF + "，这一次跳过", missed, now)
                return
        else:
            topic = str(target.get("topic_id") or "")
            if not ordinary(state, topic, chat):
                self.pause(state, record, due, "话题不在了，或归进了专项、成了管家的话题")
                return
            busy = self.busy(state, topic, chat)
            if busy:
                if float(held.get("at") or 0) != due:
                    self.hold(state, record, due, busy)
                return
        self.fire(state, record, due, missed, now, waited=float(held.get("at") or 0) == due)

    def busy(self, state, topic, chat) -> str:
        """Why the topic cannot take the turn now ('' when it can): a turn of its own queued, running or waiting for the owner."""
        open_ = [job.get("status") for job in topic_job_records(state, topic, chat_id=chat) if job.get("status") in NOT_ENDED]
        if "waiting_user" in open_:
            return "话题在等你回答"
        if open_ or self.runtime.jobs.open_in_topic(topic, chat):
            return "话题上一轮还没做完"
        return ""

    # Each change below is made only to the record as this look read it (the same ``updated_at`` and ``next_at``): a change
    # of the owner's in between (a new rule, turned off, removed) wins and this look does nothing.
    def mine(self, record, data) -> bool:
        return bool(data) and data.get("updated_at") == record.get("updated_at") and data.get("next_at") == record.get("next_at")

    def note(self, state, record, entry, keep_held=True) -> None:
        def edit(data):
            if not self.mine(record, data):
                return data or None
            data = {**data, "runs": records.kept(data.get("runs"), entry)}
            if not keep_held:
                data.pop("held", None)
            record.pop("held", None)
            return data
        records.change(state, record["id"], edit)

    def skip(self, state, record, due, why, missed, now) -> None:
        entry = {"at": due, "fired_at": None, "state": records.SKIPPED, "why": why, "late": False, "missed": missed}
        self.advance(state, record, entry, now)
        self.runtime.log(f"schedule skipped id={record['id']}: {why}")

    def pause(self, state, record, due, why) -> None:
        def edit(data):
            if not self.mine(record, data):
                return data or None
            entry = {"at": due, "fired_at": None, "state": records.SKIPPED, "why": why + "，周期任务已停用"}
            return {**data, "enabled": False, "next_at": None, "paused_why": why,
                    "runs": records.kept(data.get("runs"), entry)}
        records.change(state, record["id"], edit)
        self.runtime.log(f"schedule paused id={record['id']}: {why}")

    def hold(self, state, record, due, why) -> None:
        def edit(data):
            return {**data, "held": {"at": due, "why": why}} if self.mine(record, data) else data or None
        records.change(state, record["id"], edit)

    def advance(self, state, record, entry, now, current=None) -> bool:
        """The run ``entry`` written and ``next_at`` moved past ``now`` (``current`` set when it is a turn): whether it was."""
        done = []

        def edit(data):
            if not self.mine(record, data):
                return data or None
            data = {**data, "next_at": records.next_after(data["rule"], now), "runs": records.kept(data.get("runs"), entry)}
            data.pop("held", None)
            if current is not None:
                data["current"] = current
            done.append(True)
            return data
        records.change(state, record["id"], edit)
        return bool(done)

    def fire(self, state, record, due, missed, now, waited=False) -> None:
        """The turn queued: its run and ``current`` marked first (rule 1), then the line sent and the turn queued outside the lock."""
        sid, target = record["id"], record.get("target") or {}
        to_butler = target.get("kind") == records.BUTLER
        chat = str(record.get("chat_id") or "")
        topic = butler.butler_topic_id(chat) if to_butler else str(target.get("topic_id") or "")
        late = now - due > LATE and not waited  # Held for a busy topic is not a catch-up.
        message = "" if to_butler else records.message_id(sid, due)
        entry = {"at": due, "fired_at": now, "state": records.FIRED, "why": "", "message": message, "topic_id": topic,
                 "late": late, "missed": missed}
        if not self.advance(state, record, entry, now, current={"occurrence": due, "message": message, "fired_at": now,
                                                                "topic_id": topic}):
            return
        rule = records.text(record["rule"])
        note = LATE_NOTE.format(at=word_at(due, now), missed=MISSED_NOTE.format(n=missed) if missed else "") if late else ""
        text = WAKE.format(title=record.get("title") or "", rule=rule, late=note, prompt=record.get("prompt") or "")
        shown = (SHOWN if to_butler else SHOWN_TOPIC).format(title=record.get("title") or "", rule=rule,
                                                            prompt=cut(record.get("prompt") or "", SHOWN_CHARS))
        source = turn_source.make(turn_source.SCHEDULE,
                                  asserted_by=turn_source.PARTY_BUTLER if record.get("created_by") == "butler"
                                  else turn_source.PARTY_OWNER, origin={"chat": chat, "topic": topic})
        try:
            if to_butler:
                queued, why = self.to_butler(state, record, chat, due, text, shown, source)
            else:
                queued, why = self.to_topic(state, record, topic, chat, message, text, shown, source)
        except Exception as exc:  # noqa: BLE001 - the run says it; nothing is sent again
            queued, why = "", f"排的时候出错：{type(exc).__name__}"
        self.settle(state, sid, due, queued, why)
        self.runtime.log(f"schedule {'queued' if queued else 'not queued'} id={sid} topic={topic[-8:]} due={int(due)}"
                         + (f" late missed={missed}" if late else "") + (f": {why}" if why else ""))

    def settle(self, state, sid, due, queued, why) -> None:
        """The run of ``due`` with the message its turn was queued on, or FAILED with ``why``."""
        def edit(data):
            runs = list(data.get("runs") or []) if data else []
            if not runs or runs[0].get("at") != due or runs[0].get("state") != records.FIRED:
                return data or None
            runs[0] = {**runs[0], "message": queued} if queued else {**runs[0], "state": records.FAILED, "why": why}
            current = data.get("current") or {}
            if current.get("occurrence") == due:
                current = {**current, "message": queued} if queued else {}
            return {**data, "runs": runs, "current": current}
        records.change(state, sid, edit)

    def to_topic(self, state, record, topic, chat, message, text, shown, source) -> tuple:
        """(message id, '') of the turn queued in ``topic``, as a revisit is; ('', why) when it was not. Its card and history
        say ``shown``; its model reads ``text``."""
        try:
            data = load_topic(state, topic)
        except (OSError, ValueError):
            return "", "话题读不到"
        app = self.topics.apps.get(data.get("harness_id") or "")
        if app is None:
            return "", "话题的 Harness 这里没开"
        remember_topic_message(state, topic, chat, message)
        ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if ctx.topic_id != topic:
            return "", "话题对不上"
        append_history(ctx.history_path, "user", shown, {"message_id": message})
        job = app.submission.enqueue_chat_job(ctx, shown, chat, message, prompt_content=text, source=source,
                                              title=str(record.get("title") or ""))
        return (message, "") if job is not None else ("", "话题没有接下这一轮")

    def to_butler(self, state, record, chat, due, text, shown, source) -> tuple:
        """(the bot's message id, '') of the butler's turn queued on a line the bot sent at the chat's top level; ('', why)
        when the butler is off, the line was not sent or the turn not queued. The butler's topic.json is kept as its
        settings say (``keep_topic``), so the turn runs on the butler's session as it is now. The line, the card and the
        history say ``shown`` (as app/butler_asks.py queue_turn has them); the model reads ``text``."""
        from covey.feishu.transport import last_failure

        base = self.topics.apps[self.topics.default].harness.context
        owner = self.runtime.owner_open_id or ""
        event = {"chat_id": chat, "chat_type": "p2p", "sender_id": owner, "sender_type": "user", "message_type": "text"}
        app = self.butler.app_for(base, event, True)
        if app is None:
            return "", BUTLER_OFF
        message = self.messenger.send_text(base.profile, chat, shown, self.voice.safe_key(f"schedule-{record['id']}-{int(due)}"))
        if not message:
            failure = last_failure()
            return "", "提醒消息" + ("可能已发出但没确认，没有再发" if failure is None or failure.ambiguous else "没发出去")
        app = self.topics.apps.get(self.butler.keep_topic(base, app, chat)) or app
        topic = butler.butler_topic_id(chat)
        remember_topic_message(state, topic, chat, message)
        target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if target.topic_id != topic:
            return "", "管家的话题对不上"
        append_history(target.history_path, "user", shown, {"message_id": message, "chat_id": chat})
        job = app.submission.enqueue_chat_job(target, shown, chat, message, prompt_content=text, sender_id=owner, source=source)
        return (str(getattr(job, "message_id", "") or message), "") if job is not None else ("", "管家没有接下这一轮")


# -- the butler's tools (core/butler_tool_specs.py SCHEDULE_TOOLS) --------------------------------------------------------

def schedules_list(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道主人的私聊。")
    if not records.enabled():
        return reply(False, "周期任务没开（COVEY_SCHEDULES=0）。")
    now, state = time.time(), Path(env.state_dir)
    found = records.records(state, chat)
    if not found:
        return reply(True, "还没有周期任务。", total=0)
    lines = []
    for record in found:
        shown = item(state, record, now)
        when = (f"下一次 {word_at(shown['next_at'], now)}" if shown["enabled"]
                else "停着" + (f"（{shown['paused_why']}）" if shown["paused_why"] else ""))
        last = shown["runs"][0] if shown["runs"] else None
        said = f" · 上一次 {word_at(last['at'], now)} {RUN_WORDS.get(last['state'], last['state'])}" \
               + (f"：{last['why']}" if last and last["why"] else "") if last else ""
        lines.append(f"{record['id']} · {shown['title']} · {shown['rule_text']} · 交给 {shown['target']['label']} · {when}{said}"
                     f"\n  要做的事：{cut(shown['prompt'], 160)}")
    return reply(True, "\n".join(lines), total=len(found))


RUN_WORDS = {"queued": "排上了", "running": "在跑", "done": "做完了", "failed": "没做成", "stopped": "已停止", "skipped": "跳过了"}


def schedule_set(env, request):
    """The butler's schedule_set: set, change, turn off or on, or remove (``remove``) one of the owner's schedules."""
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道主人的私聊。")
    args, state = request.args, Path(env.state_dir)
    schedule_id = arg_text(args.get("id"))
    try:
        if args.get("remove") is True:
            return reply(True, remove(state, chat, schedule_id) + "。回复里告诉主人。", id=schedule_id)
        payload = {} if not schedule_id else {"id": schedule_id}
        for name in ("title", "prompt"):
            if isinstance(args.get(name), str):
                payload[name] = args[name]
        if args.get("target") not in (None, ""):
            payload["target"] = tool_target(env, chat, args.get("target"))
        if args.get("every") not in (None, "") or args.get("at") not in (None, ""):
            before = (records.read(state, schedule_id).get("rule") or {}) if schedule_id else {}
            payload["rule"] = {"every": args.get("every") or before.get("every"), "at": args.get("at") or before.get("at"),
                               "days": args.get("days") if args.get("days") is not None else before.get("days"),
                               "hours": args.get("hours") if args.get("hours") is not None else before.get("hours")}
        if isinstance(args.get("enabled"), bool):
            payload["enabled"] = args["enabled"]
        said = save(state, chat, payload, by="butler")
    except ValueError as exc:
        return reply(False, str(exc))
    return reply(True, said + "。回复里告诉主人设好的规则和下一次时间，网页「周期任务」里能看和改。")


def tool_target(env, chat, raw) -> str:
    """The target a tool call names: 管家/butler, or a topic by its T number or id."""
    raw = str(raw or "").strip()
    if raw in (records.BUTLER, BUTLER_LABEL):
        return records.BUTLER
    from covey.app.butler_tools import resolve

    return resolve(env, chat, raw)[0]


TOOLS = {"schedules_list": schedules_list, "schedule_set": schedule_set}
