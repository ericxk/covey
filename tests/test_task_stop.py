"""The page's stop on its way to a task runner without the Bridge (core/task_stop.py), and with it: one click, one way in."""
from __future__ import annotations

import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import run_files, state_dir

from covey.app import runner_ipc
from covey.app.project import project_clicks
from covey.core import run_dir as rd, task_stop
from covey.core.butler import butler_topic_id
from covey.core.butler_tracks import family_ids
from covey.core.harness import BridgeContext
from covey.core.process import process_identity
from covey.core.topics import message_topic

CHAT, KEY, TOPIC = "oc_chat", "web-op_1", "a" * 32


class StopRunnerTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)

    def runner(self, *, topic=TOPIC, alive=True, **job):
        """A stand-in task runner of job #7 (a live process whose command line names its run directory); its run directory."""
        fields = {"job_id": 7, "topic_id": topic, "chat_id": CHAT, "message_id": KEY, **job}
        directory = run_files(self.state, KEY, folders=(rd.INBOX,), handoff={"owner": "ou_owner", "job": {"fields": fields}})
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(directory)])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        run_files(directory, runner=process_identity(process.pid))
        if not alive:
            process.kill()
            process.wait()
        return directory

    def told(self, directory) -> list:
        return [{**message, "id": ""} for message in rd.take(directory / rd.INBOX)]

    def test_the_runner_is_told_exactly_what_the_bridge_tells_it(self):
        directory = self.runner()
        self.assertEqual(task_stop.stop_runner(self.state, KEY, 7, TOPIC, event_id="web-stop-op_1-7"), "")
        direct = self.told(directory)
        self.assertEqual(direct[0]["event"]["action_value"],
                         {"kind": "bridge_job_stop", "job_id": "7", "message_id": KEY, "by": "web"})
        self.assertEqual(message_topic(self.state, CHAT, direct[0]["event"]["message_id"]), TOPIC)  # Where the runner routes it.

        job = SimpleNamespace(job_id=7, message_id=KEY, topic_id=TOPIC, chat_id=CHAT)
        runtime = SimpleNamespace(access=SimpleNamespace(owner_id=lambda: "ou_owner"), jobs=SimpleNamespace(find=lambda *_: job),
                                  in_runner=False, stops_sent=set(), log=lambda _: None)
        ctx = mock.Mock(spec=BridgeContext, state_dir=self.state, topic_id=TOPIC)
        with mock.patch.object(runner_ipc, "runner_for", return_value=directory), \
                mock.patch.object(project_clicks.dataclasses, "replace", return_value=ctx):
            project_clicks.stop_task(SimpleNamespace(runtime=runtime), ctx, TOPIC, CHAT, job, "web-stop-op_1-7", by="web")
        self.assertEqual(self.told(directory), direct)

    def test_a_task_on_a_track_of_the_butlers_is_stopped_from_his_page(self):
        butler = butler_topic_id(CHAT)
        with mock.patch("covey.core.butler_tracks.enabled", return_value=True):
            track = family_ids(CHAT)[2]
            directory = self.runner(topic=track)
            self.assertEqual(task_stop.stop_runner(self.state, KEY, 7, butler, event_id="e"), "")
            [message] = self.told(directory)
            self.assertEqual(message_topic(self.state, CHAT, message["event"]["message_id"]), track)

    def test_nothing_is_sent_to_a_runner_that_is_not_the_tasks_or_not_there(self):
        for name, made, asked, why in (
                ("another job took the directory", {"job_id": 8}, TOPIC, "another job's"),
                ("another topic's page", {}, "b" * 32, "another job's"),
                ("the runner has ended", {"alive": False}, TOPIC, "no live task runner")):
            with self.subTest(name):
                directory = self.runner(**made)
                self.assertIn(why, task_stop.stop_runner(self.state, KEY, 7, asked, event_id="e"))
                self.assertEqual(self.told(directory), [])
        (rd.run_dir(self.state, KEY) / rd.HANDOFF).unlink()
        self.assertIn("no handoff", task_stop.stop_runner(self.state, KEY, 7, TOPIC, event_id="e"))
        self.assertIn("no handoff", task_stop.stop_runner(self.state, "queued-one", 9, TOPIC, event_id="e"))
        self.assertFalse(rd.run_dir(self.state, "queued-one").exists())


if __name__ == "__main__":
    unittest.main()
