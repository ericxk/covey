"""分组和侧栏偏好的网页操作 (docs/web.md 数据约定 v112): the owner's groups of topics (分组, core/projects.py MODE_GROUP; not a 群, core/groups.py)
made, turned into a project with a lead and back, and dissolved, and the sidebar's preferences of every device
(core/sidebar_store.py).

- ``group_create``: a group of the owner's private chat, with the name and the topics the owner gives filed in it (as a move of each,
  app/project/project_members.py move_topic). No lead, no card, no turn, no model; 专项 off or not, the butler on or not.
- ``group_upgrade`` (开启负责人): the group becomes a project in place (its id, its topics and their topic.json stay), after
  the room for one more project is made (app/project/project_loop.py make_room; refused, the group stays as it was); then the
  lead, the card and, only with a goal or ``wake``, the start receipt that wakes the lead (app/project/projects.py
  GROUP_UPGRADE_STEPS): without them the lead waits for the owner's first words and nothing runs. A group that was a
  project takes up its lead again (``former_lead_topic_id``).
- ``group_downgrade`` (降为分组): the record becomes a group in the same place, then the lead's queued and running tasks
  stop, a retry it had waiting is dropped, its questions to the owner are put away (app/project/project_end.py), every
  receipt of its inbox is settled (those a turn of it took too: none wakes it when it is opened again) and its pause card,
  when one waits, is closed: its topics stay, their tasks go on, and they are ordinary topics again in Feishu at once
  (core/projects.py ``is_managed``). The lead's talk is kept sealed (``former_lead_topic_id``, core/butler.py LEAD_SEALED:
  nothing starts in it or shows it): ``group_upgrade`` takes it up again, whenever that is.
- ``group_dissolve``: a group alone (a project with a lead is turned into a group first, or finished): every topic of it an
  ordinary one again, none deleted, and the record cancelled as dissolved; one that could not be let go now (or whose
  topic.json cannot be read now) leaves the group there with it, the others out of it at once, to dissolve again.
- ``sidebar_prefs``: one change of the sidebar's preferences, by what the owner meant (core/sidebar_store.py OPS).

Every one is the owner's own (app/access.py is_owner). ``GroupOps`` is mixed into app/web/web_ops.py Ops, whose ``runtime``,
``env``, ``owned_project``, ``movable_topic``, ``topic``, ``look_again`` and touched lists it uses."""
from __future__ import annotations

import copy
import hashlib
import time

from covey.app import binding_switch
from covey.app.panels import bg_commands, revisits
from covey.app.project import lead_harness, project_clicks, project_end, project_lead, project_loop, project_members, triage as triage_flow
from covey.app.turns import auto_retry
from covey.core import avatars, desk_state, projects, sidebar_store
from covey.core.jobs import topic_job_records
from covey.core.text import cut
from covey.core.topics import load_topic

GROUP_TOPICS_MAX = 20  # Topics one group_create may file.
SORT_WORDS = {"status": "状态优先", "recent": "最近活动", "number_desc": "编号倒序", "number_asc": "编号正序"}


def group_id(op_id) -> str:
    """The id of the group the page's ``group_create`` of ``op_id`` makes: the same every time, so a repeat finds it."""
    return hashlib.sha256(f"group\0{op_id}".encode()).hexdigest()[:12]


