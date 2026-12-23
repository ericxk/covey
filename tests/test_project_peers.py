"""负责人直连 (app/project/project_peers.py, docs/projects.md#负责人直连): a project's lead reaches another project's lead with
``project_peer_send``, the answer comes back by the butler's cross-project state machine (app/butler/butler_asks.py), and the
guards hold; a lead's ``projects_list`` is the short directory; a topic's or a member topic's ask that wants the result back
is linked to the other lead and settled into that topic (交回), through the real 协作 (app/collab/collab_flow.py)."""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_project_upgrade import CHAT, UpCase

from covey.app.butler import butler_asks, butler_projects
from covey.app.collab import collab_flow
from covey.app.project import member_asks, project_lead, project_loop, project_peers, project_tools
from covey.app.web import web_collect, web_room, web_said, web_turns
from covey.core import butler, butler_tool_specs, collab, projects, turn_source
from covey.core import collab_records as records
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

    def wake_turn(self, n, **fields):
        return self.lead_turn(f"lead-{self.pid_a}-{n}", **{"turn_source": turn_source.stamp(turn_source.WAKE), **fields})

    def peer(self, job, **args):
        request = Request(f"p{next(self.ids)}", "project_peer_send", {"pid": self.pid_b, **args}, job, 0.0)
        return project_tools.TOOLS["project_peer_send"](self.env, request)

    def ask_record(self, key, pid=None):
        return read_object(butler_asks.record_path(self.state, f"{key}:peer:{pid or self.pid_b}"))

    def replies(self):
        """The cross-project replies in A's inbox."""
        return [item for item in project_loop.unread(self.state, self.pid_a) if item["kind"] == butler_asks.CROSS_PROJECT_REPLY_KIND]

    def finish(self, key, text=REPLY, status="done"):
        """The other lead's turn ``key`` ended ``status``, its authorized reply ``text``; the Bridge's after_job of it."""
        record = find_job_record(self.state, key)
        upsert_job_record(self.state, key, status=status, verified_reply_authorized=status == "done", final_text=text)
        job = SimpleNamespace(message_id=key, job_id=record["job_id"])
        with mock.patch.object(butler_asks, "saved_reply", return_value=text):
            butler_asks.answered(self.app, job, self.ctx)
            member_asks.answered(self.app, job, self.ctx)

    def queued(self):
        jobs = []
        while not self.app.runtime.jobs.queue.empty():
            jobs.append(self.app.runtime.jobs.queue.get_nowait())
        return jobs


