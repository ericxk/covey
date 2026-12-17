"""负责人直连 (app/project/project_peers.py, docs/projects.md#负责人直连): a project's lead reaches another project's lead with
``project_peer_send``, the answer comes back by the butler's cross-project state machine (app/butler/butler_asks.py), and the
guards hold; a lead's ``projects_list`` is the short directory; a topic's or a member topic's ask that wants the result back
is linked to the other lead and settled into that topic (交回)."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_project_upgrade import CHAT, UpCase

from covey.app.butler import butler_asks, butler_projects
from covey.app.project import project_lead, project_loop, project_peers, project_tools
from covey.app.web import web_collect, web_said
from covey.core import butler, projects, turn_source
from covey.core.butler_requests import Request
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.state import read_object, write_json

REPLY = "结论：扩容上限建议 200 QPS。\n依据：网关限流已预留余量。"


class PeerCase(UpCase):
    def setUp(self):
        super().setUp()
        self.pid_a = self.start("proj-a", project=True, title="后训练评测")["data"]["project_id"]
        self.pid_b = self.start("proj-b", project=True, title="算力配额")["data"]["project_id"]
        self.lead_a = projects.read_record(self.state, self.pid_a)["lead_topic_id"]
        self.lead_b = projects.read_record(self.state, self.pid_b)["lead_topic_id"]
        self.app.messenger.send_message = mock.Mock(return_value="om_receipt")
        self.ids = iter(range(100, 1000))

    def lead_turn(self, key, **fields):
        """A running turn of A's lead (the owner's own message unless ``fields`` say otherwise): its key."""
        upsert_job_record(self.state, key, **{"job_id": next(self.ids), "topic_id": self.lead_a, "chat_id": CHAT,
                                              "message_id": key, "sender_id": "ou_owner", "user_text": "问问算力配额那边",
                                              "status": "running", **fields})
        return key

    def wake_turn(self, n):
        return self.lead_turn(f"lead-{self.pid_a}-{n}", turn_source=turn_source.stamp(turn_source.WAKE))

    def peer(self, job, **args):
        request = Request(f"p{next(self.ids)}", "project_peer_send", {"pid": self.pid_b, **args}, job, 0.0)
        return project_tools.TOOLS["project_peer_send"](self.env, request)

    def replies(self):
        """The cross-project replies in A's inbox."""
        return [item for item in project_loop.unread(self.state, self.pid_a) if item["kind"] == butler_asks.CROSS_PROJECT_REPLY_KIND]

    def finish(self, key, text=REPLY, status="done"):
        """The other lead's turn ``key`` ended ``status``, its authorized reply ``text``; the Bridge's after_job of it."""
        record = find_job_record(self.state, key)
        upsert_job_record(self.state, key, status=status, verified_reply_authorized=status == "done", final_text=text)
        with mock.patch.object(butler_asks, "saved_reply", return_value=text):
            butler_asks.answered(self.app, SimpleNamespace(message_id=key, job_id=record["job_id"]), self.ctx)


