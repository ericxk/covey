"""任务进程目录里的一条消息只归一个人（core/run_dir.py ``take``、``withdraw``），补充发给已经结束的任务进程时当场拒收
（app/runner_ipc.py RemoteControl.steer），超时后收得回的才算没送到。"""

from __future__ import annotations

import errno
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import run_files

from covey.app import runner_ipc
from covey.app.turns import runner as task_runner
from covey.core import run_dir as rd
from covey.core.deliveries import reconcile, save_delivery
from covey.core.steer import SteerRefused, SteerUncertain

GONE = {"pid": 2 ** 22 + 7, "start_ticks": 1, "boot_id": "gone"}  # Past pid_max: no process has it.


class RunDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = run_files(Path(tmp.name), folders=(rd.INBOX, rd.ACKS))
        self.inbox = self.directory / rd.INBOX

    def put(self, n):
        return rd.post(self.inbox, {"kind": "steer", "text": f"第 {n} 句", "n": n})

    def left(self):
        return sorted(path.name for path in self.inbox.iterdir())


class TakeOnceTest(RunDirCase):
    def test_two_readers_at_once_never_both_have_a_message(self):
        """任务进程的收件线程和它结束前的最后一眼同时读：旧写法先读后删，两边都读到同一条，同一句话进模型两次。"""
        for n in range(60):
            self.put(n)
        real, together = rd.read_json, threading.Barrier(2, timeout=0.2)

        def read(path):
            payload = real(path)
            try:
                together.wait()  # Both have read before either removes: the window the old order left open.
            except threading.BrokenBarrierError:
                together.reset()
            return payload
        had = [[], []]
        with mock.patch.object(rd, "read_json", read):
            readers = [threading.Thread(target=lambda got=got: got.extend(each["n"] for each in rd.take(self.inbox))) for got in had]
            for each in readers:
                each.start()
            for each in readers:
                each.join(60)
        self.assertEqual(sorted(had[0] + had[1]), list(range(60)))
        self.assertEqual(self.left(), [])

    def test_a_message_taken_back_is_not_taken_and_one_taken_is_not_taken_back(self):
        both = []
        for n in range(80):
            op, got = self.put(n), []
            start = threading.Barrier(2)

            def reader(got=got, start=start):
                start.wait()
                got.extend(rd.take(self.inbox))
            thread = threading.Thread(target=reader)
            thread.start()
            start.wait()
            back = rd.withdraw(self.directory, op)
            thread.join(10)
            both.append((back, bool(got)))
        self.assertTrue(all(back != taken for back, taken in both), both)  # One of the two has it, each time.

    def test_taken_back_says_the_same_when_it_is_asked_again(self):
        """收回以后、投递记录写成“没送到”之前 Bridge 停了：重启再问还是“收回来了”，不会变成永远“可能已送到”。"""
        op = self.put(1)
        self.assertTrue(rd.withdraw(self.directory, op))
        self.assertTrue(rd.withdraw(self.directory, op))
        self.assertEqual(list(rd.take(self.inbox)), [])
        taken = self.put(2)
        self.assertEqual([each["n"] for each in rd.take(self.inbox)], [2])
        self.assertFalse(rd.withdraw(self.directory, taken))

    def test_a_torn_message_is_put_back_and_taken_once_it_reads(self):
        op = self.put(1)
        path = self.inbox / (op + ".json")
        whole = path.read_text(encoding="utf-8")
        path.write_text(whole[:7], encoding="utf-8")
        self.assertEqual(list(rd.take(self.inbox)), [])
        self.assertEqual(self.left(), [op + ".json"])
        path.write_text(whole, encoding="utf-8")
        self.assertEqual([each["n"] for each in rd.take(self.inbox)], [1])

    def test_messages_come_oldest_first(self):
        for n in range(5):
            self.put(n)
        self.assertEqual([each["n"] for each in rd.take(self.inbox)], [0, 1, 2, 3, 4])