class GroupOps:
    """The page's operations on groups and on the sidebar's preferences (mixed into app/web/web_ops.py Ops)."""

    def owner_only(self, what) -> None:
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError(f"只有机器人的使用者能{what}")

    def file_topics(self, state, chat, pid, keys) -> tuple[list, list, list]:
        """The topics ``keys`` moved into the group ``pid`` (``movable_topic`` first, each on its own): (moved, the groups and
        projects they came from, why each refused one was)."""
        moved, left, refused = [], [], []
        for topic in keys:
            try:
                self.movable_topic(state, chat, topic)
                changed, old_pid, _ = project_members.move_topic(state, topic, pid, by="owner", log=self.runtime.log)
            except ValueError as exc:
                refused.append(f"{topic[:6]}（{exc}）")
                continue
            if changed:
                moved.append(topic)
                left.append(old_pid)
        return moved, left, refused

    def group_create(self, state, chat, row, payload) -> str:
        self.owner_only("建分组")
        if chat != self.runtime.access.owner_space():
            raise ValueError("分组只在你的私聊里建")
        name = " ".join(payload["name"].split()) if isinstance(payload.get("name"), str) else ""
        if not name:
            raise ValueError("分组名字不能为空")
        if len(name) > projects.NAME_CHARS:
            raise ValueError(f"名字太长（最多 {projects.NAME_CHARS} 个字）")
        keys = payload.get("topic_keys", [])
        if not isinstance(keys, list) or len(keys) > GROUP_TOPICS_MAX or not all(isinstance(key, str) for key in keys):
            raise ValueError(f"一次最多放 {GROUP_TOPICS_MAX} 个话题进新分组")
        avatar = payload.get("avatar")
        if avatar is not None and (not isinstance(avatar, str) or avatar not in avatars.POOL):
            raise ValueError("这个头像不在候选里")
        op_id = str(row.get("op_id") or "")
        pid = group_id(op_id)
        made = projects.new_record(chat_id=chat, name=name, project_id=pid, origin={"kind": "group", "by": "owner"},
                                   mode=projects.MODE_GROUP)
        made["name_by"] = "owner"  # 整理专项 never renames a group (it does not see one either: core/projects.py records).
        record, wrote = projects.create(state, made)
        if not wrote and not projects.is_group(record):
            raise ValueError("这个编号已经是别的专项")
        if projects.state_of(record) != projects.ACTIVE:  # This op again, after the group it made was dissolved.
            raise ValueError(f"分组「{cut(record.get('name'), 30)}」已经解散了")
        if avatar:
            avatars.set_lead_name(state, chat, pid, avatar)
        moved, left, refused = self.file_topics(state, chat, pid, list(dict.fromkeys(keys)))
        self._note_projects(op_id, pid, *left)
        self.touch_topics(op_id, moved)
        self.look_again(state, moved)  # They follow the group's 托管 (the global one) now, not the project's they were in.
        said = f"已建分组「{cut(record.get('name'), 30)}」" + (f"，放进 {len(moved)} 个话题" if moved else "")
        return said + (f"；没放进的：{'；'.join(refused)}" if refused else "")

    def touch_topics(self, op_id, topics) -> None:
        """``topics`` built again with the ack (app/web/web_sync.py pop_touched_topics): their ``project_key`` moved."""
        if op_id and topics:
            with self._touched_lock:
                self._touched_topics[op_id] = [*self._touched_topics.get(op_id, []), *topics]

    def group_upgrade(self, state, chat, row, payload) -> str:
        if not projects.enabled():
            raise ValueError("专项功能没开，分组开不了负责人")
        record = self.owned_project(state, chat, row, "给分组开负责人")
        name, pid = cut(record.get("name"), 30) or "分组", str(record["id"])
        if not projects.is_group(record):
            raise ValueError(f"「{name}」已经有负责人了")
        if projects.state_of(record) != projects.ACTIVE:
            raise ValueError(f"分组「{name}」已经解散了")
        extra = set(payload) - {"goal", "wake", "lead", "delegate_members"}
        if extra:
            raise ValueError(f"group_upgrade 不认识 {sorted(extra)[0]}")
        goal, wake, lead = payload.get("goal", ""), payload.get("wake", False), payload.get("lead")
        delegate_members = payload.get("delegate_members", False)
        if not isinstance(goal, str) or len(goal) > projects.GOAL_CHARS:
            raise ValueError(f"目标要是 {projects.GOAL_CHARS} 字以内的文字")
        if not isinstance(wake, bool) or not isinstance(delegate_members, bool) or (lead is not None and not isinstance(lead, dict)):
            raise ValueError("开启负责人的参数不对")
        choice = lead_harness.wanted_of(lead)
        if lead is not None and not choice:  # As the page's server checks it: a lead given names its Harness.
            raise ValueError("开启负责人时选的 Harness 是空的")
        apps = self.env.topics.apps
        why = (lead_harness.refusal(apps, choice["harness"], model=choice["model"], state_dir=state) if choice
               else "" if any(binding_switch.runs_lead(app, state_dir=state) for app in apps.values())
               else "这台机器上没有能当负责人的 Harness（要能接 Bridge 工具）")
        if why:
            raise ValueError(why)
        room = project_loop.make_room(state, self.runtime.log)
        if not room.ok:
            raise ValueError(f"{room.words}；这次没开负责人，分组照旧")
        goal, now = goal.strip(), round(time.time(), 3)
        lead_id = str(record.get("former_lead_topic_id") or "") or projects.lead_topic_id(chat, pid)

        prev_snapshot: dict = {}

        def change(data):
            if not projects.is_group(data) or projects.state_of(data) != projects.ACTIVE:
                raise ValueError(f"分组「{name}」刚刚变了，没有开负责人：刷新后再看")
            prev_snapshot.clear()
            prev_snapshot.update({
                "mode": data.get("mode", projects.MODE_GROUP),
                "lead_topic_id": data.get("lead_topic_id", ""),
                "former_lead_topic_id": data.get("former_lead_topic_id", ""),
                "steps": copy.deepcopy(data.get("steps")),
                "upgraded_at": data.get("upgraded_at"),
                "origin": copy.deepcopy(data.get("origin")),
                "goal": data.get("goal"),
                "card": copy.deepcopy(data.get("card")),
            })
            origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
            card = data.get("card") if isinstance(data.get("card"), dict) else {}
            data.update(mode=projects.MODE_PROJECT, lead_topic_id=lead_id, former_lead_topic_id="", steps={}, upgraded_at=now,
                        origin={**origin, "kind": "group", "lead": choice or None, "wake": bool(goal or wake)})
            if goal:
                data["goal"] = goal
            if card.get("closed"):  # The line the card of the project it was became: the lead's card is a new one, sent
                # under a key of its own (app/project/project_cards.py created: the key holds the generation). A card sent
                # again before (``old``) is still told to point at the newest one (ProjectCards.retire_old).
                data["card"] = {"card_id": "", "message_id": "", "sequence": 0,
                                "generation": int(card.get("generation") or 0) + 1,
                                **({"old": card["old"]} if isinstance(card.get("old"), dict) else {})}
        turned = projects.update(state, pid, change)
        op_id = str(row.get("op_id") or "")
        members = [topic for topic in turned.get("threads") or () if isinstance(topic, str)]
        # Set member custody BEFORE waking the lead via advance() so the lead never reads stale custody;
        # if custody persistence fails, roll the project record back to MODE_GROUP cleanly.
        try:
            if delegate_members:
                desk_state.set_custody_batch(
                    state, members, desk_state.CUSTODY_DELEGATED, by="group_upgrade",
                    clear_unseen=True, clear_lead_unseen=lead_id, now=now,
                )
            else:
                desk_state.set_custody_batch(
                    state, members, desk_state.CUSTODY_OWNER, by="group_upgrade",
                    clear_lead_unseen=lead_id, now=now,
                )
        except Exception:
            def _restore_group(data):
                data["mode"] = prev_snapshot["mode"]
                data["lead_topic_id"] = prev_snapshot["lead_topic_id"]
                data["former_lead_topic_id"] = prev_snapshot["former_lead_topic_id"]
                for field in ("steps", "upgraded_at", "origin", "goal", "card"):
                    if prev_snapshot[field] is None:
                        data.pop(field, None)
                    else:
                        data[field] = prev_snapshot[field]
            try:
                projects.update(state, pid, _restore_group)
            except Exception:  # noqa: BLE001 - best-effort rollback
                pass
            raise
        if delegate_members:
            for member in members:
                revisits.drop(state, member, "group upgraded with delegate_members", self.runtime.log)
                bg_commands.drop_for_project(state, member, self.runtime.log)
        ready = self.env.projects.advance(pid)  # The lead, the card, the receipt; a step left undone goes on (Projects.resume).
        self._note_projects(op_id, pid)
        self.touch_topics(op_id, [lead_id, *members])  # The lead is the page's again, its topics a project's members.
        self.look_again(state, members)  # They follow the project's 托管 now.
        waits = "负责人在准备" if not ready else "负责人开始梳理" if goal or wake else "负责人已就绪，等你发第一句话"
        return f"分组「{name}」已开启负责人：{waits}"

    def group_downgrade(self, state, chat, row, payload) -> str:
        if not projects.enabled():
            raise ValueError("专项功能没开，没有负责人可停")
        record = self.owned_project(state, chat, row, "把专项降为分组")
        name, pid = cut(record.get("name"), 30) or "专项", str(record["id"])
        if projects.is_group(record):
            raise ValueError(f"「{name}」已经是普通分组")
        if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError(f"专项「{name}」已经{'做完' if record.get('state') == projects.DONE else '取消'}了，不用再降")
        lead = str(record.get("lead_topic_id") or "")
        delegated_members = [
            topic for topic in record.get("threads") or ()
            if isinstance(topic, str) and desk_state.effective_custody(state, topic) == desk_state.CUSTODY_DELEGATED
        ]
        try:  # The lead's app and context while it is still one (``topic`` finds a lead by its project).
            app, ctx = self.topic(state, chat, lead)
        except ValueError:
            app = ctx = None  # Its topic is gone: nothing of it runs, the record turns all the same.
        now = round(time.time(), 3)

        def change(data):
            if not projects.is_managed(data) or data.get("state") not in (projects.ACTIVE, projects.PAUSED):
                raise ValueError(f"专项「{name}」刚刚变了，没有降：刷新后再看")
            data.update(mode=projects.MODE_GROUP, former_lead_topic_id=data["lead_topic_id"], lead_topic_id="",
                        state=projects.ACTIVE, state_reason="", downgraded_at=now)
            ask = data.get("pause_ask")
            sent = ask.get("card") if isinstance(ask, dict) and isinstance(ask.get("card"), dict) else {}
            if not sent.get("message_id") or sent.get("closed"):  # One sent and open stays: app/project/project_cards.py
                data.pop("pause_ask", None)  # ``ask`` writes it as one line (the pause no longer stands), a group's too.
        turned = projects.update(state, pid, change)
        stopped = 0
        if app is not None:
            stopped = project_clicks.stop_tasks(app.controls, ctx, [lead], chat, f"group-downgrade-{pid}",
                                                by="project")
        if ctx is not None:  # A retry it had waiting runs no more (its tick would cancel it too: auto_retry.blocker).
            for job in topic_job_records(state, lead, chat_id=chat):
                if auto_retry.pending(job):
                    auto_retry.cancel(app, ctx, job, "sealed")
        project_end.put_away(state, turned, topics=self.env.topics, app=app, ctx=ctx, log=self.runtime.log)
        try:  # Read by no lead now: opened again, the lead begins from the owner's words, not from these.
            project_lead.settle_waiting(state, pid, "降为普通分组")
        except OSError as exc:
            self.runtime.log(f"group downgrade receipts not settled project={pid[:8]}: {type(exc).__name__}")
        op_id = str(row.get("op_id") or "")
        self._note_projects(op_id, pid)
        members = [topic for topic in turned.get("threads") or () if isinstance(topic, str)]
        if delegated_members:
            desk_state.set_custody_batch(
                state, delegated_members, desk_state.CUSTODY_OWNER, by="group_downgrade",
                open_desk=True, clear_lead_unseen=lead, now=now,
            )
        elif lead:
            desk_state.clear_unseen_mark(state, lead, now=now)
        for member in members:
            triage_flow.owner_spoke(self.env, member, chat)
        # Its topics are ordinary ones now. The lead is sealed (core/butler.py LEAD_SEALED): no item of the page's, none built.
        self.touch_topics(op_id, members)
        self.look_again(state, members)  # They follow the global 托管 now.
        return (f"「{name}」已降为普通分组：负责人停下了（{stopped} 个任务正在停），组里 {len(members)} 个话题照常；"
                "负责人的对话留着，以后点「开启负责人」可以接着用它")

    def group_dissolve(self, state, chat, row, payload) -> str:
        record = self.owned_project(state, chat, row, "解散分组")
        name, pid = cut(record.get("name"), 30) or "分组", str(record["id"])
        if not projects.is_group(record):
            raise ValueError(f"「{name}」是带负责人的专项，不能直接解散：先降为普通分组，或让负责人收尾")
        if record.get("state") != projects.ACTIVE:
            raise ValueError(f"分组「{name}」已经解散了")
        topics = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
        # Every topic an ordinary one first: a dissolve that stops half way leaves a group still there to dissolve again,
        # with the topics it let go out of its ``threads`` (on the page at once) and the others in it.
        freed = [topic for topic in topics if project_clicks.release(state, topic, pid)]
        held = []
        for topic in topics:
            try:  # Read as it is now: one that cannot be read now (a network disk's passing error) is not taken for let go.
                place = projects.project_in(load_topic(state, topic))
            except FileNotFoundError:
                continue  # Its topic.json is gone: in no group.
            except ValueError:
                continue  # Not JSON (files are replaced whole, so it stays so): in no group by any reading, as release says.
            except OSError as exc:
                self.runtime.log(f"group dissolve topic={topic[:12]} not read: {type(exc).__name__}")
                held.append(topic)
                continue
            if place is not None and place.id == pid:
                held.append(topic)
        if held:
            gone = [topic for topic in topics if topic not in held]
            for topic in gone:
                projects.remove_member(state, pid, topic)
            op_id = str(row.get("op_id") or "")
            self._note_projects(op_id, pid)
            self.touch_topics(op_id, gone)
            self.look_again(state, gone)
            raise ValueError(f"分组「{name}」有 {len(held)} 个话题这次没能移出（topic.json 暂时读写不了），分组先留着，稍后再点解散")
        now = round(time.time(), 3)

        def change(data):  # In project_end.end's write, the state already moved: ``dissolved`` tells a second dissolve.
            if not projects.is_group(data) or data.get("dissolved"):
                raise ValueError(f"分组「{name}」刚刚变了，没有解散：刷新后再看")
            data.update(threads=[], dissolved={"at": now, "topics": topics})
        # No questions to put away: a group has no lead (one it had as a project put its own away when it was turned).
        project_end.end(state, pid, projects.CANCELLED, projects.DISSOLVED, also=change, away=False)
        op_id = str(row.get("op_id") or "")
        self._note_projects(op_id, pid)
        self.touch_topics(op_id, freed)
        self.look_again(state, freed)  # They follow the global 托管 now.
        return f"已解散分组「{name}」：{len(freed)} 个话题回到独立话题，对话都在"

    def sidebar_prefs(self, state, chat, row, payload) -> str:
        self.owner_only("改侧栏的排序")
        change = sidebar_store.parse(payload)
        if not sidebar_store.apply(state, change)[1]:
            return "侧栏顺序没变"
        if change.op == "set_sort":
            return f"侧栏话题改按{SORT_WORDS[change.sort]}排"
        return "已清除手排顺序" if change.op == "clear_order" else "已记下手排顺序，换设备也一样"