class PeerSendTest(PeerCase):
    def test_a_consultation_queues_the_other_leads_turn_and_its_answer_comes_back_to_the_inbox(self):
        key = self.lead_turn("om_a1")
        answer = self.peer(key, ask="配额上限能不能给到 200 QPS？背景：评测要并发跑三组", back=True)
        self.assertTrue(answer["ok"], answer)
        mid = answer["data"]["job_key"]
        self.assertTrue(mid.startswith(projects.PEER_PREFIX))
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

        record = self.ask_record(key)
        self.assertEqual((record["target"], record["state"], record["lifecycle"]), (butler_asks.TARGET_PEER, "sent", "running"))
        self.assertEqual((record["message_id"], record["target_projects"][0]["job_key"]), (mid, mid))
        [row] = web_collect.build_ask_receipts([("x", record)])[self.lead_a]
        # Queued, as the other lead's turn is: the badge and the chip say the same.
        self.assertEqual((row["target"], row["phase"]), (butler_asks.TARGET_LEAD, "queued"))
        self.assertIn("已直接转给专项「算力配额」负责人", row["line"])
        block = project_lead.handovers_block(self.state, projects.read_record(self.state, self.pid_a))
        self.assertIn("直接找对端负责人", block)
        upsert_job_record(self.state, mid, status="running")
        rows = web_collect.build_ask_receipts([("x", record)], state=self.state)[self.lead_a]
        self.assertEqual((rows[-1]["phase"], rows[-1]["line"]), ("running", "⏳ 专项「算力配额」负责人正在处理（专项「后训练评测」负责人 直接转的事）。"))

        self.finish(mid)
        settled = self.ask_record(key)
        self.assertEqual(settled["lifecycle"], "done")
        inbox = self.replies()
        self.assertEqual(len(inbox), 1)
        self.assertIn("200 QPS", inbox[0]["text"])
        self.assertIn("专项「算力配额」负责人已回复", settled["answered_line"])  # A's thread and page hear it too.

    def test_an_internal_consultation_returns_to_the_inbox_without_private_chat_receipts(self):
        key = self.wake_turn(80)
        answer = self.peer(key, ask="只给对端负责人一个技术结论", back=True)
        self.assertTrue(answer["ok"], answer)
        job = find_job_record(self.state, answer["data"]["job_key"])
        self.assertFalse(job["handoff"]["cross_project_ask"]["owner_present"])
        self.assertIn("不向用户推送普通答复卡", job["prompt_text"])
        self.assertNotIn("你照常回复用户", job["prompt_text"])
        self.app.messenger.send_message.reset_mock()
        self.finish(job["key"])
        self.assertEqual(len(self.replies()), 1)
        self.assertIn("200 QPS", self.replies()[0]["text"])
        self.app.messenger.send_message.assert_not_called()
        settled = self.ask_record(key)
        self.assertEqual(settled["lifecycle"], "done")
        self.assertTrue(settled["back_delivered"])
        turn = {"role": "agent", "body": REPLY}
        web_turns.put_source(turn, job, state=self.state)
        self.assertEqual(turn["cross_project"], {"kind": "ask", "source_project_name": "后训练评测",
                                               "source_project_id": self.pid_a, "owner_present": False,
                                               "internal": True, "returned": True})

    def test_an_owner_present_ask_keeps_its_answer_receipt_and_a_handover_names_its_source(self):
        from covey.cards.ui import ASK_META

        key = self.lead_turn("om_owner_peer")
        answer = self.peer(key, ask="这个结论给用户看", back=True)
        self.app.messenger.send_message.reset_mock()
        self.finish(answer["data"]["job_key"])
        self.assertTrue(self.ask_record(key)["back_delivered"])
        with mock.patch.object(butler_asks, "update_lifecycle", return_value=True):
            butler_asks._settle_targets(self.app, None, self.ctx,
                                       self.ask_record(key), self.ask_record(key)["target_projects"], trigger_key=answer["data"]["job_key"])
        self.assertTrue(any("已回复" in str(call.args[2]) for call in self.app.messenger.send_message.call_args_list))
        from covey.app.turns import answer_cards
        from covey.cards.ui import ASK_META
        job = find_job_record(self.state, answer["data"]["job_key"])
        block = answer_cards.asked(self.state, job, profile=self.ctx.profile)
        self.assertIn("答复专项「后训练评测」征询", block[ASK_META]["says"])
        self.assertEqual(block[ASK_META]["doing"], "ask")

        handover = self.peer(self.lead_turn("om_owner_handover"), ask="请接手用户交来的排查", back=False)
        job = find_job_record(self.state, handover["data"]["job_key"])
        block = answer_cards.asked(self.state, job, profile=self.ctx.profile)
        self.assertIn("接手专项「后训练评测」移交", block[ASK_META]["says"])
        turn = {"role": "agent", "body": "已接手"}
        web_turns.put_source(turn, job, state=self.state)
        self.assertEqual(turn["cross_project"]["kind"], "handover")
        self.assertFalse(turn["cross_project"]["owner_present"])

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

    def test_the_owners_words_are_quoted_only_from_his_own_message(self):
        """A wake-up the owner is in (he wrote into it) quotes the message he wrote, never the wake-up's own lines."""
        wake = self.wake_turn(21, user_text=project_loop.WAKE_TEXT)
        answer = project_peers.send(self.env, Request("w1", "project_peer_send", {"pid": self.pid_b, "ask": "上限多少", "back": True},
                                                      wake, 0.0), self.pid_a, projects.read_record(self.state, self.pid_a), owner=True)
        prompt = find_job_record(self.state, answer["data"]["job_key"])["prompt_text"]
        self.assertNotIn("原话", prompt)
        self.assertNotIn("[Bridge 唤醒]", prompt)
        self.assertNotIn("用户不在场", prompt)  # He is there: the other lead is not told he is not.

        # The project's first turn, which his message opened: that message, not the turn's own lines.
        upsert_job_record(self.state, "main-job", user_text="评测要并发跑三组，问问配额", prompt_text="评测要并发跑三组，问问配额")
        stamped = self.wake_turn(22, user_text=project_loop.WAKE_TEXT,
                                 turn_source=turn_source.stamp(turn_source.WAKE, origin={"message_id": "om_said"}))
        with mock.patch.object(butler_asks, "owner_words") as words:
            answer = project_peers.send(self.env, Request("w2", "project_peer_send", {"pid": self.pid_b, "ask": "上限再确认",
                                                                                      "back": True}, stamped, 0.0),
                                        self.pid_a, projects.read_record(self.state, self.pid_a), owner=True)
        words.assert_not_called()
        prompt = find_job_record(self.state, answer["data"]["job_key"])["prompt_text"]
        self.assertIn("> 评测要并发跑三组，问问配额", prompt)
        self.assertNotIn("[Bridge 唤醒]", prompt)

    def test_a_wake_up_the_owner_wrote_into_quotes_what_he_wrote_not_the_butlers_words(self):
        """His message from the web page into a wake-up as it ran is quoted to the other lead (butler_asks steered_in); the
        butler's project_send into another wake-up marks it ``owner_present`` too, but quotes nothing."""
        from covey.core import deliveries

        def wake(n, mid, text, sender, **extra):
            key = self.wake_turn(n, user_text=project_loop.WAKE_TEXT, sender_id="", owner_present=True)
            deliveries.save_delivery(deliveries.delivery_path(self.state, self.lead_a, mid), {
                "status": "read", "text": text, "topic_id": self.lead_a, "chat_id": CHAT, "job_key": key, "mid": mid,
                "saved_at": time.time(), **({"requeue": {"text": text, "sender_id": sender}} if sender else {}), **extra})
            return key

        steered = wake(31, "web-steer-peer31", "评测要并发跑三组，问问配额那边上限", self.app.runtime.owner_open_id)
        answer = self.peer(steered, ask="上限多少", back=True)
        self.assertTrue(answer["ok"], answer)
        prompt = find_job_record(self.state, answer["data"]["job_key"])["prompt_text"]
        self.assertIn("那一轮的原话（全文，和上面的说明一起核对）：\n", prompt)
        self.assertIn("> 评测要并发跑三组，问问配额那边上限", prompt)
        self.assertNotIn("[Bridge 唤醒]", prompt)

        relayed = wake(32, "main-relay-peer32", "管家转来：问问配额", "")
        answer = self.peer(relayed, ask="上限再确认", back=True)
        self.assertTrue(answer["ok"], answer)
        prompt = find_job_record(self.state, answer["data"]["job_key"])["prompt_text"]
        self.assertNotIn("原话", prompt)
        self.assertNotIn("管家转来", prompt)

        # Sent and not read yet: the lead never saw it, so it goes to no one else.
        unread = wake(33, "web-steer-peer33", "这句还没读到，别转出去", self.app.runtime.owner_open_id, status="sent", reads=True)
        answer = self.peer(unread, ask="上限第三次确认", back=True)
        self.assertTrue(answer["ok"], answer)
        prompt = find_job_record(self.state, answer["data"]["job_key"])["prompt_text"]
        self.assertNotIn("这句还没读到", prompt)
        self.assertNotIn("原话", prompt)

    def test_a_call_with_no_access_to_tell_who_wrote_quotes_nothing_and_does_not_fail(self):
        """Without the Bridge's access (who is served) nothing tells the owner's supplements from others': none is quoted."""
        from covey.core import deliveries

        key = self.wake_turn(34, user_text=project_loop.WAKE_TEXT, sender_id="", owner_present=True)
        deliveries.save_delivery(deliveries.delivery_path(self.state, self.lead_a, "web-steer-peer34"), {
            "status": "read", "text": "评测要并发跑三组", "topic_id": self.lead_a, "chat_id": CHAT, "job_key": key,
            "mid": "web-steer-peer34", "saved_at": time.time(),
            "requeue": {"text": "评测要并发跑三组", "sender_id": self.app.runtime.owner_open_id}})
        env = SimpleNamespace(**{**vars(self.env), "runtime": SimpleNamespace(log=self.env.runtime.log, access=None)})
        answer = project_peers.send(env, Request("w34", "project_peer_send", {"pid": self.pid_b, "ask": "上限多少", "back": True},
                                                 key, 0.0), self.pid_a, projects.read_record(self.state, self.pid_a), owner=True)
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn("评测要并发跑三组", find_job_record(self.state, answer["data"]["job_key"])["prompt_text"])