class PeerSendTest(PeerCase):
    def test_a_consultation_queues_the_other_leads_turn_and_its_answer_comes_back_to_the_inbox(self):
        key = self.lead_turn("om_a1")
        answer = self.peer(key, ask="配额上限能不能给到 200 QPS？背景：评测要并发跑三组", back=True)
        self.assertTrue(answer["ok"], answer)
        mid = answer["data"]["job_key"]
        self.assertTrue(mid.startswith(project_peers.PREFIX))
        job = find_job_record(self.state, mid)
        self.assertEqual(job["topic_id"], self.lead_b)
        self.assertEqual(job["handoff"]["cross_project_ask"]["ask_key"], f"{key}:peer:{self.pid_b}")
        self.assertEqual((turn_source.kind(job), turn_source.via(job), turn_source.level(job)),
                         (turn_source.RELAY, "lead", turn_source.LEVEL_AGENT))  # The lead's words, the owner in A's turn or not.
        self.assertIn("用户在专项「后训练评测」那一轮的原话", job["prompt_text"])
        self.assertIn("[Bridge 直连] 专项「后训练评测」", job["prompt_text"])
        self.assertIn("这是征询", job["prompt_text"])
        self.assertTrue(job["user_text"].startswith("↪ 专项「后训练评测」负责人直接转来（征询）"))
        self.assertEqual(web_said._stamped_origin(job), ("lead", ""))  # The page: the lead's words, not the owner's.
        self.assertEqual(self.reload_acted(), [["peer_send"]])

        record = read_object(butler_asks.record_path(self.state, f"{key}:peer:{self.pid_b}"))
        self.assertEqual((record["target"], record["state"], record["lifecycle"]), (butler_asks.TARGET_PEER, "sent", "running"))
        self.assertEqual(record["target_projects"][0]["job_key"], mid)
        rows = web_collect.build_ask_receipts([("x", record)])[self.lead_a]
        self.assertEqual(rows[0]["target"], butler_asks.TARGET_LEAD)
        self.assertIn("已直接转给专项「算力配额」负责人", rows[0]["line"])
        block = project_lead.handovers_block(self.state, projects.read_record(self.state, self.pid_a))
        self.assertIn("直接找对端负责人", block)

        self.finish(mid)
        settled = read_object(butler_asks.record_path(self.state, f"{key}:peer:{self.pid_b}"))
        self.assertEqual(settled["lifecycle"], "done")
        inbox = self.replies()
        self.assertEqual(len(inbox), 1)
        self.assertIn("200 QPS", inbox[0]["text"])
        self.assertIn("专项「算力配额」负责人已回复", settled["answered_line"])  # A's thread and page hear it too.

    def reload_acted(self):
        return [row["whats"] for row in projects.read_record(self.state, self.pid_a).get("acted") or ()]

    def test_a_handover_goes_once_and_nothing_comes_back(self):
        key = self.lead_turn("om_a2")
        answer = self.peer(key, ask="用户说配额告警这件事归算力配额专项，请接手排查")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("不交回这里", answer["text"])
        job = find_job_record(self.state, answer["data"]["job_key"])
        self.assertIn("这是单向移交", job["prompt_text"])
        again = self.peer(self.lead_turn("om_a3"), ask="用户说配额告警这件事归算力配额专项，请接手排查")
        self.assertTrue(again["data"]["duplicate"])  # The same words to the same project in 7 days: once.
        self.finish(answer["data"]["job_key"])
        self.assertEqual(self.replies(), [])


class GuardTest(PeerCase):
    def test_a_wake_up_may_consult_one_project_a_turn_and_two_in_ten_minutes_but_never_hand_over(self):
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="数据平台", goal="管数据", project_id="cc77dd88ee99",
                                                        now=time.time()))
        first = self.wake_turn(3)
        with self.assertRaisesRegex(ValueError, "单向移交"):
            self.peer(first, ask="请接手配额告警")
        answer = self.peer(first, ask="配额上限多少合适？", back=True)
        self.assertTrue(answer["ok"], answer)
        job = find_job_record(self.state, answer["data"]["job_key"])
        self.assertEqual(turn_source.level(job), turn_source.LEVEL_AGENT)
        self.assertIn("用户不在场", job["prompt_text"])
        with self.assertRaisesRegex(ValueError, "最多直接找一个专项"):
            self.peer(first, pid="cc77dd88ee99", ask="数据平台那边的口径？", back=True)
        self.assertTrue(self.peer(self.wake_turn(4), ask="上限再确认一次", back=True)["ok"])
        with self.assertRaisesRegex(ValueError, "10 分钟内最多"):
            self.peer(self.wake_turn(5), ask="第三次问", back=True)

    def test_a_turn_handed_in_passes_nothing_on_and_ended_or_own_projects_are_refused(self):
        answer = self.peer(self.lead_turn("om_a4"), ask="给个意见", back=True)
        mid = answer["data"]["job_key"]
        upsert_job_record(self.state, mid, status="running")
        request = Request("hop", "project_peer_send", {"pid": self.pid_a, "ask": "反问回去"}, mid, 0.0)
        with self.assertRaisesRegex(ValueError, "只转一跳"):
            project_tools.TOOLS["project_peer_send"](self.env, request)
        with self.assertRaisesRegex(ValueError, "防互踢循环"):
            project_tools.TOOLS["project_ask_butler"](self.env, Request("hop2", "project_ask_butler",
                                                                        {"ask": "转给管家", "why": "跨专项"}, mid, 0.0))
        with self.assertRaisesRegex(ValueError, "本专项自己"):
            self.peer(self.lead_turn("om_a5"), pid=self.pid_a, ask="自己问自己", back=True)
        projects.update(self.state, self.pid_b, lambda data: data.update(state=projects.PAUSED, state_reason="wakes"))
        with self.assertRaisesRegex(ValueError, "project_ask_butler"):
            self.peer(self.lead_turn("om_a6"), ask="停住的专项", back=True)
        projects.update(self.state, self.pid_b, lambda data: data.update(state=projects.PAUSED, state_reason=projects.IDLE))
        self.assertTrue(self.peer(self.wake_turn(9), ask="收起的专项", back=True)["ok"])
        self.assertEqual(projects.state_of(projects.read_record(self.state, self.pid_b)), projects.ACTIVE)

    def test_a_record_left_sending_by_a_bridge_that_stopped_is_not_sent_again_in_its_turn(self):
        key = self.lead_turn("om_a11")
        path = butler_asks.record_path(self.state, f"{key}:peer:{self.pid_b}")
        write_json(path, {"job_key": f"{key}:peer:{self.pid_b}", "lead_job": key, "topic_id": self.lead_a, "chat_id": CHAT,
                          "target": butler_asks.TARGET_PEER, "project_id": self.pid_a, "peer_project_id": self.pid_b,
                          "ask": "给个意见", "state": "sending", "at": time.time()})
        again = self.peer(key, ask="给个意见", back=True)
        self.assertTrue(again["data"]["duplicate"], again)  # It may have gone: that turn does not send it again.
        self.assertEqual(read_object(path)["state"], "sending")
        self.assertTrue(self.peer(self.lead_turn("om_a12"), ask="给个意见", back=True)["ok"])  # A later turn's goes.

    def test_a_turn_the_other_lead_cannot_take_leaves_no_record(self):
        key = self.lead_turn("om_a7")
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(app.submission, "precheck", return_value="模型额度用完了"):
            with self.assertRaisesRegex(ValueError, "没有提交：模型额度用完了"):
                self.peer(key, ask="给个意见", back=True)
        self.assertFalse(butler_asks.record_path(self.state, f"{key}:peer:{self.pid_b}").exists())


