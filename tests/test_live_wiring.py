"""The 本机实时通道 wired in (app/live.py): a runner's record write reaches the Bridge's memory with its catch-up stuck on
the disk, the Bridge's own write is in memory before its listeners hear, and with the channel off nothing starts."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import REPO
from covey.app import live
from covey.core import live_channel
from covey.core.jobs import upsert_job_record
from covey.core.store import directory_store, listen, unlisten

RUNNER = """
import sys
from covey.core import live_channel
from covey.core.jobs import upsert_job_record
state = sys.argv[1]
assert live_channel.connect(state) is not None
upsert_job_record(__import__("pathlib").Path(state), "om_run", status="running", topic_id="t", job_id=7)
assert live_channel.sender().flush(5)
"""


def stuck(store):
    """``store``'s catch-ups hang until the returned event is set (as on a network disk that does not answer)."""
    release = threading.Event()
    real = store._check

    def hang(now):
        release.wait(30)
        real(now)
    patcher = mock.patch.object(store, "_check", side_effect=hang)
    patcher.start()
    return release, patcher


class WiringCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = self.root / "state"
        (self.state / "jobs").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.endswith(("LIVE_CHANNEL", "LOCK_ROOT"))}
        env.update(COVEY_LIVE_CHANNEL="1", COVEY_LOCK_ROOT=str(self.root / "lr"))
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = []
        self.addCleanup(live.stop_hub)

    def start(self):
        hub = live.start_hub(self.state, self.logs.append)
        self.assertIsNotNone(hub)
        for folder in live_channel.FOLDERS:
            store = directory_store(self.state / folder)
            self.addCleanup(store.unfollow)
            store.catch_up()
        hub.follow()
        return hub


class RunnerWriteTest(WiringCase):
    def test_a_runners_write_reaches_the_bridges_memory_with_the_catch_up_stuck(self):
        upsert_job_record(self.state, "om_run", status="queued", topic_id="t", job_id=7)
        self.start()
        jobs = directory_store(self.state / "jobs")
        release, patcher = stuck(jobs)
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        jobs.kick.set()  # The follow thread goes into its catch-up, and hangs there.
        heard = threading.Event()

        def callback(folder, name):
            if (folder, name) == ("jobs", "om_run.json"):
                heard.set()
        listen(callback)
        self.addCleanup(unlisten, callback)
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        done = subprocess.run([sys.executable, "-B", "-c", RUNNER, str(self.state)], env=env, capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(heard.wait(10))
        begun = time.monotonic()
        found = [record["status"] for _, record in jobs.query(topic_id="t")]
        self.assertLess(time.monotonic() - begun, 1)
        self.assertEqual(found, ["running"])
        self.assertGreaterEqual(live.hub().counts["rec"], 1)


class BridgeWriteTest(WiringCase):
    def test_the_bridges_own_write_is_in_memory_before_its_listeners_hear(self):
        upsert_job_record(self.state, "om_b", status="queued", topic_id="t", job_id=1)
        self.start()
        jobs = directory_store(self.state / "jobs")
        release, patcher = stuck(jobs)
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        seen = []

        def callback(folder, name):
            if folder == "jobs":
                seen.append([record["status"] for _, record in jobs.query(topic_id="t")])
        listen(callback)
        self.addCleanup(unlisten, callback)
        upsert_job_record(self.state, "om_b", status="running", topic_id="t", job_id=1)
        self.assertEqual(seen, [["running"]])


class OffTest(WiringCase):
    def test_off_no_socket_no_thread_and_the_runner_side_does_nothing(self):
        os.environ.pop("COVEY_LIVE_CHANNEL")
        self.assertIsNone(live.start_hub(self.state, self.logs.append))
        self.assertEqual(self.logs, [])
        self.assertFalse(any(t.name in ("live-channel",) or t.name.startswith("store-follow-") for t in threading.enumerate()))
        self.assertIsNone(live.runner_start(self.state, "k"))
        live.signal("k", "done")
        live.resync("k")
        live.flush()
        self.assertFalse((self.root / "lr").exists())

    def test_asked_for_without_a_lock_root_it_says_so_and_stays_off(self):
        os.environ.pop("COVEY_LOCK_ROOT")
        self.assertIsNone(live.start_hub(self.state, self.logs.append))
        self.assertEqual(len(self.logs), 1)
        self.assertIn("COVEY_LOCK_ROOT", self.logs[0])

    def test_a_socket_a_dead_bridge_left_is_taken_over(self):
        hub = self.start()
        hub.receiver.sock.close()  # Died: the file stays.
        hub.receiver.sock = None
        self.assertTrue(hub.receiver.path.exists())
        live.stop_hub()
        self.assertIsNotNone(live.start_hub(self.state, self.logs.append))


if __name__ == "__main__":
    unittest.main()