class DiskErrorTest(RunDirCase):
    """网络盘偶尔对一个文件报错（ESTALE、EIO）：只耽误那一条，不能让收件线程死掉、收尾断在半路，后面的“停止”再没人收。"""

    def failing(self, name, fails):
        """``os.replace`` or ``Path.unlink`` (``name``) with a stale handle for each path ``fails`` names."""
        target = rd.os if name == "replace" else Path
        real = getattr(target, name)

        def call(path, *args, **kwargs):
            if fails(str(path)):
                raise OSError(errno.ESTALE, "Stale file handle", str(path))
            return real(path, *args, **kwargs)
        return mock.patch.object(target, name, call)

    def taken(self):
        return [each["n"] for each in rd.take(self.inbox)]

    def test_one_that_cannot_be_claimed_leaves_the_others_and_is_taken_next_time(self):
        first = self.put(1)
        self.put(2)
        with self.failing("replace", lambda path: path.endswith(first + ".json")), self.assertLogs("covey.core.run_dir", "WARNING"):
            self.assertEqual(self.taken(), [2])
        self.assertEqual(self.taken(), [1])

    def test_one_that_cannot_be_put_back_leaves_the_others_and_is_never_taken(self):
        first = self.put(1)
        self.put(2)
        real = rd.read_json

        def read(path):
            if first in str(path):
                raise OSError(errno.ESTALE, "Stale file handle")
            return real(path)
        with mock.patch.object(rd, "read_json", read), self.failing("replace", lambda path: path.endswith(rd.TAKING)), \
                self.assertLogs("covey.core.run_dir", "WARNING"):
            self.assertEqual(self.taken(), [2])
        self.assertEqual((self.taken(), self.left()), ([], [first + rd.TAKING]))
        self.assertFalse(rd.withdraw(self.directory, first))  # What became of it is not known: never "没送到".

    def test_one_whose_file_cannot_be_removed_is_still_handed_over_once(self):
        self.put(1)
        self.put(2)
        with self.failing("unlink", lambda path: path.endswith(rd.TAKING)), self.assertLogs("covey.core.run_dir", "WARNING"):
            self.assertEqual(self.taken(), [1, 2])
        self.assertEqual(self.taken(), [])

    def test_an_inbox_that_cannot_be_listed_is_empty_for_now(self):
        self.put(1)
        with mock.patch.object(Path, "glob", side_effect=OSError(errno.ESTALE, "Stale file handle")), \
                self.assertLogs("covey.core.run_dir", "WARNING"):
            self.assertEqual(self.taken(), [])
        self.assertEqual(self.taken(), [1])

    def test_the_runners_inbox_thread_goes_on_after_an_error(self):
        """收件线程碰到一次磁盘错误以后还在收：旧版线程当场退出，这一轮从此收不到补充和停止。"""
        log, looked, again = [], [], threading.Event()

        def take_inbox(*args):
            looked.append(args)
            if len(looked) == 1:
                raise OSError(errno.ESTALE, "Stale file handle")
            again.set()
        gateway = SimpleNamespace(runtime=SimpleNamespace(feishu_enabled=False, log=log.append))
        setup = SimpleNamespace(gateway=gateway, app=SimpleNamespace(spec=SimpleNamespace(name="claude")),
                                job=SimpleNamespace(job_id=7), ctx=None)
        with mock.patch.object(runner_ipc, "take_inbox", take_inbox), mock.patch.object(runner_ipc, "accept_wake", return_value=None), \
                mock.patch.object(task_runner, "warm_parts"), mock.patch.object(threading, "excepthook"):
            inbox = task_runner._serve(setup, self.directory)
            went_on = again.wait(5)
            inbox.stop.set()
            inbox.thread.join(10)
        self.assertTrue(went_on)
        self.assertIn("runner inbox not read, asked again: OSError errno=%d" % errno.ESTALE, log)

    def test_an_answer_that_cannot_be_written_does_not_keep_the_next_message_waiting(self):
        """任务进程收尾前的最后一眼也走这里：回执写不进只记一笔，后面的消息照收，exit.json 照写。"""
        self.put(1)
        self.put(2)
        log, answered = [], []

        def ack(directory, op, ok, error="", **extra):
            answered.append(error)
            if len(answered) == 1:
                raise OSError(errno.ESTALE, "Stale file handle")
        runtime = SimpleNamespace(log=log.append, jobs=SimpleNamespace(find=lambda number: None))
        app = SimpleNamespace(harness=SimpleNamespace(context=None), runtime=runtime)
        with mock.patch.object(runner_ipc, "ack", ack), mock.patch.object(runner_ipc, "context_for_job", return_value=None), \
                mock.patch.object(runner_ipc, "_inbox_flow", return_value=None):
            runner_ipc.take_inbox(SimpleNamespace(runtime=runtime), app, SimpleNamespace(job_id=7), None, self.directory)
        self.assertEqual(answered, ["当前任务已结束，补充没有发出"] * 2)
        self.assertEqual(self.left(), [])


