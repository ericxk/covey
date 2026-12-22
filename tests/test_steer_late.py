"""发出去以后一直没确认的补充，后来才知道结果（app/steer/steering.py watch_steer、_settled_late）：送到了，网页那句话的历史和操作号
补上；没送到，用户的话另排一轮，只排一次。绑定到页面上那一轮的（core/deliveries.py ``bound``）和用户停掉那一轮的不另排，只说一声。"""

from __future__ import annotations

import gzip
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from support.records import run_files
from support.state_db import db_home, file_home
from test_steer_handed import HandedCase

from covey.app.project import project_loop
from covey.app.turns import detached
from covey.cards.steer_receipts import CHECK_KIND
from covey.core import deliveries, history_storage, jobs, projects, web_sync
from covey.core import run_dir as rd
from covey.core.deliveries import read_delivery, save_delivery, update_delivery
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.steer import SteerRefused, SteerUncertain

OP = "op-late-1"
WEB = web_sync.PREFIX + OP  # The message id of the page's operation ``OP`` (app/web/web_ops.py say).
WORDS = "把日志级别也调低"
PAGE = {"text": WORDS, "prompt": "NEXT：" + WORDS, "topic": True, "sender_id": "ou_user"}


class LateCase(HandedCase):
    def setUp(self):
        super().setUp()
        self.runs = run_files(self.root / "run", folders=(rd.INBOX, rd.ACKS))
        self.app.runtime.shutdown = mock.Mock(wrap=self.app.runtime.shutdown)
        self.app.runtime.shutdown.wait.return_value = False  # The watcher looks again at once.
        self.app.runtime.shutdown.is_set.return_value = False

    def unconfirmed(self, mid=WEB, **requeue):
        """The page's words sent to the running turn, whose runner did not answer in time: the message id's op."""
        op = rd.post(self.runs / rd.INBOX, {"kind": "steer", "text": WORDS})
        self.control.steer.side_effect = SteerUncertain("暂未确认送达", op=op, run_dir=self.runs)
        with self.assertRaises(SteerUncertain):
            self.app.steering.deliver_steer(self.ctx_topic, self.running, "STEER：" + WORDS, mid, shown=WORDS,
                                            requeue={**PAGE, **requeue})
        self.assertEqual(read_delivery(self.path(mid))["status"], "uncertain")
        return op

    def watch(self, mid=WEB):
        with self.synchronous():
            self.app.steering.watch_steer(self.ctx_topic, self.path(mid))

    def never_taken(self, op):
        rd.ack(self.runs, op, False, "当前任务已结束", refused=True)

    def rows(self, mid=WEB):
        text = self.ctx_topic.history_path.read_text(encoding="utf-8") if self.ctx_topic.history_path.exists() else ""
        return [row for row in map(json.loads, text.splitlines()) if row.get("message_id") == mid]

    def record(self):
        return find_job_record(self.ctx_topic.state_dir, self.running.message_id)