class GuardTest(PeerCase):
    def other(self):
        return self.start("proj-c", project=True, title="数据平台")["data"]["project_id"]

    def test_a_wake_up_may_consult_one_project_a_turn_and_two_in_ten_minutes_but_never_hand_over(self):
        pid_c = self.other()
        first = self.wake_turn(3)
        with self.assertRaisesRegex(ValueError, "单向移交"):
            self.peer(first, ask="请接手配额告警")
        answer = self.peer(first, ask="配额上限多少合适？", back=True)
        self.assertTrue(answer["ok"], answer)
        job = find_job_record(self.state, answer["data"]["job_key"])
        self.assertEqual(turn_source.level(job), turn_source.LEVEL_AGENT)
        self.assertIn("用户不在场", job["prompt_text"])
        with self.assertRaisesRegex(ValueError, "最多直接找一个专项"):
            self.peer(first, pid=pid_c, ask="数据平台那边的口径？", back=True)
        self.assertTrue(self.peer(self.wake_turn(4), ask="上限再确认一次", back=True)["ok"])
        with self.assertRaisesRegex(ValueError, "10 分钟内最多"):
            self.peer(self.wake_turn(5), ask="第三次问", back=True)

    def test_the_owners_own_turns_leave_the_wake_ups_room_alone(self):
        self.assertTrue(self.peer(self.lead_turn("om_o1"), ask="用户问：上限多少", back=True)["ok"])
        self.assertTrue(self.peer(self.lead_turn("om_o2"), ask="用户又问：峰值多少", back=True)["ok"])
        self.assertTrue(self.peer(self.wake_turn(6), ask="收件箱里的回执要再确认一次", back=True)["ok"])

    def test_two_calls_at_once_from_a_wake_up_reach_one_project(self):
        """The counts and the record are written under the asking project's lock, the record ``sending`` before the turn is
        queued: two calls at once from one wake-up do not both pass "one project a turn"."""
        pid_c = self.other()
        wake = self.wake_turn(7)
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        real, gate = app.submission.precheck, threading.Barrier(2, timeout=5)

        def slow(*args, **kwargs):  # Both calls stand between their record and their turn at the same time.
            try:
                gate.wait()
            except threading.BrokenBarrierError:
                pass
            return real(*args, **kwargs)

        outcomes = []

        def call(pid):
            try:
                outcomes.append(("ok", self.peer(wake, pid=pid, ask=f"问问 {pid}", back=True)["ok"]))
            except ValueError as exc:
                outcomes.append(("refused", str(exc)))
        with mock.patch.object(app.submission, "precheck", side_effect=slow):
            threads = [threading.Thread(target=call, args=(pid,)) for pid in (self.pid_b, pid_c)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual(sorted(kind for kind, _ in outcomes), ["ok", "refused"], outcomes)
        self.assertIn("最多直接找一个专项", next(text for kind, text in outcomes if kind == "refused"))

    def test_the_same_words_go_again_after_the_other_turn_failed_or_was_stopped_and_the_other_way(self):
        first = self.peer(self.lead_turn("om_d1"), ask="配额上限给多少", back=True)
        self.finish(first["data"]["job_key"], text="", status="failed")
        self.assertEqual(self.ask_record("om_d1")["lifecycle"], "failed")
        second = self.peer(self.lead_turn("om_d2"), ask="配额上限给多少", back=True)
        self.assertNotIn("duplicate", second["data"], second)
        self.finish(second["data"]["job_key"], text="", status="cancelled")
        third = self.peer(self.lead_turn("om_d3"), ask="配额上限给多少", back=True)
        self.assertNotIn("duplicate", third["data"], third)
        self.assertTrue(self.peer(self.lead_turn("om_d4"), ask="配额上限给多少", back=True)["data"]["duplicate"])
        handover = self.peer(self.lead_turn("om_d5"), ask="配额上限给多少")  # The same words handed over: not the same ask.
        self.assertNotIn("duplicate", handover["data"], handover)

    def test_a_long_ask_is_refused_and_no_back_is_a_handover(self):
        with self.assertRaisesRegex(ValueError, f"ask 最多 {project_peers.ASK_CHARS} 字"):
            self.peer(self.lead_turn("om_l1"), ask="长" * (project_peers.ASK_CHARS + 1), back=True)
        schema = butler_tool_specs.PEER_SEND["input_schema"]["properties"]["back"]
        self.assertIs(schema["default"], False)
        with self.assertRaisesRegex(ValueError, "单向移交"):
            self.peer(self.wake_turn(8), ask="不写 back")

    def test_a_turn_handed_in_passes_nothing_on_and_ended_or_own_projects_are_refused(self):
        answer = self.peer(self.lead_turn("om_a4"), ask="给个意见", back=True)
        mid = answer["data"]["job_key"]
        upsert_job_record(self.state, mid, status="running")
        request = Request("hop", "project_peer_send", {"pid": self.pid_a, "ask": "反问回去"}, mid, 0.0)
        with self.assertRaisesRegex(ValueError, "只转一跳"):
            project_tools.TOOLS["project_peer_send"](self.env, request)
        with self.assertRaisesRegex(ValueError, "只转一跳"):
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

    def test_a_turn_handed_in_goes_on_in_a_night_auto_answer_and_still_passes_nothing_on(self):
        """夜间自动推进 answered the question B's turn asked: its continuation is still that turn (one hop)."""
        answer = self.peer(self.lead_turn("om_n1"), ask="给个意见", back=True)
        mid = answer["data"]["job_key"]
        upsert_job_record(self.state, mid, status="waiting_user")
        write_json(self.state / "questions" / "tq1.json", {"token": "tq1", "job_key": mid, "topic_id": self.lead_b, "chat_id": CHAT,
                                                         "answer_by": {"party": turn_source.PARTY_BRIDGE, "channel": "auto"}})
        upsert_job_record(self.state, "answer-tq1", job_id=next(self.ids), topic_id=self.lead_b, chat_id=CHAT,
                          message_id="answer-tq1", status="running",
                          turn_source=turn_source.stamp(turn_source.ANSWER_FOR, asserted_by=turn_source.PARTY_BRIDGE,
                                                        origin={"question": "tq1"}))
        request = Request("hop3", "project_peer_send", {"pid": self.pid_a, "ask": "反问回去", "back": True}, "answer-tq1", 0.0)
        with self.assertRaisesRegex(ValueError, "只转一跳"):
            project_tools.TOOLS["project_peer_send"](self.env, request)

    def test_a_turn_the_other_lead_cannot_take_leaves_no_record(self):
        key = self.lead_turn("om_a7")
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(app.submission, "precheck", return_value="模型额度用完了"):
            with self.assertRaisesRegex(ValueError, "没有提交：模型额度用完了"):
                self.peer(key, ask="给个意见", back=True)
        self.assertFalse(butler_asks.record_path(self.state, f"{key}:peer:{self.pid_b}").exists())
        with mock.patch.object(app.submission, "enqueue_chat_job", side_effect=RuntimeError("队列写不进")):
            with self.assertRaisesRegex(ValueError, "没有提交：RuntimeError: 队列写不进"):
                self.peer(key, ask="给个意见", back=True)
        self.assertFalse(butler_asks.record_path(self.state, f"{key}:peer:{self.pid_b}").exists())
        self.assertTrue(self.peer(key, ask="给个意见", back=True)["ok"])  # Nothing went: the same turn may send it now.


class SendingTest(PeerCase):
    """A Bridge that stopped between a call's record (``sending``) and the other lead's turn (butler_asks peer_sent)."""

    def left_sending(self, key, queued):
        """The call of ``key`` as a stopped Bridge left it: its record ``sending``, the other lead's turn ``queued`` or not
        (the Bridge stopped before it made the record ``sent``, or before the turn was queued)."""
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(butler_asks, "peer_sent", return_value=("", {})):
            if queued:
                self.peer(key, ask="配额上限给多少", back=True)
            else:
                with mock.patch.object(app.submission, "enqueue_chat_job", side_effect=SystemExit("stopped")):
                    with self.assertRaises(SystemExit):
                        self.peer(key, ask="配额上限给多少", back=True)
        record = self.ask_record(key)
        self.assertEqual(record["state"], "sending")
        return record

    def test_queued_before_the_bridge_stopped_it_becomes_sent_and_its_answer_still_comes_back(self):
        key = self.lead_turn("om_s1")
        record = self.left_sending(key, queued=True)
        mid = record["message_id"]
        self.assertIsNotNone(find_job_record(self.state, mid))
        upsert_job_record(self.state, mid, status="done", verified_reply_authorized=True, final_text=REPLY)
        # Its turn ended while the record still said sending: the next turn's end reconciles it, and the answer comes back.
        with mock.patch.object(butler_asks, "saved_reply", return_value=REPLY), \
                mock.patch.object(butler_asks, "_authorized_reply_text", return_value=REPLY):
            butler_asks.reconcile_waiting(self.app, self.ctx, kinds=butler_asks.CROSS_TARGETS)
        settled = self.ask_record(key)
        self.assertEqual((settled["state"], settled["lifecycle"]), ("sent", "done"))
        [reply] = self.replies()
        self.assertIn("200 QPS", reply["text"])

    def test_the_same_turn_calling_again_finds_its_queued_turn_and_does_not_queue_another(self):
        key = self.lead_turn("om_s2")
        record = self.left_sending(key, queued=True)
        again = self.peer(key, ask="配额上限给多少", back=True)
        self.assertTrue(again["data"]["duplicate"], again)
        self.assertEqual(self.ask_record(key)["state"], "sent")
        self.assertEqual([job.message_id for job in self.queued()], [record["message_id"]])

    def test_left_sending_with_nothing_queued_is_removed_after_a_while_and_may_go_again(self):
        key = self.lead_turn("om_s3")
        self.left_sending(key, queued=False)
        again = self.peer(key, ask="配额上限给多少", back=True)
        self.assertIn("还在排", again["text"])  # It may still go: not queued twice.
        self.assertEqual(butler_asks.reconcile_waiting(self.app, self.ctx, kinds=butler_asks.CROSS_TARGETS), 0)
        self.assertEqual(self.ask_record(key)["state"], "sending")
        record = self.ask_record(key)
        write_json(butler_asks.record_path(self.state, record["job_key"]), {**record, "at": time.time() - butler_asks.SENDING_SECONDS - 1})
        butler_asks.reconcile_waiting(self.app, self.ctx, kinds=butler_asks.CROSS_TARGETS)
        self.assertEqual(self.ask_record(key), {})
        self.assertTrue(self.peer(key, ask="配额上限给多少", back=True)["ok"])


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

    def test_many_folded_projects_are_all_counted(self):
        for n in range(40):
            projects.create(self.state, projects.new_record(chat_id=CHAT, name=f"收起的专项{n}", goal="旧事", project_id=f"f{n:011d}",
                                                            now=time.time() - n))
            projects.update(self.state, f"f{n:011d}", lambda data: data.update(state=projects.PAUSED, state_reason=projects.IDLE))
        answer = butler_projects.TOOLS["projects_list"](self.env, Request("l2", "projects_list", {}, self.lead_turn("om_a13"), 0.0))
        self.assertEqual(answer["data"]["count"], 41)
        self.assertEqual(len(answer["data"]["projects"]), butler_projects.LEAD_LISTED)
        self.assertIn("另有 11 个没列出", answer["text"])


class WebTest(PeerCase):
    def test_a_peer_line_is_the_other_leads_even_once_its_job_is_gone(self):
        mid = "peer-0a1b2c3d4e5f60718293a4b5"
        self.assertTrue(projects.own_message(mid))  # No "你问" block of Feishu's: the owner asked nothing there.
        self.assertEqual(web_turns.source_of(None, mid), turn_source.RELAY)
        said = web_said.said({"message_id": mid, "content": "↪ 专项「后训练评测」负责人直接转来（征询）：上限多少"})
        self.assertEqual(said["by"], "lead")

    def test_the_leads_a_turn_went_to_stay_on_its_chips_past_the_topics_it_opened(self):
        room = web_room.Room()
        room.opened = {"om_many": [{"at": 1.0, "topic_id": f"t{n:031d}", "plan": {}} for n in range(web_room.HANDED_KEPT + 1)]}
        leads = [{"project_id": pid, "lead_topic_id": lead, "project_name": name, "job_key": f"peer-{n}"}
                 for n, (pid, lead, name) in enumerate([(self.pid_a, self.lead_a, "后训练评测"), (self.pid_b, self.lead_b, "算力配额")])]
        chips = room.targets(self.state, ["om_many"], follow=True, label=lambda topic: ("T9", "脚本"), member=lambda topic: None,
                             target_info=leads)
        self.assertEqual(len(chips), web_room.HANDED_KEPT)
        self.assertEqual([chip["key"] for chip in chips[:2]], [self.lead_a, self.lead_b])
        room.opened = {"om_few": room.opened["om_many"][:2]}
        few = room.targets(self.state, ["om_few"], follow=True, label=lambda topic: ("T9", "脚本"), member=lambda topic: None,
                           target_info=leads[1:])
        self.assertEqual([chip["kind"] for chip in few], ["topic", "topic", "lead"])  # Within HANDED_KEPT: in their order.


class HandBackTest(PeerCase):
    """A member topic's ``ask_lead(back=True)`` its lead takes to another lead, and a topic's ``ask_butler(back=True)`` the
    butler hands to a lead with project_send: linked as hand-backs of the asking topic through the real 协作, settled into it
    when that lead's turn ends (collab_flow handover_settled)."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))
        self.env.collab = self.app.collab
        self.app.runtime.access.agent_chat = lambda chat, group=None: chat == CHAT
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("", ""))

    def member_asked(self, key, number=31, ask_key="om_m1"):
        """A member topic of A whose ask_lead(back=True) A's lead turn ``key`` took: the member's topic id."""
        member = f"{number:02d}" * 16
        write_topic(self.state, topic_id=member, chat_id=CHAT, topic_number=number, title=f"评测脚本{number}",
                    harness_id="claude", workspace_name="main-space", workdir="/absolute/main", root_id="",
                    project=projects.project_field(self.pid_a, projects.MEMBER))
        upsert_job_record(self.state, ask_key, job_id=number, topic_id=member, chat_id=CHAT, message_id=ask_key,
                          status="done", user_text="这个上限要问问算力配额")
        write_json(butler_asks.lead_record_path(self.state, ask_key), {
            "job_key": ask_key, "topic_id": member, "chat_id": CHAT, "target": butler_asks.TARGET_LEAD, "back": True,
            "project_id": self.pid_a, "project_name": "后训练评测", "ask": "问问算力配额能给多少", "state": "sent",
            "lifecycle": "queued", "at": time.time()})
        write_json(project_lead.inbox_dir(self.state, self.pid_a) / f"m{number}.json", {
            "id": f"m{number}", "kind": butler_asks.MEMBER_ASK_KIND, "thread": member, "ask_key": ask_key, "taken_by": key,
            "text": "评测脚本 转来", "at": time.time()})
        return member

    def test_a_wake_up_a_member_topics_ask_began_quotes_what_he_said_there(self):
        """He wrote into the wake-up too: both reach the other lead, what woke it first."""
        from covey.core import deliveries

        key = self.wake_turn(41, user_text=project_loop.WAKE_TEXT, sender_id="", owner_present=True)
        self.member_asked(key)
        asked = butler_asks.lead_record_path(self.state, "om_m1")
        write_json(asked, {**read_object(asked), "owner_words": "这个上限要问问算力配额"})  # As member_asks hand_on_lead keeps them.
        deliveries.save_delivery(deliveries.delivery_path(self.state, self.lead_a, "web-more"), {
            "status": "read", "text": "并发按三组算", "topic_id": self.lead_a, "chat_id": CHAT, "job_key": key, "mid": "web-more",
            "saved_at": time.time(), "requeue": {"text": "并发按三组算", "sender_id": self.app.runtime.owner_open_id}})
        prompt = find_job_record(self.state, self.peer(key, ask="上限多少", back=True)["data"]["job_key"])["prompt_text"]
        self.assertRegex(prompt, r"(?s)> 这个上限要问问算力配额.*> 并发按三组算")
        self.assertNotIn("[Bridge 唤醒]", prompt)

    def continuation(self, member):
        """The 协作 continuation queued in ``member``: its job."""
        [job] = [job for job in self.queued() if job.topic_id == member]
        return job

    def test_a_member_topics_ask_goes_back_to_it_end_to_end(self):
        key = self.lead_turn("om_a9")
        member = self.member_asked(key)
        answer = self.peer(key, ask="配额上限能给多少？", back=True)
        self.assertTrue(answer["ok"], answer)
        self.assertIn("交回 T31", answer["text"])
        mid = answer["data"]["job_key"]
        self.assertIn("交回话题 T31", find_job_record(self.state, mid)["prompt_text"])
        [linked] = records.records(self.state)
        self.assertEqual(([ask["handover"] for ask in linked["asks"]], linked["integrator"]["key"]),
                         ([f"{key}:peer:{self.pid_b}"], member))
        self.queued()

        # A's turn ends: the member's ask is taken on to B (open, B's chip on its receipt), not answered.
        upsert_job_record(self.state, key, status="done", verified_reply_authorized=True)
        with mock.patch.object(butler_asks, "saved_reply", return_value="已直接找算力配额负责人"):
            member_asks.answered(self.app, SimpleNamespace(message_id=key, job_id=find_job_record(self.state, key)["job_id"]), self.ctx)
        asked = read_object(butler_asks.lead_record_path(self.state, "om_m1"))
        self.assertEqual(asked["lifecycle"], "running")
        self.assertIn("已直接转给专项「算力配额」负责人", asked["status_receipts"][-1]["line"])
        self.assertIn("对方答完会交回这里", asked["status_receipts"][-1]["line"])
        self.assertEqual([tp["job_key"] for tp in asked["target_projects"]], [mid])

        self.finish(mid)
        job = self.continuation(member)
        self.assertIn("[Bridge 交回]", job.user_text)
        self.assertIn("请别的专项负责人答复或处理的事", job.user_text)
        self.assertIn("200 QPS", job.user_text)
        self.assertEqual(self.replies(), [])  # Not into A's inbox.
        self.assertEqual(read_object(butler_asks.lead_record_path(self.state, "om_m1"))["lifecycle"], "done")

    def test_the_hand_back_is_linked_before_the_other_turn_is_queued(self):
        key = self.lead_turn("om_a14")
        self.member_asked(key)
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        real, seen = app.submission.enqueue_chat_job, []

        def enqueue(*args, **kwargs):
            seen.append([ask["handover"] for record in records.records(self.state) for ask in record["asks"]])
            return real(*args, **kwargs)
        with mock.patch.object(app.submission, "enqueue_chat_job", side_effect=enqueue):
            self.assertTrue(self.peer(key, ask="配额上限能给多少？", back=True)["ok"])
        self.assertEqual(seen, [[f"{key}:peer:{self.pid_b}"]])

    def test_a_turn_that_is_not_queued_ends_the_hand_back_it_linked(self):
        key = self.lead_turn("om_a15")
        member = self.member_asked(key)
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(app.submission, "enqueue_chat_job", return_value=None):
            with self.assertRaisesRegex(ValueError, "没有提交"):
                self.peer(key, ask="配额上限能给多少？", back=True)
        [record] = records.records(self.state)
        self.assertEqual(record["state"], collab.CANCELLED)
        self.assertTrue(any("没有提交给对方" in text and "没有交回结论" in text for text in self.said_to(member)))

    def said_to(self, topic):
        return [call.args[2] for call in self.app.messenger.send_message.call_args_list]

    def stopped_before_queueing(self, key):
        """A Bridge that stopped after the call of ``key`` linked its member topic's hand-back and before the other lead's turn
        was queued, longer than butler_asks.SENDING_SECONDS ago, with no turn's end reconciling it since."""
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(app.submission, "enqueue_chat_job", side_effect=SystemExit("stopped")):
            with self.assertRaises(SystemExit):
                self.peer(key, ask="配额上限能给多少？", back=True)
        record = self.ask_record(key)
        self.assertEqual(record["state"], "sending")
        write_json(butler_asks.record_path(self.state, record["job_key"]),
                   {**record, "at": time.time() - butler_asks.SENDING_SECONDS - 1})
        [linked] = records.records(self.state)
        self.assertEqual((linked["state"], [ask["handover"] for ask in linked["asks"]]), (collab.OPEN, [f"{key}:peer:{self.pid_b}"]))

    def test_the_same_turn_calling_again_past_a_stopped_bridges_time_sends_it_onto_the_same_hand_back(self):
        key = self.lead_turn("om_a19")
        member = self.member_asked(key)
        self.stopped_before_queueing(key)
        again = self.peer(key, ask="配额上限能给多少？", back=True)
        self.assertNotIn("duplicate", again["data"], again)
        self.assertIn("交回 T31", again["text"])
        mid = again["data"]["job_key"]
        self.assertEqual([job.message_id for job in self.queued()], [mid])
        self.assertEqual(self.ask_record(key)["state"], "sent")
        [linked] = records.records(self.state)  # The one linked before the Bridge stopped, not a second.
        self.assertEqual((linked["state"], len(linked["asks"])), (collab.OPEN, 1))
        self.finish(mid)
        self.assertIn("200 QPS", self.continuation(member).user_text)

    def test_the_same_turn_calling_again_past_its_time_and_not_sending_ends_that_hand_back(self):
        key = self.lead_turn("om_a20")
        member = self.member_asked(key)
        self.stopped_before_queueing(key)
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(app.submission, "precheck", return_value="模型额度用完了"):
            with self.assertRaisesRegex(ValueError, "没有提交：模型额度用完了"):
                self.peer(key, ask="配额上限能给多少？", back=True)
        self.assertEqual(self.ask_record(key), {})
        self.assertEqual(records.records(self.state)[0]["state"], collab.CANCELLED)
        self.assertTrue(any("没有提交给对方" in text for text in self.said_to(member)))

    def retried_after_its_hand_back_ended(self, key, member):
        """The same turn calls again for the same project after its first call's hand-back ended: not linked, the answer
        promised to the inbox; the other lead answers. The cross-project replies in A's inbox then."""
        again = self.peer(key, ask="配额上限能给多少？", back=True)
        self.assertIn("没能约好把结论直接交回话题 T31", again["text"])
        self.finish(again["data"]["job_key"])
        self.assertEqual([job for job in self.queued() if job.topic_id == member], [])
        replies = self.replies()
        self.assertEqual(len(replies), 1, "the answer came neither to the member topic nor to the inbox")
        self.assertIs(self.ask_record(key)["hand_back"]["linked"], False)
        return replies

    def test_the_same_project_again_after_a_turn_that_was_not_queued_answers_into_the_inbox(self):
        key = self.lead_turn("om_a22")
        member = self.member_asked(key)
        app = butler_projects.lead_target(self.env, projects.read_record(self.state, self.pid_b))[0]
        with mock.patch.object(app.submission, "enqueue_chat_job", side_effect=RuntimeError("队列写不进")):
            with self.assertRaisesRegex(ValueError, "没有提交"):
                self.peer(key, ask="配额上限能给多少？", back=True)
        self.assertEqual(records.records(self.state)[0]["state"], collab.CANCELLED)
        [reply] = self.retried_after_its_hand_back_ended(key, member)
        self.assertIn("200 QPS", reply["text"])

    def test_the_same_project_again_after_reconciling_ended_its_hand_back_answers_into_the_inbox(self):
        key = self.lead_turn("om_a23")
        member = self.member_asked(key)
        self.stopped_before_queueing(key)
        butler_asks.reconcile_waiting(self.app, self.ctx, kinds=butler_asks.CROSS_TARGETS)  # Before the turn calls again.
        self.assertEqual(records.records(self.state)[0]["state"], collab.CANCELLED)
        [reply] = self.retried_after_its_hand_back_ended(key, member)
        self.assertIn("200 QPS", reply["text"])

    def test_a_hand_back_that_ended_is_not_promised_to_the_lead(self):
        """The member topic's hand-back ended (the first lead's turn failed): a second lead's answer comes to the inbox, and
        the tool's answer says so all through."""
        key = self.lead_turn("om_a21")
        self.member_asked(key)
        self.finish(self.peer(key, ask="配额上限能给多少？", back=True)["data"]["job_key"], text="", status="failed")
        pid_c = self.start("proj-c", project=True, title="数据平台")["data"]["project_id"]
        answer = self.peer(key, pid=pid_c, ask="数据平台那边的口径？", back=True)
        self.assertIn("没能约好把结论直接交回话题 T31", answer["text"])
        self.assertNotIn("自动交回", answer["text"])
        self.assertNotIn("要到这个话题里看", answer["text"])

    def test_stopping_another_turn_of_the_other_lead_leaves_the_hand_back_waiting(self):
        key = self.lead_turn("om_a16")
        member = self.member_asked(key)
        mid = self.peer(key, ask="配额上限能给多少？", back=True)["data"]["job_key"]
        self.queued()
        # The owner stops a turn of B's own on its page: B's peer turn still answers, and the answer comes back.
        self.assertEqual(self.app.collab.stop_topic(self.ctx, CHAT, self.lead_b, by="web"), 0)
        self.assertEqual(self.app.collab.stop_topic(self.ctx, CHAT, self.lead_b, by="owner"), 0)
        self.assertEqual(records.records(self.state)[0]["state"], collab.OPEN)
        self.finish(mid)
        self.assertIn("200 QPS", self.continuation(member).user_text)

    def test_a_failed_turn_says_why_in_the_topic_without_a_continuation(self):
        key = self.lead_turn("om_a10")
        member = self.member_asked(key)
        mid = self.peer(key, ask="配额上限能给多少？", back=True)["data"]["job_key"]
        self.queued()
        self.finish(mid, text="", status="failed")
        self.assertEqual([job for job in self.queued() if job.topic_id == member], [])
        [line] = [text for text in self.said_to(member) if "没有交回结论" in text]
        self.assertIn("负责人（算力配额）", line)
        self.assertNotIn("（（", line)
        self.assertNotIn("））", line)
        self.assertEqual(records.records(self.state)[0]["state"], collab.CANCELLED)

    def test_two_member_topics_asks_in_one_turn_link_neither(self):
        key = self.lead_turn("om_a17")
        self.member_asked(key, number=51, ask_key="om_m51")
        self.member_asked(key, number=52, ask_key="om_m52")
        answer = self.peer(key, ask="替 T51 问配额上限", back=True)
        self.assertIn(project_peers.NOT_LINKED, answer["text"])
        self.assertEqual(records.records(self.state), [])
        self.queued()
        self.finish(answer["data"]["job_key"])
        self.assertEqual([job for job in self.queued() if job.topic_id != self.lead_a], [])
        [reply] = self.replies()  # The lead hands it on itself.
        self.assertIn("200 QPS", reply["text"])

    def test_a_topics_ask_the_butler_hands_to_a_lead_goes_back_to_the_topic(self):
        topic = "cd" * 16
        write_topic(self.state, topic_id=topic, chat_id=CHAT, topic_number=44, title="订单迁移", harness_id="claude",
                    workspace_name="main-space", workdir="/absolute/main", root_id="")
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
        sent = butler_projects.TOOLS["project_send"](self.env, Request("s1", "project_send",
                                                                       {"pid": self.pid_b, "text": "能不能扩容？"}, handed, 0.0))
        self.assertTrue(sent["ok"], sent)
        [linked] = records.records(self.state)
        self.assertEqual(([ask["handover"] for ask in linked["asks"]], linked["integrator"]["key"]), (["om_t1"], topic))
        self.assertIn("T44 发起的征询", find_job_record(self.state, sent["data"]["job_key"])["prompt_text"])
        self.queued()

        upsert_job_record(self.state, handed, status="done", verified_reply_authorized=True)  # The butler's turn ended.
        self.finish(sent["data"]["job_key"])
        self.assertIn("200 QPS", self.continuation(topic).user_text)
        self.assertEqual(read_object(butler_asks.record_path(self.state, "om_t1"))["lifecycle"], "done")

    def test_a_hand_back_that_ended_is_refused_for_the_next_lead_and_the_butler_is_told(self):
        """The butler hands one topic's ask to B, then to C: B failed it first and the 协作 ended, so C's answer has nowhere to
        go back to; the butler's tool says so instead of promising it."""
        flow = self.app.collab
        topic = "ef" * 16
        write_topic(self.state, topic_id=topic, chat_id=CHAT, topic_number=47, title="订单迁移", harness_id="claude",
                    workspace_name="main-space", workdir="/absolute/main", root_id="")
        root = {"message_id": "om_t47", "job_key": "om_t47", "job_id": 47, "words": "问问两个专项"}
        self.assertIn("collab", flow.hand_back(self.ctx, CHAT, root=root, integrator=topic, helper=self.lead_b, text="问 B",
                                               handover="ask-b"))
        flow.handover_settled(self.ctx, CHAT, handover="ask-b", helper=self.lead_b, reason="已取消")
        pid_c = self.start("proj-c", project=True, title="数据平台")["data"]["project_id"]
        lead_c = projects.read_record(self.state, pid_c)["lead_topic_id"]
        found = flow.hand_back(self.ctx, CHAT, root=root, integrator=topic, helper=lead_c, text="问 C", handover="ask-c")
        self.assertEqual(found, {"refused": collab_flow.HAND_BACK_OVER})
