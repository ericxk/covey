"""工作台一期看板、网页与飞书统一未读与可见性口径测试。"""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import UNSET_OFF, enter_context
from support.records import state_dir, write_job, write_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import T0, WebCase

from covey.app.panels import digest, overview, pins
from covey.app.web import web_collect
from covey.cards.board import groups as board_card_groups
from covey.core import board_read, butler as core_butler, desk_state, projects
from covey.core.history_storage import append_history
from covey.core.state import DAY, write_json
from covey.core.topic_seen import read_seen

T_DEL = "a1" * 16
T_OWN = "b2" * 16
T_LOOSE = "c3" * 16
T_EPH = "d4" * 16
HOUR = 3600.0


class BoardProjectUnreadTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(state_dir(self))
        self.addCleanup(core_butler.configure_state, core_butler.configure_state(self.state))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {
            **env, **UNSET_OFF, projects.ENV: "1", "COVEY_PINNED_OVERVIEW": "1",
        }, clear=True))
        self.now = time.time()
        projects.create(self.state, {
            **projects.new_record(chat_id=CHAT, name="一期验证专项", project_id=PID),
            "threads": [T_DEL, T_OWN],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD))
        write_topic(self.state, topic_id=T_DEL, chat_id=CHAT, harness_id="claude", topic_number=10,
                    root_id="om_r10", project=projects.project_field(PID, projects.MEMBER),
                    origin={"kind": "main", "by": "lead"})
        desk_state.set_initial(self.state, T_DEL, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=self.now - 1000)
        write_topic(self.state, topic_id=T_OWN, chat_id=CHAT, harness_id="claude", topic_number=11,
                    root_id="om_r11", project=projects.project_field(PID, projects.MEMBER),
                    origin={"kind": "web"})
        desk_state.set_initial(self.state, T_OWN, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=self.now - 1000)
        write_topic(self.state, topic_id=T_LOOSE, chat_id=CHAT, harness_id="claude", topic_number=12,
                    root_id="om_r12")
        desk_state.set_initial(self.state, T_LOOSE, desk_state=desk_state.STATE_OPEN, now=self.now - 1000)
        write_topic(self.state, topic_id=T_EPH, chat_id=CHAT, harness_id="claude", topic_number=13,
                    root_id="om_r13", origin={"kind": "main", "requested_light": True})
        desk_state.set_initial(self.state, T_EPH, desk_state=desk_state.STATE_EPHEMERAL, now=self.now - 1000)
        long_ago = self.now - 30 * DAY
        write_json(self.state / pins.RECORD, {
            "schema_version": 1, "chat_id": CHAT, "since": long_ago, "keep_since": long_ago,
            "stopped_since": long_ago, "pins": [], "dismissed": {}, "results": {},
        })

    def _seen(self, mapping: dict[str, float]) -> None:
        write_json(self.state / "topic-seen.json", {**read_seen(self.state), **mapping})

    def test_delegated_child_done_never_lights_project_green_dot(self):
        # Delegated child completes and lead digests it silently (woken=True, no report=True note).
        write_job(self.state, "om_del-1", chat_id=CHAT, topic_id=T_DEL, job_id=1, status="done",
                  card_message_id="om_card1", harness_id="claude", final_text="子任务跑完",
                  timings={"backend_started": self.now - 300, "execution_finished": self.now - 200})
        write_job(self.state, f"{projects.WAKE_PREFIX}{PID}-2", chat_id=CHAT, topic_id=LEAD, job_id=2, status="done",
                  card_message_id="om_card2", harness_id="claude", final_text="已消化并继续下一步",
                  message_id=f"{projects.WAKE_PREFIX}{PID}-2",
                  timings={"backend_started": self.now - 180, "execution_finished": self.now - 120})
        self._seen({LEAD: self.now - HOUR})

        looked = pins.board_look(self.state, CHAT, self.now)
        self.assertNotIn(LEAD, looked.unseen)
        self.assertNotIn(T_DEL, looked.unseen)
        self.assertEqual(web_collect.unseen_keys(looked.unseen, projects.cells(self.state, CHAT)), set())

        reader = overview.Overview(None, None, None, {})
        reader.link = lambda state, topic, card: ""
        ov = reader.view(SimpleNamespace(state_dir=self.state), CHAT, self.now)
        self.assertEqual(ov["board"]["counts"]["result"], 0)

        dview = digest.collect(self.state, CHAT, self.now, self.now - HOUR, self.now, board=True)
        self.assertEqual([r["topic"] for r in dview["done"] if not r["seen"]], [])

    def test_four_lead_actions_light_project_unread(self):
        self._seen({LEAD: self.now - HOUR})

        # 1. Milestone report note lights lead unread with kind="report".
        projects.update(self.state, PID, lambda rec: rec.setdefault("notes", []).append({
            "id": "n1", "at": self.now - 300, "kind": "milestone", "report": True, "text": "阶段一接口全部实测通过",
        }))
        looked = pins.board_look(self.state, CHAT, self.now)
        self.assertIn(LEAD, looked.unseen)
        att = board_read.lead_attention(self.state, projects.read_record(self.state, PID), [])
        self.assertIsNotNone(att)
        self.assertEqual(att.kind, "report")

        # 2. Blocked report note supersedes earlier milestone with kind="blocked".
        projects.update(self.state, PID, lambda rec: rec["notes"].append({
            "id": "n2", "at": self.now - 200, "kind": "blocked", "report": True, "text": "缺少线上只读权限，卡住",
        }))
        att2 = board_read.lead_attention(self.state, projects.read_record(self.state, PID), [])
        self.assertEqual(att2.kind, "blocked")
        self.assertIn(LEAD, pins.board_look(self.state, CHAT, self.now).unseen)

        # 3. Direct owner-present lead reply lights lead unread with kind="reply".
        write_job(self.state, "om_lead-3", chat_id=CHAT, topic_id=LEAD, job_id=3, status="done",
                  card_message_id="om_card3", harness_id="claude", final_text="已按你的想法调整计划",
                  message_id="om_user_talk",
                  timings={"backend_started": self.now - 150, "execution_finished": self.now - 100})
        att3 = board_read.lead_attention(
            self.state, projects.read_record(self.state, PID),
            board_read.topic_job_records(self.state, LEAD, readonly=True, chat_id=CHAT),
        )
        self.assertEqual(att3.kind, "reply")
        self.assertIn(LEAD, pins.board_look(self.state, CHAT, self.now).unseen)

        # 4. Finish note lights lead unread with kind="finish".
        projects.update(self.state, PID, lambda rec: rec["notes"].append({
            "id": "n3", "at": self.now - 50, "kind": "finish", "report": True, "text": "专项全部交付，待验收",
        }))
        att4 = board_read.lead_attention(
            self.state, projects.read_record(self.state, PID),
            board_read.topic_job_records(self.state, LEAD, readonly=True, chat_id=CHAT),
        )
        self.assertEqual(att4.kind, "finish")
        self.assertIn(LEAD, pins.board_look(self.state, CHAT, self.now).unseen)

    def test_opening_project_page_never_clears_owner_driven_child_unread(self):
        # Both lead report and owner_driven child have unseen results.
        projects.update(self.state, PID, lambda rec: rec.setdefault("notes", []).append({
            "id": "n1", "at": self.now - 120, "kind": "milestone", "report": True, "text": "负责人新汇报",
        }))
        write_job(self.state, "om_own-5", chat_id=CHAT, topic_id=T_OWN, job_id=5, status="done",
                  card_message_id="om_card5", harness_id="claude", final_text="亲管子话题结论",
                  timings={"backend_started": self.now - 240, "execution_finished": self.now - 180})
        self._seen({LEAD: self.now - HOUR, T_OWN: self.now - HOUR})

        before = pins.board_look(self.state, CHAT, self.now).unseen
        self.assertEqual(set(before), {LEAD, T_OWN})

        # Owner opens project page -> mark_seen(LEAD) clears LEAD only, NEVER T_OWN.
        self.assertTrue(board_read.mark_seen(self.state, CHAT, LEAD, self.now))
        self.assertLess(read_seen(self.state).get(T_OWN, 0.0), self.now - 180)
        after = pins.board_look(self.state, CHAT, self.now).unseen
        self.assertEqual(set(after), {T_OWN})

    def test_feishu_board_overview_digest_exclude_delegated_children(self):
        # Delegated child running + ephemeral light done + owner_driven child done + loose open topic done.
        write_job(self.state, "om_del-r", chat_id=CHAT, topic_id=T_DEL, job_id=10, status="running",
                  card_message_id="om_card10", harness_id="claude",
                  timings={"backend_started": self.now - 60})
        write_job(self.state, "om_own-d", chat_id=CHAT, topic_id=T_OWN, job_id=11, status="done",
                  card_message_id="om_card11", harness_id="claude", final_text="亲管结论",
                  timings={"backend_started": self.now - 200, "execution_finished": self.now - 100})
        write_job(self.state, "om_loose-d", chat_id=CHAT, topic_id=T_LOOSE, job_id=12, status="done",
                  card_message_id="om_card12", harness_id="claude", final_text="独立结论",
                  timings={"backend_started": self.now - 220, "execution_finished": self.now - 110})
        write_job(self.state, "om_eph-d", chat_id=CHAT, topic_id=T_EPH, job_id=13, status="done",
                  card_message_id="om_card13", harness_id="claude", final_text="快问结论",
                  timings={"backend_started": self.now - 240, "execution_finished": self.now - 120})
        self._seen({T_EPH: self.now - 60})  # Read ephemeral light topic should not clutter flat routine list.

        reader = overview.Overview(None, None, None, {})
        reader.link = lambda state, topic, card: ""
        ov = reader.view(SimpleNamespace(state_dir=self.state), CHAT, self.now)
        self.assertNotIn(T_DEL, [r["topic"] for r in ov["running"]])
        self.assertNotIn(T_EPH, [r["topic"] for r in ov["board"]["result"]])
        result_ids = {r["topic"] for r in ov["board"]["result"]}
        self.assertTrue({T_OWN, T_LOOSE} <= result_ids)

        dview = digest.collect(self.state, CHAT, self.now, self.now - HOUR, self.now, board=True)
        self.assertNotIn(T_DEL, [r["topic"] for r in dview["running"]])
        self.assertNotIn(T_EPH, [r["topic"] for r in dview["done"]])
        done_ids = {r["topic"] for r in dview["done"]}
        self.assertTrue({T_OWN, T_LOOSE} <= done_ids)

        # In board card groups, delegated child is folded into project block while owner_driven stays on flat list.
        d = digest.Digest(SimpleNamespace(log=lambda _: None, access=SimpleNamespace(agent_groups=())), None, None)
        d.urls = lambda ctx, pairs: {}
        pview = d.projects_view(SimpleNamespace(state_dir=self.state), CHAT, dview)
        proj_entry = next(item for item in pview["projects"] if item["id"] == PID)
        self.assertIn(T_DEL, proj_entry["topics"])
        self.assertNotIn(T_OWN, proj_entry["topics"])
        grouped = board_card_groups({**dview, **pview})
        self.assertIn(T_OWN, [r["topic"] for r in grouped["result"]])