class NotTakenTest(LateCase, unittest.TestCase):
    def test_words_found_not_taken_become_a_turn_of_their_own_once(self):
        """旧版：回执改成“没送到”就完了，网页上已经说“没有重发”，用户的话没人接着做。"""
        self.never_taken(self.unconfirmed())
        self.watch()
        again, = self.others()
        self.assertEqual((again.user_text, again.prompt_text, again.topic_id), (WORDS, "NEXT：" + WORDS, self.running.topic_id))
        self.assertEqual(find_job_record(self.ctx_topic.state_dir, again.message_id).get("source_op"), OP)  # The page finds its bubble by it.
        self.watch()  # A second watcher (the same operation run again), then the turn's own end: nothing more.
        self.ended()
        detached.queue_lost(self.app, self.running, self.ctx)
        self.assertEqual(self.others(), [again])
        self.assertEqual([line for line in self.lines() if "没赶上" in line], [])

    def test_the_same_operation_run_again_opens_no_second_turn(self):
        """补充已另排一轮，网页那次操作又重做（Bridge 重启、确认没写回）：认出是同一条，不再送、不再排。"""
        self.never_taken(self.unconfirmed())
        self.watch()
        again, = self.others()
        self.control.steer.reset_mock(side_effect=True)
        saved = self.app.steering.deliver_steer(self.ctx_topic, self.running, "STEER：" + WORDS, WEB, shown=WORDS, requeue=PAGE)
        self.assertEqual(saved.get("requeue_state"), "queued")
        self.control.steer.assert_not_called()
        self.assertEqual(self.others(), [again])

    def test_words_bound_to_the_turn_on_the_page_open_no_turn_and_are_said_to_be_lost(self):
        self.never_taken(self.unconfirmed(bound=True))
        self.watch()
        self.assertEqual(self.others(), [])
        self.assertEqual(len([line for line in self.lines() if "没赶上" in line]), 1)
        self.assertEqual(read_delivery(self.path(WEB))["status"], "refused")

    def test_the_owners_stop_opens_no_turn(self):
        for status in ("cancel_requested", "cancelled"):
            with self.subTest(status):
                op = self.unconfirmed(WEB + status)
                upsert_job_record(self.ctx_topic.state_dir, self.running.message_id, status=status)
                self.never_taken(op)
                self.watch(WEB + status)
                self.assertEqual(self.others(), [])
                self.assertNotIn("requeue_next", read_delivery(self.path(WEB + status)))

    def test_a_stop_on_its_way_opens_no_turn(self):
        """用户点了“停止”，任务进程还没来得及把“正在停”写进记录：这几秒里才知道补充没送到，也不能替他又开一轮。"""
        number = str(self.running.job_id)
        for how, stop, undo in (
                ("sent to its task runner", lambda: self.app.runtime.stops_sent.add(number),
                 lambda: self.app.runtime.stops_sent.discard(number)),
                ("up on the job here", self.running.cancel_event.set, self.running.cancel_event.clear),
                ("who stopped it is saved", lambda: upsert_job_record(
                    self.ctx_topic.state_dir, self.running.message_id, cancel_requested_by="web"),
                 lambda: upsert_job_record(self.ctx_topic.state_dir, self.running.message_id, cancel_requested_by=""))):
            with self.subTest(how):
                mid = WEB + how[:4]
                op = self.unconfirmed(mid)
                stop()
                self.never_taken(op)
                self.watch(mid)
                undo()
                self.assertEqual(self.others(), [])
                self.assertNotIn("requeue_next", read_delivery(self.path(mid)))
                self.assertEqual(len([line for line in self.lines() if "没赶上" in line]), 1)
                self.app.messenger.reply.reset_mock()

    def test_a_turn_the_bridge_itself_stopped_still_opens_one(self):
        op = self.unconfirmed()
        self.running.cancel_event.set()
        self.running.hung_stop = {"quiet": 600, "waiting": 1}  # It hung: nobody stopped it (app/butler/unstick.py).
        self.never_taken(op)
        self.watch()
        self.assertEqual(len(self.others()), 1)

    def test_words_that_could_not_be_queued_are_not_tried_again(self):
        """另排一轮被拒（模型用不了）并说过一次以后，第二个盯着的线程醒来不再排、不再说。"""
        self.never_taken(self.unconfirmed())
        with mock.patch.object(self.app.steering, "enqueue_chat_job", return_value=None) as queue:
            self.watch()
            self.watch()
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(self.others(), [])
        self.assertIs(read_delivery(self.path(WEB))["requeue_next"], False)
        self.assertEqual(len(self.lines()), 1)
        self.watch()  # The model works again: still not tried again by itself.
        self.assertEqual(self.others(), [])

    def test_words_held_for_a_question_stay_held(self):
        self.never_taken(self.unconfirmed())
        self.app.steering.hold = mock.Mock(return_value=True)
        self.watch()
        self.watch()
        record = read_delivery(self.path(WEB))
        self.assertEqual((record["requeue_state"], record["requeue_next"]), ("held", False))
        self.app.steering.hold.assert_called_once()
        self.assertEqual(self.others(), [])

    def test_words_a_check_found_not_taken_are_left_to_who_checked(self):
        """用户先点了“查送达状态”，回执已经告诉他没送到、要不要重排由他点：后台不再偷偷另开一轮。"""
        self.never_taken(self.unconfirmed())
        with self.synchronous():
            self.app.steering.steer_receipt_action(self.ctx_topic, "oc_chat", CHECK_KIND,
                                                   {"token": read_delivery(self.path(WEB))["token"]}, "om_click")
        self.assertEqual(read_delivery(self.path(WEB))["status"], "refused")
        self.watch()
        self.assertEqual(self.others(), [])
        self.assertNotIn("requeue_next", read_delivery(self.path(WEB)))

    def test_a_task_runner_only_marks_them_for_its_bridge(self):
        self.never_taken(self.unconfirmed())
        with mock.patch.object(type(self.app.runtime), "in_runner", new_callable=mock.PropertyMock, return_value=True):
            self.watch()
        self.assertEqual(self.others(), [])
        self.assertIs(read_delivery(self.path(WEB)).get("requeue_next"), True)
        detached.queue_lost(self.app, self.running, self.ctx)
        self.assertEqual(len(self.others()), 1)

    def test_words_still_unconfirmed_when_the_watch_ends_stay_so(self):
        self.unconfirmed()
        with self.synchronous():
            self.app.steering.watch_steer(self.ctx_topic, self.path(WEB), seconds=0.05)
        self.assertEqual((read_delivery(self.path(WEB))["status"], self.others(), self.rows()), ("uncertain", [], []))