class EndedRunnerTest(RunDirCase):
    """补充发给已经结束的任务进程。"""

    def setUp(self):
        super().setUp()
        self.control = runner_ipc.RemoteControl(self.directory, True)
        timeout = mock.patch.object(runner_ipc, "ACK_TIMEOUT", 0.2)
        timeout.start()
        self.addCleanup(timeout.stop)

    def alive(self):
        return mock.patch.object(rd, "names_alive", return_value=True)

    def test_a_runner_that_is_done_or_dead_refuses_at_once_and_nothing_is_written(self):
        for name, files in (("done", {"done": {"status": "done"}}), ("exit", {"exit": {"code": 0}}), ("dead", {"runner": GONE}),
                            ("dead, wake.json only", {"wake": GONE})):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                directory = run_files(Path(tmp), folders=(rd.INBOX, rd.ACKS), **files)
                began = time.monotonic()
                with mock.patch.object(runner_ipc, "ACK_TIMEOUT", 30.0), self.assertRaisesRegex(SteerRefused, "已结束"):
                    runner_ipc.RemoteControl(directory, True).steer("补一句", "e1")
                self.assertLess(time.monotonic() - began, 5)
                self.assertEqual(list((directory / rd.INBOX).iterdir()), [])

    def dies_once_written(self, took=False):
        """The runner ends right after the words are written, unread or (``took``) read with no answer."""
        write = runner_ipc.write_inbox

        def written(directory, payload):
            op = write(directory, payload)
            if took:
                self.assertEqual(len(list(rd.take(self.inbox))), 1)
            run_files(self.directory, runner=GONE)
            return op
        return mock.patch.object(runner_ipc, "write_inbox", written)

    def test_a_runner_that_died_with_the_words_unread_never_had_them(self):
        """发的时候还活着，没读就没了：收得回来，算没送到（可以另排一轮），不再是“可能已送到”。"""
        with self.dies_once_written(), self.assertRaisesRegex(SteerRefused, "任务已结束，补充没有发出"):
            self.control.steer("补一句", "e1")
        self.assertEqual(list(rd.take(self.inbox)), [])

    def test_a_runner_that_died_after_it_took_the_words_may_have_used_them(self):
        with self.dies_once_written(took=True), self.assertRaises(SteerUncertain):
            self.control.steer("补一句", "e1")

    def test_a_slow_runner_still_there_keeps_the_words_and_they_stay_unconfirmed(self):
        """任务进程只是慢：消息留在收件里它还会读，不能收回，也不能当没送到再发一遍（规则 6）。"""
        run_files(self.directory, runner=GONE)
        with self.alive(), self.assertRaises(SteerUncertain) as caught:
            self.control.steer("补一句", "e1")
        self.assertEqual(self.left(), [caught.exception.op + ".json"])

    def test_a_runner_past_its_exit_note_but_not_gone_stays_unconfirmed_here(self):
        """等的时候它写了 exit.json，进程还在：它的收件线程可能正在读，这里不下结论，留给后面核对。"""
        run_files(self.directory, runner=GONE)
        waited = runner_ipc.await_reply

        def ends_meanwhile(path, deadline):
            run_files(self.directory, exit={"code": 0})
            return waited(path, deadline)
        with self.alive(), mock.patch.object(runner_ipc, "await_reply", ends_meanwhile), self.assertRaises(SteerUncertain):
            self.control.steer("补一句", "e1")
        self.assertEqual(len(self.left()), 1)

    def test_an_answer_that_comes_as_the_wait_ends_counts(self):
        with mock.patch.object(runner_ipc, "await_reply", side_effect=[None, {"ok": True, "held": True}]):
            self.assertEqual(self.control.steer("补一句", "e1"), "held")

    def test_a_directory_that_names_no_runner_is_not_taken_for_a_dead_one(self):
        self.assertFalse(rd.runner_gone(self.directory))
        run_files(self.directory, runner=GONE)
        self.assertTrue(rd.runner_gone(self.directory))
        with self.alive():
            self.assertFalse(rd.runner_gone(self.directory))


class LateLookTest(RunDirCase):
    """没确认的补充，任务进程结束后再核对（core/deliveries.py reconcile）。"""

    def unconfirmed(self, op):
        path = self.directory / "delivery.json"
        save_delivery(path, {"status": "uncertain", "op": op, "run_dir": str(self.directory), "text": "x", "job_id": 7})
        return path, {"status": "uncertain", "op": op, "run_dir": str(self.directory), "text": "x", "job_id": 7}

    def test_words_left_in_an_ended_runners_inbox_are_taken_back(self):
        """判成没送到的同时把消息收回：以前只看了一眼它还在，任务进程的收件线程随后照样读走，用户的话既进了这轮又另开一轮。"""
        path, record = self.unconfirmed(self.put(1))
        run_files(self.directory, exit={"code": 0})
        self.assertEqual(reconcile(path, record)["status"], "refused")
        self.assertEqual(list(rd.take(self.inbox)), [])

    def test_words_it_took_without_an_answer_stay_unconfirmed(self):
        path, record = self.unconfirmed(self.put(1))
        self.assertEqual(len(list(rd.take(self.inbox))), 1)
        run_files(self.directory, exit={"code": 0})
        self.assertEqual(reconcile(path, record)["status"], "uncertain")

    def test_a_runner_killed_without_a_word_leaves_them_not_taken(self):
        """任务进程被强杀，没来得及写 exit.json：以前一直停在“送达未确认”，现在认出它已经没了，收得回的就是没送到。"""
        path, record = self.unconfirmed(self.put(1))
        self.assertEqual(reconcile(path, record)["status"], "uncertain")  # Nothing says there was a runner to end.
        run_files(self.directory, runner=GONE)
        self.assertEqual(reconcile(path, record)["status"], "refused")
        self.assertEqual(list(rd.take(self.inbox)), [])

    def test_a_dead_runner_named_by_wake_json_alone_is_waited_for_once(self):
        """只有 wake.json 时，缺的 runner.json 只等一轮（以前等两轮，每次多睡 50 ms）。"""
        run_files(self.directory, wake=GONE)
        with mock.patch.object(rd.time, "sleep") as slept:
            self.assertTrue(rd.runner_gone(self.directory))
        self.assertEqual([call.args[0] for call in slept.call_args_list], list(rd.READ_PAUSES))


if __name__ == "__main__":
    unittest.main()
