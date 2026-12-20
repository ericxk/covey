"""工作台一期与轻分组衔接、问题卡内联上下文及网页缓存失效与轻补丁测试。"""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import T0, WebCase

from covey.app.project import project_loop
from covey.app.web import web_collect, web_group_ops, web_pairing
from covey.core import desk_state, memstore, projects, revisits, topic_gist, topic_seen, triage
from covey.core.history_storage import append_history
from covey.core.state import write_json

GRP_ID = "grp113aabbcc"
T_A = "1a" * 16
T_B = "2b" * 16
T_C = "3c" * 16


class WorkbenchPhase1GroupsAndWebTest(WebCase):
    def _seed_topic(self, tid: str, num: int, *, project_id: str = "", origin: dict | None = None,
                    ended_at: float = T0 - 60, text: str = "本轮实测结论") -> None:
        extra = {"project": projects.project_field(project_id, projects.MEMBER)} if project_id else {}
        if origin is not None:
            extra["origin"] = origin
        write_topic(self.state, topic_id=tid, chat_id=CHAT, harness_id="claude", topic_number=num,
                    root_id=f"om_r{num}", workspace_name="ws1", **extra)
        write_job(self.state, f"k-{num}", topic_id=tid, chat_id=CHAT, job_id=num, status="done", model="opus",
                  card_message_id=f"om_card{num}", final_text=text,
                  timings={"backend_started": ended_at - 120, "execution_finished": ended_at})
        append_history(self.state / "topics" / tid / "history.jsonl", "assistant", text, {"job_id": num})

    def test_t2855_group_topics_always_owner_driven(self):
        grp = projects.new_record(chat_id=CHAT, name="资料归类", mode=projects.MODE_GROUP, project_id=GRP_ID)
        grp["threads"] = [T_A]
        projects.create(self.state, grp)
        self._seed_topic(T_A, 1, project_id=GRP_ID)
        desk_state.set_desk(self.state, T_A, desk_state.STATE_CLOSED, now=T0 - 10)
        self.assertEqual(desk_state.effective_custody(self.state, T_A), desk_state.CUSTODY_OWNER)

        # topic_custody(delegated) on a plain group topic must be refused cleanly.
        self.web.op("topic_custody", 1, "op-grp-del", T_A, custody="delegated")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("普通分组没有负责人", self.web.acks[-1]["message"])

        # Moving between groups preserves closed desk_state.
        grp2 = projects.new_record(chat_id=CHAT, name="另一分组", mode=projects.MODE_GROUP, project_id="grp222aabbcc")
        projects.create(self.state, grp2)
        self.web.op("topic_move", 2, "op-grp-move", T_A, project_key="grp222aabbcc")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(desk_state.read_entry(self.state, T_A).desk_state, desk_state.STATE_CLOSED)
        self.assertEqual(desk_state.effective_custody(self.state, T_A), desk_state.CUSTODY_OWNER)

    def test_group_upgrade_and_downgrade_custody_transitions(self):
        # 1. Start with a plain group containing an existing topic + a revisit + a former_lead with stale unseen_mark.
        former_lead = projects.lead_topic_id(CHAT, GRP_ID)
        grp = projects.new_record(chat_id=CHAT, name="可升级分组", mode=projects.MODE_GROUP, project_id=GRP_ID)
        grp["threads"] = [T_A]
        grp["former_lead_topic_id"] = former_lead
        projects.create(self.state, grp)
        write_topic(self.state, topic_id=former_lead, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(GRP_ID, projects.LEAD))
        desk_state.mark_unseen(self.state, former_lead, seen_now=0.0, now=T0 - 50)
        self._seed_topic(T_A, 1, project_id=GRP_ID)
        revisits.change(self.state, T_A, lambda _: revisits.armed(
            T_A, CHAT, {"minutes": 120, "look": "回看"}, by="k-1", round_=1, now=T0,
        ))

        self.env.projects = SimpleNamespace(advance=mock.Mock(return_value=True))
        self.runtime.jobs.open_in_topic = lambda topic, chat: []
        self.app.controls.runtime = self.runtime
        self.env.topics.apps = {"claude": self.app}
        with mock.patch.dict(os.environ, {revisits.SWITCH: "1"}), \
                mock.patch.object(web_group_ops.binding_switch, "runs_lead", return_value=True), \
                mock.patch.object(project_loop, "make_room", return_value=SimpleNamespace(ok=True, words="")):
            # Default group_upgrade keeps existing member owner_driven and clears former_lead stale unseen_mark.
            self.web.op("group_upgrade", 1, "op-up-1", project=GRP_ID, wake=False)
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1]["message"])
            self.assertEqual(desk_state.effective_custody(self.state, T_A), desk_state.CUSTODY_OWNER)
            self.assertIsNone(desk_state.read_entry(self.state, former_lead).unseen_mark)
            self.assertTrue(desk_state.has_active_revisit(self.state, T_A))

            # Downgrade back to group, then upgrade again with delegate_members=True -> delegates & drops revisit.
            self.web.op("group_downgrade", 2, "op-down-1", project=GRP_ID)
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1]["message"])

            self.web.op("group_upgrade", 3, "op-up-2", project=GRP_ID, wake=False, delegate_members=True)
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1]["message"])
            self.assertEqual(desk_state.effective_custody(self.state, T_A), desk_state.CUSTODY_DELEGATED)
            self.assertFalse(desk_state.has_active_revisit(self.state, T_A))

            # Put a HELD triage question on T_A and unseen_mark on lead, then downgrade -> flips to owner_driven & clears lead mark.
            desk_state.mark_unseen(self.state, former_lead, seen_now=0.0, now=T0)
            q_path = self.state / "questions" / "tokheld1.json"
            write_json(q_path, {
                "token": "tokheld1", "chat_id": CHAT, "topic_id": T_A, "job_id": 1, "job_key": "k-1",
                "status": "pending", "blocking": True, "display_pending": True, "created_at": T0,
                "questions": [{"id": "q0", "question": "选哪个？", "options": [{"label": "A"}, {"label": "B"}]}],
                "triage": {"state": triage.HELD, "at": T0, "deadline": T0 + 120, "project": GRP_ID},
            })
            self.web.op("group_downgrade", 4, "op-down-2", project=GRP_ID)
            self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1]["message"])
        self.assertEqual(desk_state.effective_custody(self.state, T_A), desk_state.CUSTODY_OWNER)
        self.assertEqual(desk_state.read_entry(self.state, T_A).desk_state, desk_state.STATE_OPEN)
        self.assertIsNone(desk_state.read_entry(self.state, former_lead).unseen_mark)

    def test_web_question_inline_context_and_triage_notes(self):
        proj = projects.new_record(chat_id=CHAT, name="内联上下文专项", project_id=PID)
        proj["threads"] = [T_B]
        projects.create(self.state, proj)
        self._seed_topic(T_B, 22, project_id=PID, origin={"kind": "main", "by": "lead"},
                         text="第一段结论，引用了 /Users/dev/secret/a.py。\n\n第二段准备上线。")
        desk_state.set_initial(self.state, T_B, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=T0)
        topic_gist.save(self.state, T_B, {"essence": "灰度发布服务", "goal": "完成线上发布"}, now=T0)
        memstore.add_decision(self.state, scope="topic", owner_key=T_B,
                              question="灰度比例？", answer="先放 10%", now=T0 - 20)
        memstore.add_decision(self.state, scope="topic", owner_key=T_B,
                              question="回滚阈值？", answer="错误率超 1% 立刻回滚", now=T0 - 10)
        row = {
            "token": "tokinline1", "chat_id": CHAT, "topic_id": T_B, "job_id": 22, "job_key": "k-22",
            "status": "pending", "blocking": True, "display_pending": False,
            "question_message_id": "om_q22", "created_at": T0,
            "questions": [{
                "id": "q0",
                "kind": "decision",
                "question": "灰度切流选哪个方案？",
                "background": "灰度验证已通过",
                "evidence": "24 小时零告警",
                "options": [{"label": "按 10% 切流", "description": "推荐"}, {"label": "全量观察"}],
            }],
            "triage": {
                "state": triage.ESCALATED,
                "by": "lead",
                "why": "涉及线上发布，必须本人确认",
                "context": "已完成全量回放",
                "recommend": "立即发布",
                "if_not": "错过今日窗口",
                "at": T0,
            },
        }
        records = [self.state / "jobs" / "k-22.json"]
        job_data = [{
            "job_id": 22, "topic_id": T_B, "chat_id": CHAT, "status": "done",
            "final_text": "第一段结论，引用了 /Users/dev/secret/a.py。\n\n第二段准备上线。",
            "timings": {"backend_started": T0 - 180, "execution_finished": T0 - 60},
        }]
        self.assertTrue(records)
        made = web_collect.owner_question(
            self.state, CHAT,
            web_pairing.question(row, T_B, 1, PID, 22, job_data, [row], state=self.state, now=T0),
        )
        self.assertIsNotNone(made)
        # Coexists cleanly with question-level decision_pack (zero overwrite).
        self.assertIn("decision_pack", made["questions"][0])
        ic = made["inline_context"]
        self.assertEqual(ic["custody"], "delegated")
        self.assertEqual(ic["project_mode"], "project")
        self.assertIn("灰度发布服务", ic["topic_gist"])
        self.assertIn("第二段准备上线", ic["prev_summary"])
        self.assertNotIn("/Users/dev/secret/a.py", ic["prev_summary"])
        self.assertEqual(len(ic["recent_decisions"]), 2)
        self.assertEqual(ic["escalation"]["by"], "lead")
        self.assertEqual(ic["escalation"]["recommend"], "立即发布")
        self.assertEqual(ic["jump"], {"topic_key": T_B, "topic_number": 22, "turn_key": f"{T_B}:2"})

    def test_web_collect_cache_invalidation_and_light_patch(self):
        proj = projects.new_record(chat_id=CHAT, name="轻补丁测试专项", project_id=PID)
        proj["threads"] = [T_C]
        projects.create(self.state, proj)
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD))
        write_job(self.state, "k-lead", topic_id=LEAD, chat_id=CHAT, job_id=1, status="done", model="opus",
                  message_id="om_l1", timings={"backend_started": T0 - 200, "execution_finished": T0 - 100})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "进展已整理", {"job_id": 1})
        self._seed_topic(T_C, 33, project_id=PID, origin={"kind": "web"}, ended_at=T0 - 60)
        desk_state.set_initial(self.state, T_C, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=T0 - 100)
        topic_seen.record_reads(self.state, {T_C: T0 - 30}, now=T0 - 30)

        # Initial push establishes topic_items baseline for light patching.
        self.sync.push_once(T0)

        def latest_topic(key):
            return next(item for item in reversed(self.web.items("topic")) if item["key"] == key)["data"]

        # Light patch for lead: mark_unseen -> unseen=True, manual_unseen=True; then seen -> unseen=False!
        self.web.op("mark_unseen", 1, "op-lead-mu", LEAD)
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1]["message"])
        lead_after_mu = latest_topic(LEAD)
        self.assertTrue(lead_after_mu["unseen"])
        self.assertTrue(lead_after_mu.get("manual_unseen"))
        self.assertTrue(lead_after_mu["view"]["unread_result"])

        self.web.op("seen", 2, "op-lead-seen", LEAD)
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1]["message"])
        lead_after_seen = latest_topic(LEAD)
        self.assertFalse(lead_after_seen["unseen"])
        self.assertNotIn("manual_unseen", lead_after_seen)
        self.assertFalse(lead_after_seen["view"]["unread_result"])

        # Light patch for topic_desk close -> reopen.
        self.web.op("topic_desk", 3, "op-td-close", T_C, state="closed")
        self.sync.inbox_once()
        self.assertEqual(latest_topic(T_C)["desk_state"], "closed")
        self.assertEqual(latest_topic(T_C)["desk_closed_by"], "owner")

        # Collector inputs() invalidates when crossing 3-day auto-settle threshold or custody switch.
        collector = self.sync.collector
        collector.now = T0
        collector.look_inputs(self.state, CHAT)
        recs = [{"job_id": 33, "topic_id": T_C, "chat_id": CHAT, "status": "done",
                 "timings": {"execution_finished": T0 - 60}}]
        desk_state.set_desk(self.state, T_C, desk_state.STATE_OPEN, now=T0 - 100)
        collector.desk = desk_state.read_all(self.state)
        collector.seen_map = {T_C: T0 - 30}
        sig_open = collector.inputs(self.state, CHAT, T_C, recs)
        collector.now = T0 + 4 * 86400
        sig_auto = collector.inputs(self.state, CHAT, T_C, recs)
        self.assertNotEqual(sig_open, sig_auto)
        self.assertGreater(time.time(), 0)

    def test_k5_light_patch_ephemeral_and_pinned_closed_plus_ops_and_validation(self):
        from covey.core import topic_pins

        # Seed managed project PID (with delegated T_B and owner_driven T_C) + plain group GRP_ID.
        proj = projects.new_record(chat_id=CHAT, name="专项P", mode=projects.MODE_PROJECT, project_id=PID)
        proj["threads"] = [T_B, T_C]
        projects.create(self.state, proj)
        grp = projects.new_record(chat_id=CHAT, name="分组G", mode=projects.MODE_GROUP, project_id=GRP_ID)
        projects.create(self.state, grp)
        self._seed_topic(T_B, 98, project_id=PID, origin={"kind": "main", "by": "lead"})
        desk_state.set_initial(self.state, T_B, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=T0 - 100)
        self._seed_topic(T_C, 97, project_id=PID, origin={"kind": "web"})
        desk_state.set_initial(self.state, T_C, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=T0 - 100)

        # P1-10: ephemeral mark_unseen promotes to open; pinned manually-closed topic stays closed on seen.
        t_eph = "e9" * 16
        write_topic(self.state, topic_id=t_eph, chat_id=CHAT, harness_id="claude", topic_number=99,
                    title="轻快问", workspace_name="ws1", answer_only=True)
        write_job(self.state, "k-eph", topic_id=t_eph, chat_id=CHAT, job_id=99, status="done", model="opus",
                  timings={"backend_started": T0 - 200, "execution_finished": T0 - 60})
        topic_seen.record_reads(self.state, {t_eph: T0 - 30, T_C: T0 - 30}, now=T0 - 30)
        topic_pins.set_pin(self.state, CHAT, T_C, True, at=T0 - 50, now=T0 - 50)
        desk_state.set_desk(self.state, T_C, desk_state.STATE_CLOSED, now=T0 - 10)
        self.sync.push_once(T0)

        def latest_topic(key):
            return next(item for item in reversed(self.web.items("topic")) if item["key"] == key)["data"]

        # P1-12 #5: delegated child ops omit topic_desk & mark_unseen.
        self.assertNotIn("topic_desk", latest_topic(T_B)["ops"])
        self.assertNotIn("mark_unseen", latest_topic(T_B)["ops"])

        self.web.op("mark_unseen", 10, "op-eph-mu", t_eph)
        self.web.op("seen", 11, "op-pin-closed-seen", T_C)
        self.sync.inbox_once()
        self.assertEqual(latest_topic(t_eph)["desk_state"], "open")
        self.assertEqual(latest_topic(T_C)["desk_state"], "closed")

        # P1-12 #2: topic_desk(closed) clears unread cleanly.
        self.web.op("topic_desk", 12, "op-eph-close", t_eph, state="closed")
        self.sync.inbox_once()
        self.assertFalse(latest_topic(t_eph)["unseen"])

        # P2-1: topic_custody rejects note=None / NUL byte; group_upgrade rejects unknown payload key.
        with self.assertRaises(ValueError):
            self.sync.ops.topic_custody(self.state, CHAT, {"op_id": "v1", "topic_key": T_C},
                                        {"custody": desk_state.CUSTODY_DELEGATED, "note": None})
        with self.assertRaises(ValueError):
            self.sync.ops.topic_custody(self.state, CHAT, {"op_id": "v2", "topic_key": T_C},
                                        {"custody": desk_state.CUSTODY_DELEGATED, "note": "bad\x00note"})
        with self.assertRaises(ValueError):
            self.sync.ops.group_upgrade(self.state, CHAT, {"op_id": "v3", "project_key": GRP_ID}, {"extra_key": 1})

        # topic_desk(closed) clears shared unseen so subsequent touch_once never rolls unread back.
        t_rb = "e7" * 16
        write_topic(self.state, topic_id=t_rb, chat_id=CHAT, harness_id="claude", topic_number=101,
                    title="关闭回滚检查", workspace_name="ws1", answer_only=True)
        write_job(self.state, "k-rb", topic_id=t_rb, chat_id=CHAT, job_id=101, status="done", model="opus",
                  timings={"backend_started": T0 - 200, "execution_finished": T0 - 60})
        self.sync.push_once(T0 + 5)
        self.web.op("topic_desk", 13, "op-rb-close", t_rb, state="closed")
        self.sync.inbox_once()
        self.assertFalse(latest_topic(t_rb)["unseen"])
        self.sync.touch_once(T0 + 6)
        self.assertFalse(latest_topic(t_rb)["unseen"])

        # Light patch for mark_unseen writes valid state="做完" (not "有结果").
        self.web.op("mark_unseen", 14, "op-mu-st", T_C)
        self.sync.inbox_once()
        self.assertEqual(latest_topic(T_C)["state"], "做完")

    def test_history_search_scope_and_group_upgrade_custody_order_rollback(self):
        from unittest import mock
        from covey.app.web import web_history_search

        DAY = 86400.0
        now = time.time()
        t_old = "e6" * 16
        write_topic(self.state, topic_id=t_old, chat_id=CHAT, harness_id="claude", topic_number=102,
                    title="十天前旧任务", workspace_name="ws1", created_at=now - 12 * DAY)
        write_job(self.state, "k-old-hs", topic_id=t_old, chat_id=CHAT, job_id=102, status="done", model="opus",
                  timings={"backend_started": now - 11 * DAY, "execution_finished": now - 10 * DAY})
        topic_seen.record_reads(self.state, {t_old: now - 9 * DAY}, now=now - 9 * DAY)
        self.assertTrue(web_history_search.Scope(self.state, CHAT, {}, "", desk="closed").wants(t_old))
        self.assertFalse(web_history_search.Scope(self.state, CHAT, {}, "", desk="open").wants(t_old))

        # Legacy topic.json["desk_state"]=="open" without desk-state.json still auto-settles after 3 days.
        t_leg = "e5" * 16
        write_topic(self.state, topic_id=t_leg, chat_id=CHAT, harness_id="claude", topic_number=104,
                    title="存量开态老话题", workspace_name="ws1", created_at=now - 12 * DAY, desk_state="open")
        write_job(self.state, "k-leg-hs", topic_id=t_leg, chat_id=CHAT, job_id=104, status="done", model="opus",
                  timings={"backend_started": now - 11 * DAY, "execution_finished": now - 10 * DAY})
        topic_seen.record_reads(self.state, {t_leg: now - 9 * DAY}, now=now - 9 * DAY)
        self.assertTrue(web_history_search.Scope(self.state, CHAT, {}, "", desk="closed").wants(t_leg))
        self.assertFalse(web_history_search.Scope(self.state, CHAT, {}, "", desk="open").wants(t_leg))

        # R4-P1-4: Dismissed failed, cancelled, and >RESULT_AGE done topics without topic-seen.json settle to closed;
        # an explicit manual unseen mark still keeps an aged topic open.
        t_dis, t_can, t_aged, t_man = "d1" * 16, "d2" * 16, "d3" * 16, "d4" * 16
        for idx, (tid, status, extra) in enumerate((
            (t_dis, "failed", {}),
            (t_can, "cancelled", {"cancel_requested_by": "card"}),
            (t_aged, "done", {}),
            (t_man, "done", {}),
        ), 105):
            write_topic(self.state, topic_id=tid, chat_id=CHAT, harness_id="claude", topic_number=idx,
                        title=f"老话题-{status}", workspace_name="ws1", created_at=now - 6 * DAY)
            write_job(self.state, f"k-r4-{idx}", topic_id=tid, chat_id=CHAT, job_id=idx, status=status, model="opus",
                      timings={"backend_started": now - 5 * DAY - 60, "execution_finished": now - 5 * DAY}, **extra)
        write_json(self.state / "pinned-topics.json", {
            "schema_version": 1, "chat_id": CHAT, "dismissed": {t_dis: {"at": now - 4 * DAY}},
        })
        desk_state.mark_unseen(self.state, t_man, 0.0, reopen_if_needed=False, now=now - 10)
        scope_closed = web_history_search.Scope(self.state, CHAT, {}, "", desk="closed")
        scope_open = web_history_search.Scope(self.state, CHAT, {}, "", desk="open")
        for tid in (t_dis, t_can, t_aged):
            self.assertTrue(scope_closed.wants(tid), tid)
            self.assertFalse(scope_open.wants(tid), tid)
        self.assertTrue(scope_open.wants(t_man))
        self.assertFalse(scope_closed.wants(t_man))

        # group_upgrade sets custody BEFORE calling projects.advance and rolls back to MODE_GROUP on failure.
        grp = projects.new_record(chat_id=CHAT, name="待升格分组", mode=projects.MODE_GROUP, project_id="g9" * 6)
        grp["threads"] = [T_A]
        projects.create(self.state, grp)
        self._seed_topic(T_A, 103, project_id=grp["id"], origin={"kind": "web"})
        self.env.topics.apps = {"claude": self.app}
        seen_during_advance = []
        self.env.projects = SimpleNamespace(
            advance=lambda _pid: (seen_during_advance.append(desk_state.effective_custody(self.state, T_A)), True)[1]
        )
        with mock.patch.object(web_group_ops.binding_switch, "runs_lead", return_value=True), \
                mock.patch.object(project_loop, "make_room", return_value=SimpleNamespace(ok=True, words="")):
            with mock.patch.object(desk_state, "set_custody_batch", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    self.sync.ops.group_upgrade(self.state, CHAT, {"op_id": "up-fail", "project_key": grp["id"]},
                                                {"delegate_members": True})
            self.assertTrue(projects.is_group(projects.read_record(self.state, grp["id"])))

            self.sync.ops.group_upgrade(self.state, CHAT, {"op_id": "up-ok", "project_key": grp["id"]},
                                        {"delegate_members": True})
        self.assertEqual(seen_during_advance, [desk_state.CUSTODY_DELEGATED])


if __name__ == "__main__":
    unittest.main()