class OneWatcherTest(LateCase, unittest.TestCase):
    """一条补充只由一个线程盯着。"""

    def setUp(self):
        super().setUp()
        self.threads = []
        started = mock.patch("covey.app.steer.steering.background.start", side_effect=lambda _, fn, *a: self.threads.append((fn, a)))
        started.start()
        self.addCleanup(started.stop)

    def look(self, mid=WEB, **kwargs):
        self.app.steering.watch_steer(self.ctx_topic, self.path(mid), **kwargs)

    def run_next(self):
        fn, args = self.threads.pop(0)
        fn(*args)

    def test_asked_for_again_no_second_thread_starts(self):
        self.unconfirmed()
        self.unconfirmed("web-op-other")
        for mid in (WEB, WEB, "web-op-other", WEB):
            self.look(mid)
        self.assertEqual(len(self.threads), 2)

    def test_asked_for_again_it_looks_for_longer(self):
        op = self.unconfirmed()
        self.look(seconds=0)
        self.look(seconds=60)
        rounds = iter(range(3))

        def wait(_):
            if next(rounds) == 2:
                rd.ack(self.runs, op, True)
            return False
        self.app.runtime.shutdown.wait.side_effect = wait
        self.run_next()
        self.assertEqual((read_delivery(self.path(WEB))["status"], len(self.rows())), ("sent", 1))

    def test_once_it_ended_the_same_words_can_be_watched_again(self):
        op = self.unconfirmed()
        self.look(seconds=0)
        self.run_next()  # The time to look was up.
        self.look()
        self.assertEqual(len(self.threads), 1)
        with mock.patch("covey.app.steer.steering.reconcile", side_effect=OSError("disk")), self.assertRaises(OSError):
            self.run_next()  # It failed.
        self.look()
        self.never_taken(op)
        with mock.patch.object(self.app.steering, "_settled_late") as settled:
            settled.side_effect = lambda *args, **kwargs: self.look()  # The words sent again as the first watch does its last part.
            self.run_next()
        self.assertEqual(len(self.threads), 1)


