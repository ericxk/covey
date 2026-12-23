"""The page's stop on its way to a task runner without the Bridge (core/task_stop.py), and with it: one click, one way in."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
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

    def test_stop_click_writes_alias_once_without_rewriting_on_repeat(self):
        from covey.core import topics as topics_mod

        writes = 0
        real_write = topics_mod.write_private_text

        def counted_write(*args, **kwargs):
            nonlocal writes
            writes += 1
            return real_write(*args, **kwargs)

        with mock.patch.object(topics_mod, "write_private_text", side_effect=counted_write), \
                mock.patch.object(topics_mod, "move_topic_message", side_effect=AssertionError("must not rewrite alias")):
            for n in range(5):
                click = task_stop.stop_click(self.state, TOPIC, CHAT, 7, KEY, event_id=f"e-{n}", operator="ou_owner", by="web")
        self.assertEqual(writes, 1)
        self.assertEqual(message_topic(self.state, CHAT, click["message_id"]), TOPIC)

    @unittest.skipUnless(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "requires pidfd")
    def test_stop_runner_sigusr2_fallback_respects_wake_stop_signal_capability(self):
        marker = self.state / "sigusr2.txt"
        capable_code = (
            "import signal, sys, time\n"
            "from pathlib import Path\n"
            "out = Path(sys.argv[2])\n"
            "signal.signal(signal.SIGUSR1, lambda *_: None)\n"
            "def on_stop(*_):\n"
            "    out.write_text('sigusr2', encoding='utf-8')\n"
            "    raise SystemExit(0)\n"
            "signal.signal(signal.SIGUSR2, on_stop)\n"
            "print('ready', flush=True)\n"
            "time.sleep(30)\n"
        )
        old_code = (
            "import signal, time\n"
            "signal.signal(signal.SIGUSR1, lambda *_: None)\n"
            "print('ready', flush=True)\n"
            "time.sleep(30)\n"
        )

        # 1. Capable runner: inbox write OSError falls back to SIGUSR2 when wake.json advertises stop_signal=True.
        fields = {"job_id": 7, "topic_id": TOPIC, "chat_id": CHAT, "message_id": KEY}
        directory = run_files(self.state, KEY, folders=(rd.INBOX,), handoff={"owner": "ou_owner", "job": {"fields": fields}})
        capable = subprocess.Popen(
            [sys.executable, "-B", "-c", capable_code, str(directory), str(marker)],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(capable.wait)
        self.addCleanup(capable.kill)
        self.addCleanup(capable.stdout.close)
        self.assertEqual(capable.stdout.readline().strip(), "ready")
        ident = process_identity(capable.pid)
        run_files(directory, runner=ident, wake={**ident, rd.STOP_SIGNAL_CAP: True})
        with mock.patch.object(rd, "send_click", side_effect=OSError("nfs inbox stalled")):
            self.assertEqual(task_stop.stop_runner(self.state, KEY, 7, TOPIC, event_id="ev-sig"), "")
        self.assertEqual(capable.wait(timeout=5), 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "sigusr2")

        # 2. Old runner without stop_signal in wake.json: NEVER send SIGUSR2 (would terminate old process).
        old_key = "web-old-runner"
        old_fields = {"job_id": 8, "topic_id": TOPIC, "chat_id": CHAT, "message_id": old_key}
        old_dir = run_files(self.state, old_key, folders=(rd.INBOX,), handoff={"owner": "ou_owner", "job": {"fields": old_fields}})
        old_proc = subprocess.Popen(
            [sys.executable, "-B", "-c", old_code, str(old_dir)],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(old_proc.wait)
        self.addCleanup(old_proc.kill)
        self.addCleanup(old_proc.stdout.close)
        self.assertEqual(old_proc.stdout.readline().strip(), "ready")
        old_ident = process_identity(old_proc.pid)
        run_files(old_dir, runner=old_ident, wake=old_ident)
        with mock.patch.object(rd, "send_click", side_effect=OSError("nfs inbox stalled")):
            result = task_stop.stop_runner(self.state, old_key, 8, TOPIC, event_id="ev-old")
        self.assertIn("inbox write failed", result)
        time.sleep(0.15)
        self.assertIsNone(old_proc.poll())  # Old runner stayed alive; SIGUSR2 was not sent.

        # 3. Alias dir failure still delivers click directly to inbox.
        with mock.patch.object(task_stop, "remember_topic_message", side_effect=OSError("nfs alias stalled")):
            self.assertEqual(task_stop.stop_runner(self.state, old_key, 8, TOPIC, event_id="ev-alias-err"), "")
        self.assertEqual(len(self.told(old_dir)), 1)


if __name__ == "__main__":
    unittest.main()