class LeadWebUnreadSyncTest(WebCase):
    def test_lead_report_lights_web_unseen_and_seen_preserves_owner_child(self):
        t_del, t_own = "e1" * 16, "e2" * 16
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "name": "网页未读同步专项", "goal": "验证", "state": projects.ACTIVE,
            "lead_topic_id": LEAD, "threads": [t_del, t_own],
            "notes": [{"id": "n1", "at": T0 - 30, "kind": "milestone", "report": True, "text": "里程碑完成"}],
        })
        write_job(self.state, "k-lead", topic_id=LEAD, chat_id=CHAT, job_id=1, status="done", model="opus",
                  message_id="om_l1", timings={"backend_started": T0 - 7200, "execution_finished": T0 - 7000})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "阶段汇报", {"job_id": 1})
        write_topic(self.state, topic_id=t_del, chat_id=CHAT, harness_id="claude", topic_number=41,
                    project=projects.project_field(PID, projects.MEMBER), origin={"kind": "main", "by": "lead"},
                    workspace_name="ws1")
        desk_state.set_initial(self.state, t_del, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=T0 - 1000)
        write_topic(self.state, topic_id=t_own, chat_id=CHAT, harness_id="claude", topic_number=42,
                    project=projects.project_field(PID, projects.MEMBER), origin={"kind": "web"},
                    workspace_name="ws1")
        desk_state.set_initial(self.state, t_own, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=T0 - 1000)
        for num, tid in ((41, t_del), (42, t_own)):
            write_job(self.state, f"k-{num}", topic_id=tid, chat_id=CHAT, job_id=num, status="done", model="opus",
                      card_message_id=f"om_card{num}",
                      timings={"backend_started": T0 - 600, "execution_finished": T0 - 60})
        self.sync.push_once(T0)

        def latest(key):
            return next(item for item in reversed(self.web.items("topic")) if item["key"] == key)["data"]

        self.assertTrue(latest(LEAD)["unseen"])
        self.assertTrue(latest(t_own)["unseen"])
        self.web.op("seen", 1, "op-lead-seen", LEAD)
        self.sync.inbox_once()
        self.assertFalse(latest(LEAD)["unseen"])
        self.sync.push_once(T0 + 2)
        self.assertFalse(latest(LEAD)["unseen"])
        self.assertTrue(latest(t_own)["unseen"])


if __name__ == "__main__":
    unittest.main()