class TakenTest(LateCase, unittest.TestCase):
    def test_two_that_find_them_taken_at_once_write_one_line(self):
        """两个线程同时发现话进去了：都先查历史、都没查到、都去写，页面上同一句话出现两遍。"""
        rd.ack(self.runs, self.unconfirmed(), True)
        record = deliveries.reconcile(self.path(WEB), read_delivery(self.path(WEB)))
        real, looked, both = history_storage.history_lines, [], threading.Event()

        def lines(path, newest_first=False):
            rows = list(real(path, newest_first))
            looked.append(path)
            if len(looked) > 1:
                both.set()
            both.wait(0.5)  # Both have looked before either writes: the window an unguarded look leaves open.
            yield from rows
        with mock.patch.object(history_storage, "history_lines", lines):
            threads = [threading.Thread(target=self.app.steering._web_words_in, args=(self.ctx_topic, record)) for _ in range(2)]
            for each in threads:
                each.start()
            for each in threads:
                each.join(30)
        self.assertEqual(len(self.rows()), 1)

    def test_the_pages_words_found_taken_get_their_history_line_and_operation(self):
        """网页那句话迟到才确认进了这一轮：历史里有它，任务记录认得它的操作号，页面上不再是一条对不上的气泡。"""
        rd.ack(self.runs, self.unconfirmed(), True)
        self.assertEqual(self.rows(), [])
        self.watch()
        self.watch()
        row, = self.rows()
        self.assertEqual((row["role"], row["content"], row["source_op"]), ("user", WORDS, OP))
        self.assertEqual(self.record()["source_ops"], [OP])
        self.assertEqual(self.others(), [])

    def test_words_the_task_runner_marked_read_first_get_theirs_too(self):
        """任务进程先把记录标成“已读”：盯结果的线程以前看到已经有结果就直接走了，历史和操作号都没补。"""
        self.unconfirmed()
        update_delivery(self.path(WEB), status="read", read_at=2.0)
        self.watch()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.record()["source_ops"], [OP])

    def test_a_feishu_message_found_taken_writes_no_line_of_the_pages(self):
        rd.ack(self.runs, self.unconfirmed("om_feishu_words"), True)
        self.watch("om_feishu_words")
        self.assertEqual(self.rows("om_feishu_words"), [])
        self.assertNotIn("source_ops", self.record())


class EndedTurnTest(LateCase, unittest.TestCase):
    def test_a_turn_taken_off_the_registry_takes_no_words_of_whoever_still_holds_it(self):
        """一轮注销时没走到“答案已定”（被停、异常退出），手里还拿着它的线程以前照样往里送：话进了已经结束的任务，没人读。"""
        told = []
        self.app.runtime.job_ended.append(lambda job: told.append(self.app.steering.steer_stage(job)))
        self.app.runtime.unregister_reply_job(self.running)
        self.assertEqual(told, ["ended"])  # Whoever is told of its end finds it ended.
        with self.assertRaises(SteerRefused):
            self.app.steering.deliver_steer(self.ctx_topic, self.running, "STEER：" + WORDS, WEB, shown=WORDS, requeue=PAGE)
        self.control.steer.assert_not_called()


class OwnerPresentTest(LateCase, unittest.TestCase):
    """发之前记下“用户在这一轮里”，没确认时留着；后来知道没送到就收回，除非还有别的话可能进了这一轮。"""

    def setUp(self):
        super().setUp()
        upsert_job_record(self.ctx_topic.state_dir, self.running.message_id, **{projects.OWNER_PRESENT: True})

    def test_found_not_taken_the_owner_was_not_in_that_turn(self):
        self.never_taken(self.unconfirmed(bound=True))
        self.watch()
        self.assertIs(self.record()[projects.OWNER_PRESENT], False)

    def test_other_words_that_may_have_gone_in_keep_it(self):
        op = self.unconfirmed(bound=True)
        self.unconfirmed("om_other_words")
        self.never_taken(op)
        self.watch()
        self.assertIs(self.record()[projects.OWNER_PRESENT], True)

    def test_found_after_the_turn_left_the_registry_its_record_says_so_too(self):
        op = self.unconfirmed(bound=True)
        self.app.runtime.unregister_reply_job(self.running)  # Only its record is left to take the mark back from.
        self.never_taken(op)
        self.watch()
        self.assertIs(self.record()[projects.OWNER_PRESENT], False)

    def test_a_record_that_names_only_its_key_is_enough(self):
        project_loop.owner_unsteered(self.ctx_topic.state_dir, {"key": self.running.message_id})
        self.assertIs(self.record()[projects.OWNER_PRESENT], False)


