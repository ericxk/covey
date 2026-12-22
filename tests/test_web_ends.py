"""A stop and an end reach the page by themselves (app/web/web_ends.py): from the task's record in memory, as the turn and the topic
the page has with only that changed, not with the topic built whole; and over a restart of the Bridge, first thing."""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

from support.records import write_job
from test_web_sync import CHAT, T0, TOPIC, WebCase

from covey.app.runner_ipc import forward_card_action
from covey.app.web import web_ends
from covey.app.web.web_sync import WebSync
from covey.core import store
from covey.core.history_storage import append_history
from covey.core.jobs import JOB_STOP_ACTION_KIND, upsert_job_record
from covey.core.store import directory_store


class EndsCase(WebCase):
    KEY = f"k-{TOPIC[:4]}"

    def shown_running(self):
        """The page shows task #7 of TOPIC running, as the whole build pushed it; only what comes after counts."""
        self.topic(status="running", lines=(("user", "整理账单"),))
        self.write(timings={"started": T0})
        self.sync.push_once(T0)
        self.assertEqual([data["status"] for data in self.turns()], ["done", "running"])
        self.assertEqual(self.web.items("topic")[-1]["data"]["tone"], "running")
        self.web.upserts.clear()

    def turns(self):
        return [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == TOPIC]

    def write(self, **fields):
        upsert_job_record(self.state, self.KEY, **fields)

    def stopped(self):
        """As the runner writes it when the backend is gone, before its card is closed."""
        self.write(status="cancel_requested", execution_status="cancelled", cancel_requested_by="web",
                   timings={"started": T0, "execution_finished": T0 + 30})


class ToldTest(EndsCase):
    def test_a_stop_is_on_the_page_without_the_topic_built_again(self):
        self.shown_running()
        with mock.patch.object(WebSync, "touch_once", side_effect=AssertionError("not built whole")):
            self.write(status="cancel_requested", cancel_requested_by="web")
            self.assertEqual(self.sync.ends.step(), 2)
            [turn], [topic] = self.turns(), self.web.items("topic")
            self.assertEqual((turn["status"], turn["stopping"]), ("running", True))
            self.assertEqual((topic["data"]["tone"], topic["data"]["progress"]["stopping"]), ("running", True))
            self.web.upserts.clear()
            self.stopped()
            self.assertEqual(self.sync.ends.step(), 2)
        [turn], [topic] = self.turns(), self.web.items("topic")
        self.assertEqual((turn["job_id"], turn["status"], "stopping" in turn), ("7", "stopped", False))
        self.assertTrue(turn["ended_at"] >= T0)
        self.assertEqual((topic["data"]["tone"], topic["data"]["state"], "progress" in topic["data"]), ("cancelled", "已停止", False))
        self.assertEqual(self.sync.ends.step(), 0)  # Once.

    def test_the_topic_built_whole_says_the_same(self):
        """What was told is what the whole build then finds: a task whose runner still closes its card is stopped there as well."""
        self.shown_running()
        self.stopped()
        self.sync.ends.step()
        told_turn, told_topic = self.turns()[-1], self.web.items("topic")[-1]["data"]
        self.web.upserts.clear()
        self.sync.sent.clear()
        self.sync.push_once(T0 + 60)
        [built_turn], built_topic = [turn for turn in self.turns() if turn["job_id"] == "7"], self.web.items("topic")[-1]["data"]
        self.assertEqual((built_turn["seq"], built_turn["status"]), (told_turn["seq"], told_turn["status"]))
        for field in ("tone", "state", "view"):
            self.assertEqual(built_topic[field], told_topic[field], field)

    def test_the_topic_stays_running_while_another_task_of_it_does(self):
        self.shown_running()
        write_job(self.state, "next", topic_id=TOPIC, chat_id=CHAT, job_id=8, status="queued", model="opus")
        self.stopped()
        self.sync.ends.step()
        self.assertEqual([turn["status"] for turn in self.turns()], ["stopped"])
        self.assertEqual(self.web.items("topic"), [])

    def test_an_answer_is_on_its_turn_before_its_topic_is_built(self):
        self.shown_running()
        self.write(status="done", final_text="账单整理好了")
        self.sync.ends.step()
        [turn] = self.turns()
        self.assertEqual((turn["status"], turn["body"]), ("done", "账单整理好了"))
        self.assertEqual(self.web.items("topic"), [])  # Its result, unread, is the whole build's to say.

    def test_a_wake_up_nobody_is_told_of_is_not_told(self):
        self.shown_running()
        self.write(status="done", final_text="没有变化", quiet_skip=True)
        self.assertEqual(self.sync.ends.step(), 0)

    def test_a_turn_the_page_was_told_ended_is_not_told_again(self):
        self.shown_running()
        self.write(status="done", final_text="好")
        append_history(self.state / "topics" / TOPIC / "history.jsonl", "assistant", "好", {"message_id": "m2", "job_id": 7})
        self.sync.push_once(T0 + 60)
        self.web.upserts.clear()
        self.assertEqual((self.sync.ends.turns, self.sync.ends.step()), ({}, 0))