class DirectoryTest(PeerCase):
    def test_a_leads_projects_list_is_the_other_projects_id_name_state_and_goal_alone(self):
        projects.update(self.state, self.pid_b, lambda data: data.update(
            lead_goal={"text": "把配额用量压到 80% 以下", "at": time.time()}, notes=[{"text": "内部进展：别外传", "at": time.time()}]))
        key = self.lead_turn("om_a8")
        answer = butler_projects.TOOLS["projects_list"](self.env, Request("l1", "projects_list", {}, key, 0.0))
        self.assertTrue(answer["ok"], answer)
        self.assertIn(f"{self.pid_b} · 算力配额 · 在做 · 把配额用量压到 80% 以下", answer["text"])
        self.assertNotIn(self.pid_a, answer["text"])
        self.assertNotIn("话题", answer["text"])
        self.assertNotIn("内部进展", answer["text"])
        self.assertEqual([row["id"] for row in answer["data"]["projects"]], [self.pid_b])


class HandBackTest(PeerCase):
    """A member topic's ``ask_lead(back=True)`` its lead takes to another lead, and a topic's ``ask_butler(back=True)`` the
    butler hands to a lead with project_send: linked as hand-backs of the asking topic, settled into it when that lead's turn
    ends (app/collab/collab_flow.py handover_settled, its own tests in tests/test_collab_flow.py)."""

    def member_asked(self, key):
        """A member topic of A whose ask_lead(back=True) A's lead turn ``key`` took: the member's topic id."""
        member = "ab" * 16
        write_topic(self.state, topic_id=member, chat_id=CHAT, topic_number=31, title="评测脚本",
                    project=projects.project_field(self.pid_a, projects.MEMBER))
        upsert_job_record(self.state, "om_m1", job_id=31, topic_id=member, chat_id=CHAT, message_id="om_m1",
                          status="done", user_text="这个上限要问问算力配额")
        write_json(butler_asks.lead_record_path(self.state, "om_m1"), {
            "job_key": "om_m1", "topic_id": member, "chat_id": CHAT, "target": butler_asks.TARGET_LEAD, "back": True,
            "project_id": self.pid_a, "ask": "问问算力配额能给多少", "state": "sent", "at": time.time()})
        write_json(project_lead.inbox_dir(self.state, self.pid_a) / "m1.json", {
            "id": "m1", "kind": butler_asks.MEMBER_ASK_KIND, "thread": member, "ask_key": "om_m1", "taken_by": key,
            "text": "评测脚本 转来", "at": time.time()})
        return member

    def test_a_member_topics_ask_goes_back_to_it_not_to_the_leads_inbox(self):
        key = self.lead_turn("om_a9")
        member = self.member_asked(key)
        self.env.collab = mock.Mock()
        self.env.collab.hand_back.return_value = {"collab": {"id": "c1"}}
        answer = self.peer(key, ask="配额上限能给多少？", back=True)
        self.assertTrue(answer["ok"], answer)
        linked = self.env.collab.hand_back.call_args.kwargs
        self.assertEqual((linked["integrator"], linked["helper"], linked["handover"]),
                         (member, self.lead_b, f"{key}:peer:{self.pid_b}"))
        self.assertIn("交回 T31", answer["text"])
        job = find_job_record(self.state, answer["data"]["job_key"])
        self.assertIn("交回话题 T31", job["prompt_text"])

        self.app.collab = mock.Mock()
        self.app.collab.handover_settled.return_value = True
        self.finish(answer["data"]["job_key"])
        settled = self.app.collab.handover_settled.call_args.kwargs
        self.assertEqual((settled["handover"], settled["helper"]), (f"{key}:peer:{self.pid_b}", self.lead_b))
        self.assertIn("200 QPS", settled["text"])
        self.assertEqual(self.replies(), [])  # Not into A's inbox.

    def test_a_topics_ask_the_butler_hands_to_a_lead_goes_back_to_the_topic(self):
        topic = "cd" * 16
        write_topic(self.state, topic_id=topic, chat_id=CHAT, topic_number=44, title="订单迁移")
        upsert_job_record(self.state, "om_t1", job_id=44, topic_id=topic, chat_id=CHAT, message_id="om_t1",
                          sender_id="ou_owner", status="done", user_text="问问算力配额专项能不能扩容")
        handed = "om_bt1"
        write_json(butler_asks.record_path(self.state, "om_t1"), {
            "job_key": "om_t1", "topic_id": topic, "chat_id": CHAT, "target": butler_asks.TARGET_BUTLER, "back": True,
            "ask": "问问算力配额专项能不能扩容", "why": "要对方意见", "state": "sent", "butler_job": handed,
            "lifecycle": "queued", "at": time.time()})
        upsert_job_record(self.state, handed, job_id=45, topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT,
                          message_id=handed, status="running", user_text="↪ T44 转给管家",
                          turn_source=turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER,
                                                       origin={"topic": topic, "message_id": "om_t1"}))
        self.env.collab = mock.Mock()
        self.env.collab.hand_back.return_value = {"collab": {"id": "c2"}}
        sent = butler_projects.TOOLS["project_send"](self.env, Request("s1", "project_send",
                                                                       {"pid": self.pid_b, "text": "能不能扩容？"}, handed, 0.0))
        self.assertTrue(sent["ok"], sent)
        linked = self.env.collab.hand_back.call_args.kwargs
        self.assertEqual((linked["integrator"], linked["helper"], linked["handover"]), (topic, self.lead_b, "om_t1"))
        job = find_job_record(self.state, sent["data"]["job_key"])
        self.assertIn("T44 发起的征询", job["prompt_text"])

        upsert_job_record(self.state, handed, status="done", verified_reply_authorized=True)  # The butler's turn ended.
        self.app.collab = mock.Mock()
        self.app.collab.handover_settled.return_value = True
        self.finish(sent["data"]["job_key"])
        settled = self.app.collab.handover_settled.call_args.kwargs
        self.assertEqual((settled["handover"], settled["helper"]), ("om_t1", self.lead_b))
        self.assertIn("200 QPS", settled["text"])
        self.assertEqual(read_object(butler_asks.record_path(self.state, "om_t1"))["lifecycle"], "done")

    def test_a_failed_turn_settles_the_hand_back_as_not_answered(self):
        key = self.lead_turn("om_a10")
        self.member_asked(key)
        self.env.collab = mock.Mock()
        self.env.collab.hand_back.return_value = {"collab": {"id": "c3"}}
        answer = self.peer(key, ask="配额上限能给多少？", back=True)
        self.app.collab = mock.Mock()
        self.app.collab.handover_settled.return_value = True
        self.finish(answer["data"]["job_key"], text="", status="failed")
        settled = self.app.collab.handover_settled.call_args.kwargs
        self.assertEqual(settled["text"], "")
        self.assertIn("算力配额", settled["reason"])

