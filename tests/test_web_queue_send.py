"""网页端运行中排队式发送、单条撤回与待执行队列轮次同步 (data contract v72)."""
from __future__ import annotations

import dataclasses
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from support.fake_backends import codex_context
from support.records import write_job, write_topic

from covey.app.clicks.task_controls import TaskControls
from covey.app.runtime import job_stage
from covey.core import projects
from covey.core.history_storage import append_history
from covey.core.jobs import BridgeReplyJob
from covey.core.state import write_json
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import T0, TOPIC, WebCase, at


def make_live_job(job_id: int, message_id: str, *, topic_id: str = TOPIC, started: bool = False,
                  cancelled_before_start: bool = False, steer_target: int = 0):
    return SimpleNamespace(
        job_id=job_id,
        message_id=message_id,
        topic_id=topic_id,
        chat_id=CHAT,
        execution_started=started,
        cancelled_before_start=cancelled_before_start,
        cancel_event=threading.Event(),
        answer_finalized=False,
        backend_control=object() if started else None,
        steer_target_job_id=steer_target,
    )


class WebQueueSendOpsTest(WebCase):
    def setUp(self):
        super().setUp()
        self.app.steering = SimpleNamespace(steer_stage=job_stage, deliver_steer=self.app.deliver)
        self.cancel_result = True
        self.cancel_calls = []

        def fake_cancel(ctx, action, chat, message, others=0, operator="", queued_only=False):
            self.cancel_calls.append((action, queued_only))
            if self.cancel_result:
                self.app.stopped.append(action)
            return self.cancel_result

        self.app.controls = SimpleNamespace(cancel_reply_job_from_card=fake_cancel)
        orig_enqueue = self.app.enqueue

        def enqueue_with_target(ctx, content, chat, message, **fields):
            job = orig_enqueue(ctx, content, chat, message, **fields)
            existing = self.jobs.get(ctx.topic_id, [])
            job.steer_target_job_id = existing[-1].job_id if existing else 0
            return job

        self.app.submission = SimpleNamespace(event_context=self.app.event_context, enqueue_chat_job=enqueue_with_target)

    def test_say_delivery_queue_skips_steer_and_enqueues_behind_running_job(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("say", 1, "op-q1", TOPIC, text="下一轮再改文档", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q1", "下一轮再改文档")])
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "已排到下一轮，将在 #4 结束后执行")

    def test_say_delivery_queue_on_idle_topic_starts_immediately(self):
        self.topic(status="done")
        self.web.op("say", 1, "op-q2", TOPIC, text="马上执行", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q2", "马上执行")])
        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已开下一轮"))

    def test_say_default_delivery_still_steers_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("say", 1, "op-s1", TOPIC, text="这一轮顺便加日志")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [(4, "web-op-s1", "这一轮顺便加日志")])
        self.assertEqual(self.app.queued, [])

    def test_say_rejects_unknown_delivery(self):
        self.topic(status="done")
        self.web.op("say", 1, "op-bad", TOPIC, text="你好", delivery="instant")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("不支持", self.web.acks[0]["message"])

    def test_stop_with_job_id_withdraws_only_queued_job_without_stopping_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-op-q", started=False, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("stop", 1, "op-w1", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "已撤回排队的任务 #5")
        self.assertEqual(len(self.cancel_calls), 1)
        action, queued_only = self.cancel_calls[0]
        self.assertEqual((action["job_id"], action["message_id"], queued_only), ("5", "web-op-q", True))

    def test_stop_with_job_id_refuses_already_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("stop", 1, "op-w2", TOPIC, job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("已经开始执行", self.web.acks[0]["message"])
        self.assertEqual(self.cancel_calls, [])

    def test_stop_with_job_id_is_idempotent_when_already_cancelled_before_start(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-op-q", started=False, cancelled_before_start=True, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("stop", 1, "op-w3", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "排队任务 #5 已经撤回"))
        self.assertEqual(self.cancel_calls, [])


class TaskControlsQueuedOnlyTest(unittest.TestCase):
    def _controls(self, job):
        recorded = []
        closed = []
        left = []
        runtime = SimpleNamespace(
            jobs=SimpleNamespace(find=lambda jid, mid="": job if jid == job.job_id else None),
            log=lambda msg: None,
        )
        cards = SimpleNamespace(
            leave_streaming=lambda ctx, j: left.append(j.job_id),
            show_stopping=lambda ctx, j: False,
            render_stream_status=lambda *a, **k: "",
            update_job_streaming_reply=lambda *a, **k: False,
        )
        controls = TaskControls(
            SimpleNamespace(voice=SimpleNamespace(key=lambda *parts: ":".join(parts))),
            runtime=runtime,
            messenger=SimpleNamespace(reply=lambda *a, **k: None),
            cards=cards,
            questions=SimpleNamespace(),
            artifacts=SimpleNamespace(),
            models=SimpleNamespace(),
            steering=SimpleNamespace(close_task_controls=lambda *a, **k: None),
            record_job_state=lambda ctx, j, status, msg="": recorded.append((j.job_id, status, msg)),
        )
        controls.close_unstarted_job = lambda ctx, j, *a, **k: closed.append(j.job_id)
        return controls, recorded, closed, left

    def test_queued_only_cancels_unstarted_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(job_id=12, user_text="下一轮", chat_id=CHAT, message_id="web-q12",
                                 timeout=60, topic_id=TOPIC)
            controls, recorded, closed, left = self._controls(job)

            ok = controls.cancel_reply_job_from_card(
                ctx, {"job_id": "12", "message_id": "web-q12", "by": "web"}, CHAT, "web-stop1", queued_only=True
            )
            self.assertTrue(ok)
            self.assertTrue(job.cancelled_before_start)
            self.assertTrue(job.cancel_event.is_set())
            self.assertEqual(left, [12])
            self.assertEqual(closed, [12])
            self.assertEqual(recorded, [(12, "cancelled", "已取消排队，未执行")])

    def test_queued_only_refuses_started_job_without_setting_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(job_id=12, user_text="在跑", chat_id=CHAT, message_id="web-q12",
                                 timeout=60, topic_id=TOPIC)
            job.execution_started = True
            controls, recorded, closed, left = self._controls(job)

            ok = controls.cancel_reply_job_from_card(
                ctx, {"job_id": "12", "message_id": "web-q12", "by": "web"}, CHAT, "web-stop2", queued_only=True
            )
            self.assertFalse(ok)
            self.assertFalse(job.cancelled_before_start)
            self.assertFalse(job.cancel_event.is_set())
            self.assertEqual((recorded, closed, left), ([], [], []))


class WebQueueCollectAndPairingTest(WebCase):
    def setUp(self):
        super().setUp()
        self._pushed_turns = {}
        self._step = 0

    def _topic_and_turns(self):
        self._step += 10
        self.sync.push_once(T0 + self._step)
        topic = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == TOPIC)
        last_seq = int(topic.get("last_seq") or 0)
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == TOPIC:
                self._pushed_turns[item["data"]["seq"]] = item["data"]
        for seq in list(self._pushed_turns):
            if seq > last_seq:
                del self._pushed_turns[seq]
        ordered = [self._pushed_turns[seq] for seq in sorted(self._pushed_turns)]
        return topic, ordered

    def test_queued_jobs_stay_out_of_running_turn_and_align_when_executed(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "排队测试"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        # Stage 1: Job 1 running, Job 2 & Job 3 queued behind Job 1
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "任务二（排队）", {"message_id": "web-q2"})
        append_history(hpath, "user", "任务三（排队）", {"message_id": "web-q3"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="queued", user_text="任务二（排队）", steer_target_job_id=1, model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="queued", user_text="任务三（排队）", steer_target_job_id=2, model="opus")

        topic, turns = self._topic_and_turns()
        self.assertEqual([(q["job_id"], q["message_id"], q["text"]) for q in topic.get("queued_jobs", [])], [
            ("2", "web-q2", "任务二（排队）"),
            ("3", "web-q3", "任务三（排队）"),
        ])
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "", "running"),
        ])

        # Stage 2: Job 2 is withdrawn before starting
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="cancelled", never_started=True, status_message="已取消排队，未执行",
                  user_text="任务二（排队）", steer_target_job_id=1, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertEqual([q["job_id"] for q in topic.get("queued_jobs", [])], ["3"])
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "任务一"),
            (2, "agent", ""),
        ])

        # Stage 3: Job 1 finishes and Job 3 starts running
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="running", user_text="任务三（排队）", steer_target_job_id=2, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "任务一答复", "done"),
            (3, "owner", "任务三（排队）", "done"),
            (4, "agent", "", "running"),
        ])

        # Stage 4: Job 3 finishes
        append_history(hpath, "assistant", "任务三答复", {"job_id": 3})
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="done", user_text="任务三（排队）", steer_target_job_id=2, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "任务一答复", "done"),
            (3, "owner", "任务三（排队）", "done"),
            (4, "agent", "任务三答复", "done"),
        ])

    def test_supplement_stays_with_first_turn_while_queued_job_moves_after_it(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "补充与排队共存"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "补一句给任务一", {"message_id": "web-s1"})
        append_history(hpath, "user", "任务二排队", {"message_id": "web-q2"})
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        append_history(hpath, "assistant", "任务二答复", {"job_id": 2})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="任务二排队", steer_target_job_id=1, model="opus")

        _, turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "任务一"),
            (2, "owner", "补一句给任务一"),
            (3, "agent", "任务一答复"),
            (4, "owner", "任务二排队"),
            (5, "agent", "任务二答复"),
        ])

    def test_lead_internal_wakeup_is_not_exposed_in_queued_jobs(self):
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "title": "测试专项", "goal": "验证",
            "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1")
        write_job(self.state, "kl1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="m-lead",
                  status="running", user_text="整理进度", model="opus")
        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="lead-wake-1",
                  status="queued", user_text="成员回执", model="opus")
        self.sync.push_once(T0 + 20)
        lead = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == LEAD)
        self.assertNotIn("queued_jobs", lead)

    def test_queued_turn_with_supplement_keeps_stable_order_before_and_after_completion(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "排队轮再收补充"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "任务二排队", {"message_id": "web-q2"})
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        append_history(hpath, "user", "给任务二的补充", {"message_id": "web-s2"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="running", user_text="任务二排队", steer_target_job_id=1, model="opus")

        _, running_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in running_turns[:4]], [
            (1, "owner", "任务一"),
            (2, "agent", "任务一答复"),
            (3, "owner", "任务二排队"),
            (4, "owner", "给任务二的补充"),
        ])

        append_history(hpath, "assistant", "任务二答复", {"job_id": 2})
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="任务二排队", steer_target_job_id=1, model="opus")
        _, done_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in done_turns], [
            (1, "owner", "任务一"),
            (2, "agent", "任务一答复"),
            (3, "owner", "任务二排队"),
            (4, "owner", "给任务二的补充"),
            (5, "agent", "任务二答复"),
        ])

    def test_over_twenty_queued_jobs_keeps_fifo_head_exposes_total_and_hides_all_from_turns(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "超长排队"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="主任务", model="opus")
        for idx in range(2, 25):
            mid = f"web-q{idx}"
            append_history(hpath, "user", f"排队第 {idx} 条", {"message_id": mid})
            write_job(self.state, f"k{idx}", topic_id=TOPIC, chat_id=CHAT, job_id=idx, message_id=mid,
                      status="queued", user_text=f"排队第 {idx} 条", steer_target_job_id=idx - 1, model="opus")

        topic, turns = self._topic_and_turns()
        self.assertEqual(len(topic.get("queued_jobs", [])), 20)
        self.assertEqual(topic["queued_jobs"][0]["job_id"], "2")
        self.assertEqual(topic["queued_jobs"][-1]["job_id"], "21")
        self.assertEqual(topic.get("queued_total"), 23)
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "主任务"),
            (2, "agent", ""),
        ])

    def test_lead_queued_job_stays_after_previous_reply_before_and_after_dispatch(self):
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "title": "测试专项", "goal": "验证",
            "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1")
        hpath = self.state / "topics" / LEAD / "history.jsonl"
        append_history(hpath, "user", "第一句", {"message_id": "lm1", "time": at(0)})
        append_history(hpath, "user", "排队第二句", {"message_id": "web-lq2", "time": at(5)})
        append_history(hpath, "assistant", "第一句答复", {"job_id": 1, "time": at(20)})
        write_job(self.state, "kl1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="lm1",
                  status="done", user_text="第一句", model="opus", timings={"backend_started": T0}, updated_at=at(20))
        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="web-lq2",
                  status="queued", user_text="排队第二句", steer_target_job_id=1, model="opus",
                  timings={"queued": T0 + 5}, updated_at=at(21))

        self.sync.push_once(T0 + 22)
        turns_before = sorted(
            [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == LEAD],
            key=lambda item: item["seq"],
        )
        self.assertEqual([(t["role"], t["body"]) for t in turns_before[:3]], [
            ("owner", "第一句"),
            ("agent", "第一句答复"),
            ("owner", "排队第二句"),
        ])

        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="web-lq2",
                  status="running", user_text="排队第二句", steer_target_job_id=1, model="opus",
                  timings={"queued": T0 + 5, "dispatched": T0 + 20}, updated_at=at(23))
        self.sync.push_once(T0 + 24)
        latest_by_seq = {}
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == LEAD:
                latest_by_seq[item["data"]["seq"]] = item["data"]
        turns_after = [latest_by_seq[seq] for seq in sorted(latest_by_seq)]
        self.assertEqual([(t["role"], t["body"]) for t in turns_after[:3]], [
            ("owner", "第一句"),
            ("agent", "第一句答复"),
            ("owner", "排队第二句"),
        ])

    def test_withdrawn_queued_job_does_not_attach_unstarted_words_to_previous_turn(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "撤回不误挂"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        append_history(hpath, "user", "被撤回的排队消息", {"message_id": "web-q2"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="主任务", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="cancelled", never_started=True, status_message="已取消排队，未执行",
                  user_text="被撤回的排队消息", steer_target_job_id=1, model="opus")

        _, turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "主任务"),
        ])