class ThreadTest(EndsCase):
    def restarted(self):
        sync = WebSync(self.runtime, self.env)
        sync.client.opener = self.sync.client.opener
        self.addCleanup(sync.ends.close, 5)
        return sync

    def wait_for(self, what):
        end = time.monotonic() + 10
        while not what() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(what())

    def test_the_record_a_runner_writes_wakes_it(self):
        self.shown_running()
        self.sync.ends.start()
        self.addCleanup(self.sync.ends.close, 5)
        self.wait_for(lambda: directory_store(self.state / "jobs").known)
        self.stopped()
        self.wait_for(lambda: self.web.items("topic"))
        self.assertEqual(self.turns()[-1]["status"], "stopped")

    def test_the_bridge_that_goes_sends_the_stop_it_knows_of(self):
        """A stop that ends as the Bridge is replaced: sent by the one that goes, although its shutdown was asked before."""
        self.shown_running()
        with mock.patch.object(store, "listen"):  # Nothing wakes the thread: the close alone sends it.
            self.sync.ends.start()
        self.runtime.shutdown.set()
        self.stopped()
        self.sync.ends.close(5)
        self.assertEqual((self.turns()[-1]["status"], self.web.items("topic")[-1]["data"]["tone"]), ("stopped", "cancelled"))

    def test_the_bridge_that_goes_waits_for_a_stop_under_way(self):
        """正在停 on the page as the Bridge goes: what stops a moment later is still sent by it, not by the next one 10 s on."""
        self.shown_running()
        self.sync.ends.start()
        self.write(status="cancel_requested", cancel_requested_by="web")
        self.wait_for(lambda: self.turns() and self.turns()[-1].get("stopping"))
        later = threading.Timer(0.5, self.stopped)
        later.start()
        self.addCleanup(later.join)
        self.sync.ends.close()
        self.assertEqual((self.turns()[-1]["status"], self.web.items("topic")[-1]["data"]["tone"]), ("stopped", "cancelled"))

    def test_the_bridge_that_goes_waits_for_a_stop_it_is_still_asking(self):
        """The page's stop takes about a second to be done, and its task runner a moment more to write 正在停: gone meanwhile, the
        Bridge had seen no 正在停 yet and did not wait."""
        self.shown_running()
        self.sync.ends.start()
        self.sync.stops.add("op-now")

        errors = []

        def asked():  # Done as soon as the click is on its way to the task runner.
            try:
                with mock.patch("covey.app.runner_ipc._forward_to_live", return_value=True):
                    self.assertTrue(forward_card_action(self.runtime, None, {}, {"kind": JOB_STOP_ACTION_KIND, "job_id": "7"}))
                self.sync.stops.discard("op-now")
            except BaseException as exc:
                errors.append(exc)

        for seconds, step in ((0.3, asked), (0.9, self.stopped)):
            later = threading.Timer(seconds, step)
            later.start()
            self.addCleanup(later.join)
        self.sync.ends.close()
        self.assertEqual(errors, [])
        self.assertEqual(self.sync.stops, set())
        self.assertIn("7", self.runtime.stops_sent)
        self.assertEqual((self.turns()[-1]["status"], self.web.items("topic")[-1]["data"]["tone"]), ("stopped", "cancelled"))

    def test_the_bridge_that_goes_waits_for_no_other_turn_and_not_long(self):
        self.shown_running()
        self.sync.ends.start()
        with mock.patch.object(web_ends, "STOPPING_SECONDS", 60):
            began = time.monotonic()
            self.sync.ends.close()
            self.assertLess(time.monotonic() - began, 10)
        after = self.restarted()
        after.ends.start()
        self.write(status="cancel_requested", cancel_requested_by="web")  # It never stops.
        self.wait_for(lambda: self.turns() and self.turns()[-1].get("stopping"))
        with mock.patch.object(web_ends, "STOPPING_SECONDS", 0.2):
            began = time.monotonic()
            after.ends.close()
            self.assertLess(time.monotonic() - began, 10)

    def test_the_bridge_that_comes_first_tells_what_stopped_in_between(self):
        self.shown_running()
        self.sync.ends.start()
        self.sync.ends.close(5)
        self.assertEqual(self.turns(), [])
        self.stopped()  # No Bridge runs.
        after = self.restarted()
        with mock.patch.object(WebSync, "push_once", side_effect=AssertionError("before any pass")):
            after.ends.start()
            self.wait_for(lambda: self.web.items("topic"))
        self.assertEqual((self.turns()[-1]["job_id"], self.turns()[-1]["status"]), ("7", "stopped"))
        self.assertEqual(self.web.items("topic")[-1]["data"]["tone"], "cancelled")

    def test_what_was_kept_for_another_page_or_long_ago_is_left(self):
        self.shown_running()
        self.sync.ends.start()
        self.sync.ends.close(5)
        after = self.restarted()
        after.ends.take_up(now=time.time() + 3600)
        self.assertEqual(after.ends.turns, {})
        with mock.patch.object(after.client, "settings", return_value=mock.Mock(base_url="http://other")):
            after.ends.take_up()
        self.assertEqual(after.ends.turns, {})
        after.ends.take_up()
        self.assertEqual([item["data"]["job_id"] for item in after.ends.turns.values()], ["7"])


if __name__ == "__main__":
    unittest.main()