class ActiveDeliveryTest(unittest.TestCase):
    """``job_has_active_delivery``：文件和状态库两种存法答的一样。"""

    def look(self, state):
        def put(token, status, job="om_run", **extra):
            save_delivery(state / "interaction-deliveries" / (token + ".json"), {
                "token": token, "job_key": job, "job_id": 7, "topic_id": "t", "chat_id": "oc_chat", "text": "x", "status": status, **extra})

        def active(**kwargs):
            return deliveries.job_has_active_delivery(state, "om_run", **kwargs)
        self.assertFalse(active())
        put("a" * 16, "refused")
        put("b" * 16, "withdrawn")
        put("c" * 16, "sent", job="om_other")
        put("d" * 16, "sent", internal=True)
        self.assertFalse(active())
        for n, status in enumerate(("submitting", "held", "sent", "read", "uncertain")):
            with self.subTest(status):
                token = f"{n}" * 16
                put(token, status)
                self.assertTrue(active())
                self.assertFalse(active(exclude_token=token))
                self.assertFalse(active(since=4_000_000_000))  # Of a turn that began later.
                put(token, "refused")
        self.assertFalse(active())

    def test_in_files(self):
        self.look(file_home(self).state)

    def test_in_the_database(self):
        self.look(db_home(self).state)


class PageRecordsTest(unittest.TestCase):
    def test_two_supplements_stamped_at_once_both_stay(self):
        """两条网页补充同时落到一条任务记录：旧写法先读后写，后写的把先写的操作号盖掉，页面上那句话对不上号。文件和状态库两种存法都是。"""
        for home in (file_home, db_home):
            with self.subTest(home.__name__):
                self.stamped_at_once(home(self).state)

    def stamped_at_once(self, state):
        upsert_job_record(state, "om_run", job_id=7, topic_id="t", chat_id="oc_chat", status="running")
        ops = [f"op-{n}" for n in range(12)]
        start = threading.Barrier(len(ops))
        threads = [threading.Thread(target=lambda op=op: (start.wait(), jobs.stamp_source_op(state, "om_run", op, supplement=True)))
                   for op in ops]
        for each in threads:
            each.start()
        for each in threads:
            each.join(60)
        self.assertEqual(sorted(find_job_record(state, "om_run")["source_ops"]), sorted(ops))
        jobs.stamp_source_op(state, "om_run", "op-0", supplement=True)  # Once.
        self.assertEqual(len(find_job_record(state, "om_run")["source_ops"]), 12)
        jobs.stamp_source_op(state, "om_gone", "op-0", supplement=True)
        self.assertIsNone(find_job_record(state, "om_gone"))  # No record is made for a stamp.

    def test_a_line_is_looked_for_from_the_end_and_no_archive_is_unpacked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            archived = path.with_name("history.jsonl.archive") / "20261201-000000.jsonl.gz"
            archived.parent.mkdir()
            with gzip.open(archived, "wt", encoding="utf-8") as old:
                old.write(json.dumps({"role": "user", "message_id": "web-old", "content": "旧"}) + "\n")
            self.assertEqual(history_storage.history_files(path), [archived, path])
            self.assertFalse(history_storage.user_line_known(path.with_name("none.jsonl"), {"web-a"}))
            self.assertTrue(history_storage.user_line_known(path, {"web-old"}))  # Nothing newer is enough: it is read.
            append_history(path, "user", "先说的", {"message_id": "web-a"})
            for n in range(60):
                append_history(path, "assistant" if n % 2 else "user", f"第 {n} 行", {"message_id": f"om_{n}"})
            with mock.patch.object(history_storage.gzip, "open", side_effect=AssertionError("unpacked an archive")):
                self.assertTrue(history_storage.user_line_known(path, {"om_58", "web-zz"}))
                self.assertFalse(history_storage.user_line_known(path, {"om_59"}))  # The assistant's line.
                self.assertFalse(history_storage.user_line_known(path, {"web-a"}))  # Beyond the newest rows.
                self.assertTrue(history_storage.user_line_known(path, {"web-a"}, rows=61))


if __name__ == "__main__":
    unittest.main()
