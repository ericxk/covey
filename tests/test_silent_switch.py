"""首包长静默: why a running turn has said nothing yet (core/first_output.py, core/longtask.py ``model_wait``), what the page is told
of it (``progress.silence``), and 切备用重试 (app/turns/silent_switch.py): only a turn whose model neither answered nor began to
think is ended for it, by its own click, and it goes on on a backup the owner set."""
from __future__ import annotations

import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_scheduler_backup_chain as chains
import test_worker_failover as pools
from support import make_job
from support.processes import leftover_check

from covey.app import availability, runner_ipc
from covey.app.butler import unstick
from covey.app.clicks import task_controls
from covey.app.turns import silent_switch
from covey.app.turns import worker as turn_worker
from covey.app.web import web_ops
from covey.core import butler_settings, failure, first_output, longtask
from covey.core import worker_failover as pool_rules
from covey.core.jobs import find_job_record, parse_job_stop_action_value, upsert_job_record
from covey.core.harness import JobCancelled
from covey.core.trace import ToolTrace

setUpModule, tearDownModule = leftover_check(timeout=5)

REPO = Path(__file__).resolve().parents[1]
T0 = 1_800_000_000


def waiting(**fields):
    """A record of a turn that asked its model at T0 and heard nothing."""
    wait = fields.pop("wait", {"stage": first_output.WAITING, "since": T0})
    return {"job_id": 7, "status": "running", "backend": "codex", "model": "codex-model",
            "timings": {"backend_requested": T0, "backend_started": T0 + 1}, first_output.WAIT: wait, **fields}


class SilenceTest(unittest.TestCase):
    def silence(self, record, now, **kw):
        return first_output.silence(record, **{"answered": False, "activity_at": None, **kw}, now=now)

    def test_nothing_is_said_of_a_turn_that_is_not_silent(self):
        late = T0 + 600
        self.assertIsNotNone(self.silence(waiting(), late))
        self.assertIsNone(self.silence(waiting(), T0 + 119))
        self.assertIsNone(self.silence(waiting(), late, answered=True))
        self.assertIsNone(self.silence(waiting(), late, activity_at=late - 30))
        self.assertIsNone(self.silence(waiting(status="cancel_requested"), late))
        self.assertIsNone(self.silence(waiting(wait=None), late))  # It answered, or an older release runs it.

    def test_a_model_that_thinks_is_named_so_and_never_offered_another(self):
        for stage in first_output.WORDS:
            found = self.silence(waiting(wait={"stage": stage, "since": T0}), T0 + 600)
            self.assertEqual((found["stage"], found["switchable"]), (stage, stage not in ("preparing", "thinking")))
            self.assertTrue(found["label"] and found["words"])

    def test_a_retry_counts_from_when_it_began_and_carries_what_the_upstream_said(self):
        found = self.silence(waiting(wait={"stage": "retrying", "since": T0 + 5, "attempt": 3, "reason": "503 overloaded"}),
                             T0 + 300, activity_at=T0 + 290)  # Its last note is no answer.
        self.assertEqual(found["since"], T0 + 5)
        self.assertEqual(found["detail"], "已重试 3 次，上游返回：503 overloaded")
        self.assertEqual(self.silence(waiting(wait={"stage": "queued", "since": T0, "ahead": 2}), T0 + 300)["detail"], "前面还有 2 个")

    def test_the_routes_last_error_is_its_own_recent_one(self):
        now = T0 + 600
        seen = [{"backend": "codex", "model": "codex-model", "error": "server_fault", "checked_at": now - 60},
                {"backend": "codex", "model": "other", "error": "quota_exhausted", "checked_at": now - 5}]
        found = self.silence(waiting(), now, observations=seen)
        self.assertEqual(found["code"], "server_fault")
        self.assertTrue(found["code_words"] and found["code_at"])
        for rows in ([{**seen[0], "checked_at": now - 7200}], [seen[0], {**seen[0], "error": "", "checked_at": now - 1}],
                     [{**seen[0], "error": "policy_refusal"}], [seen[1]], None):
            self.assertNotIn("code", self.silence(waiting(), now, observations=rows))

    def test_the_words_do_not_change_with_the_clock(self):
        """The page is pushed when what it shows changed: a field that moved each second would push a silent turn on and on."""
        self.assertEqual(self.silence(waiting(), T0 + 300), self.silence(waiting(), T0 + 900))

    def test_the_page_draws_the_line_where_covey_does(self):
        text = (REPO / "web/client/src/cv/topicText.ts").read_text(encoding="utf-8")
        self.assertEqual(int(re.search(r"PRE_OUTPUT_QUIET_WARN_SEC = (\d+);", text).group(1)), first_output.SILENT_SECONDS)
        api = (REPO / "web/shared/api.interface.ts").read_text(encoding="utf-8")
        stages = re.search(r"SILENCE_STAGES = \[(.*?)\]", api).group(1)
        self.assertEqual(re.findall(r"'(\w+)'", stages), list(first_output.WORDS))


class WaitTest(unittest.TestCase):
    """The task monitor writes the stage on the record as it changes, and empties it with the first output."""

    def setUp(self):
        self.wall, self.records = [T0], []
        self.job = make_job(tool_trace=ToolTrace(), backend_process=SimpleNamespace(poll=lambda: None))
        self.job.timings = {"dispatched": T0}
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.monitor = longtask.TaskMonitor(
            self.job, Path(folder) / "cp.json", lambda _: None, lambda **r: self.records.append(r), lambda *a: True, lambda _: None,
            lambda: None, clock=lambda: self.wall[0] - T0, wall=lambda: self.wall[0], starting="Codex")

    def stage(self, **timings):
        self.wall[0] += 5
        self.job.timings.update(timings)
        self.monitor.tick()
        return (self.records[-1].get(first_output.WAIT) or {}).get("stage")

    def test_each_stage_in_turn_until_the_first_output(self):
        self.assertEqual(self.stage(), "preparing")
        self.assertEqual(self.stage(backend_requested=T0 + 6, backend_started=T0 + 7), "starting")
        self.job.backend_queue = {"since": (T0 + 8) * 1000, "ahead": 2}
        self.assertEqual(self.stage(), "queued")
        self.assertEqual(self.records[-1][first_output.WAIT]["ahead"], 2)
        self.job.backend_queue = {}
        self.monitor.request()
        self.assertEqual(self.stage(), "waiting")
        self.job.backend_retry = {"attempt": 2, "reason": "503", "since": (T0 + 20) * 1000}
        self.assertEqual(self.stage(), "retrying")
        self.assertEqual(self.records[-1][first_output.WAIT], {"stage": "retrying", "since": T0 + 20, "attempt": 2, "reason": "503"})
        self.job.backend_retry = {}
        self.monitor.reasoning()
        self.assertEqual(self.stage(), "thinking")
        self.monitor.output()
        self.assertIsNone(self.stage())
        self.assertIn(first_output.WAIT, self.records[-1])
        written = len(self.records)
        self.wall[0] += longtask.PERSIST_HEARTBEAT + 1
        self.monitor.tick()
        self.assertGreater(len(self.records), written)
        self.assertNotIn(first_output.WAIT, self.records[-1])  # Emptied once, then left alone.


class StopTest(pools.WorkerFailoverCase):
    """``stop_silent`` in the turn's own process: the last look, under the turn's lock."""

    def running_job(self, **timings):
        job = make_job(job_id=7, chat_id="chat", message_id="om_m7", topic_id=self.source.topic_id)
        job.execution_started = True
        job.timings = {"backend_requested": time.time() - 200, "backend_started": time.time() - 200, **timings}
        job.activity_monitor = SimpleNamespace(output_at=None, reasoning_at=None)
        self.app.runtime.jobs.by_id[7] = job
        upsert_job_record(self.ctx.state_dir, "om_m7", job_id=7, message_id="om_m7", chat_id="chat", topic_id=job.topic_id,
                          status="running", backend="codex", model="codex-model", **{first_output.SWITCH: {"at": 1, "by": "owner"}})
        return job

    def click(self, **fields):
        action = parse_job_stop_action_value({"kind": "bridge_job_stop", "job_id": "7", "message_id": "om_m7", **fields})
        return self.codex.controls.cancel_reply_job_from_card(self.source, action, "chat", "om_click", operator="owner")

    def asked(self):
        return find_job_record(self.ctx.state_dir, "om_m7").get(first_output.SWITCH)

    def test_a_turn_still_waiting_ends_as_a_hung_request_and_not_as_the_owners_stop(self):
        job = self.running_job()
        self.assertTrue(self.click(silence="1"))
        self.assertTrue(job.cancel_event.is_set())
        self.assertFalse(job.cancel_requested_by)
        ended = turn_worker._turn_from_exception(JobCancelled("stopped"), job, False)
        self.assertEqual((ended["status"], ended["outcome"].error_code), ("failed", "request_hung"))
        self.assertIn("换备用模型接着做", ended["final_text"])
        self.assertIn("切备用重试", unstick.stopped_text(job))
        self.assertTrue(self.asked())

    def test_one_that_answered_or_began_to_think_meanwhile_is_left_alone(self):
        for name, change in (("answered", lambda job: job.timings.update(first_output=time.time())),
                             ("streams", lambda job: setattr(job.activity_monitor, "output_at", 1)),
                             ("thinks", lambda job: setattr(job.activity_monitor, "reasoning_at", 1)),
                             ("not started", lambda job: setattr(job, "execution_started", False))):
            with self.subTest(name):
                job = self.running_job()
                change(job)
                self.assertTrue(self.click(silence="1"))
                self.assertFalse(job.cancel_event.is_set())
                self.assertIsNone(self.asked())  # Taken back: the page no longer says it is switching.

    def test_one_that_is_not_run_here_any_more_is_taken_back_and_says_nothing_in_feishu(self):
        self.running_job()
        self.app.runtime.jobs.by_id.clear()
        with mock.patch.object(self.codex.controls.messenger, "reply") as said:
            self.assertTrue(self.click(silence="1"))
        said.assert_not_called()
        self.assertIsNone(self.asked())

    def test_the_bridge_keeps_no_stop_of_it_as_of_the_owners_own(self):
        """A stop kept in ``stops_sent`` has the topic read as stopping: this one the runner may drop, and the turn go on."""
        self.app.runtime.stops_sent.clear()
        with mock.patch.object(runner_ipc, "_forward_click", return_value=True):
            for silence, kept in (("1", set()), ("", {"7"})):
                raw = {"kind": "bridge_job_stop", "job_id": "7", "message_id": "om_m7", "silence": silence}
                self.assertTrue(runner_ipc.forward_card_action(self.app.runtime, self.source, {}, raw))
                self.assertEqual(self.app.runtime.stops_sent, kept)

    def test_a_stop_of_his_own_after_it_ends_the_turn_as_his(self):
        job = self.running_job()
        self.click(silence="1")
        self.click(by="web")
        ended = turn_worker._turn_from_exception(JobCancelled("stopped"), job, False)
        self.assertEqual((ended["status"], job.cancel_requested_by), ("cancelled", "web"))

    def test_his_own_stop_after_the_bridges_is_a_whole_one(self):
        """The Bridge ended the turn for 切备用重试, or for its hung request (app/butler/unstick.py), and the backend holds the turn's
        thread: 停止 pressed then only named him, and nothing stopped the backend."""
        for name, ending in (("切备用重试", lambda job: self.click(silence="1")),
                             ("hung", lambda job: (setattr(job, "hung_stop", {"quiet": 700, "waiting": 1}), job.cancel_event.set()))):
            with self.subTest(name), mock.patch.object(task_controls, "hard_stop_later") as armed, \
                    mock.patch.object(self.codex.controls.cards, "show_stopping", return_value=True) as drawn, \
                    mock.patch.object(self.codex.controls.steering, "close_task_controls"):
                job = self.running_job()
                job.progress = SimpleNamespace(stop_shown=False, message_id="card-7")
                ending(job)
                armed.reset_mock()
                self.assertTrue(self.click(by="web", why="不做了"))
                armed.assert_called_once()
                drawn.assert_called_once()
                record = find_job_record(self.ctx.state_dir, "om_m7")
                self.assertEqual((record["status"], record["cancel_requested_by"], record["cancel_why"], bool(record["cancel_requested_at"])),
                                 ("cancel_requested", "web", "不做了", True))
                self.assertIsNone(self.asked())
                self.assertIsNone(job.hung_stop)
                self.assertTrue(self.click(by="web"))  # Again: it is his already.
                armed.assert_called_once()
                (self.ctx.state_dir / "jobs" / "om_m7.json").unlink()

    def test_the_stop_of_a_silent_turn_does_not_wait_for_its_thread(self):
        with mock.patch.object(task_controls, "hard_stop_later") as armed:
            job = self.running_job()
            self.click(silence="1")
        armed.assert_called_once_with(job, mock.ANY)

    def test_a_stop_of_his_own_once_the_end_is_decided_leaves_it_and_calls_off_the_switch(self):
        """Its record said failed, hung and stopped by him at once: the page showed neither 已停止 nor a way to go on."""
        for name, ended in (("decided", lambda job: job.hung_stop.update(ended=True)),
                            ("being delivered", lambda job: setattr(job, "answer_finalized", True))):
            with self.subTest(name):
                job = self.running_job()
                self.click(silence="1")
                ended(job)
                self.assertTrue(self.click(by="web"))
                self.assertEqual((job.cancel_requested_by, bool(job.hung_stop)), ("", True))
                record = upsert_job_record(self.ctx.state_dir, "om_m7", status="failed", failure_code="request_hung")
                self.assertEqual((failure.failure_code(record), record.get(first_output.SWITCH), record[pool_rules.STATE]),
                                 ("request_hung", None, pool_rules.SKIPPED))
                (self.ctx.state_dir / "jobs" / "om_m7.json").unlink()

    def test_the_end_and_a_stop_of_his_own_never_come_out_as_both(self):
        """The turn's thread decides its end while he presses 停止: whichever comes first holds."""
        for _ in range(20):
            job = self.running_job()
            self.click(silence="1")
            ended, ready = {}, threading.Barrier(2)

            def end(job=job, ended=ended, ready=ready):
                ready.wait(5)
                ended.update(turn_worker._decided_end(JobCancelled("stopped"), job, False))

            thread = threading.Thread(target=end)
            thread.start()
            ready.wait(5)
            self.click(by="web")
            thread.join(5)
            self.assertIn((ended["status"], job.cancel_requested_by), (("cancelled", "web"), ("failed", "")))
            self.assertIsNone(self.asked())
            (self.ctx.state_dir / "jobs" / "om_m7.json").unlink()


class TopicSwitchTest(pools.WorkerFailoverCase):
    """An ordinary topic: the 备用池's own rules for what may take over, moved only because it was asked."""

    def setUp(self):
        super().setUp()
        self.env = SimpleNamespace(topics=self.app.topics, runtime=self.app.runtime)
        self.app.topics.runtime.availability_health = {}
        self.now = time.time()

    def running(self, job_id=2, **fields):
        """The topic's turn ``job_id``, running and silent since ten minutes ago."""
        at, mid = int(time.time()) - 600, f"om_m{job_id}"
        record = upsert_job_record(
            self.ctx.state_dir, mid, topic_id=self.source.topic_id, chat_id="chat", job_id=job_id, message_id=mid,
            reply_to_message_id=self.source.reply_to_message_id, status="running", kind="chat", sender_id="owner",
            backend="codex", harness_id="codex", model="codex-model", effort="high", model_settings_snapshot=True,
            binding_revision=self.topic().get("binding_revision", 1), user_text="把报告写完", prompt_text="把报告写完",
            workdir=str(self.work), workspace_name=self.source.workspace_name, history_path=str(self.source.history_path),
            timings={"backend_requested": at, "backend_started": at}, **{first_output.WAIT: {"stage": "waiting", "since": at}, **fields})
        return SimpleNamespace(job_id=job_id, message_id=mid, chat_id="chat", topic_id=self.source.topic_id), record

    def view(self, record, **activity):
        """What the page is told, each time as long after the last as the backup it shows is kept."""
        self.now += silent_switch.KEPT_SECONDS
        return silent_switch.view(self.env, self.ctx.state_dir, record, activity, self.now)

    def test_the_page_is_told_the_backup_it_would_go_on_with_or_why_there_is_none(self):
        self.pool(pools.TO_CLAUDE)
        _, record = self.running()
        self.assertEqual((self.view(record)["backup"], self.view(record)["route"]), ("Claude Code · Model（high）", "Codex · Codex Model"))
        self.assertIsNone(self.view(record, first_output=1))
        self.assertIsNone(self.view(record, has_steps=True))
        self.pool(pools.TO_CLAUDE, enabled=False)
        self.assertEqual(self.view(record)["backup_why"], silent_switch.POOL_OFF)
        self.pool()
        self.assertEqual(self.view(record)["backup_why"], silent_switch.NO_ROUTE)
        self.pool(pools.TO_CLAUDE)
        self.app.runtime.jobs.by_id[9] = make_job(job_id=9, chat_id="chat", message_id="om_m9", topic_id=self.source.topic_id)
        self.assertIn("后面还排着 1 条消息", self.view(record)["backup_why"])

    def test_a_sync_pass_does_not_judge_the_backup_again_and_a_click_does(self):
        self.pool(pools.TO_CLAUDE)
        _, record = self.running()
        with mock.patch.object(silent_switch, "backup_for", wraps=silent_switch.backup_for) as judged:
            for _ in range(5):
                shown = silent_switch.view(self.env, self.ctx.state_dir, record, {}, self.now)
            self.assertEqual((shown["backup"], judged.call_count), ("Claude Code · Model（high）", 1))
            self.pool(pools.TO_CLAUDE, enabled=False)
            with self.assertRaisesRegex(ValueError, silent_switch.POOL_OFF):
                silent_switch.ask(self.env, self.ctx.state_dir, record, {}, "op1")
            self.assertEqual(self.view(record)["backup_why"], silent_switch.POOL_OFF)

    def test_asked_while_it_waits_the_turn_goes_on_on_the_backup_and_the_route_rests(self):
        self.pool(pools.TO_CLAUDE)
        job, record = self.running()
        with mock.patch.object(runner_ipc, "forward_card_action", return_value=True) as told:
            words = silent_switch.ask(self.env, self.ctx.state_dir, record, {}, "op1")
            self.assertIn("Claude Code · Model（high）", words)
            self.assertEqual(told.call_args.args[3]["silence"], "1")
            record = find_job_record(self.ctx.state_dir, record["key"])
            self.assertTrue(self.view(record)["switching"])
            self.assertEqual(silent_switch.ask(self.env, self.ctx.state_dir, record, {}, "op2"), "已经在切备用模型了")
            self.assertEqual(told.call_count, 1)
        upsert_job_record(self.ctx.state_dir, record["key"], status="failed", failure_code="request_hung")
        self.assertTrue(self.after(job))
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertEqual(len(self.queued()), 1)
        mark = self.topic()[pools.rules.FIELD]
        self.assertEqual((mark["reason"], mark["auto"]), ("request_hung", False))
        self.assertTrue(pools.rules.resting(self.ctx.state_dir, "codex", "codex-model", time.time()))

    def test_stopped_before_the_bridge_took_its_end_it_does_not_go_on_on_the_backup(self):
        """Its runner has written the hung end and gone; 停止 pressed before this Bridge looked, and it switched all the same."""
        self.pool(pools.TO_CLAUDE)
        stop = {"kind": "bridge_job_stop", "message_id": "om_m2", "job_id": "2"}
        for way in ("page", "card"):
            with self.subTest(way):
                shown, record = self.running()
                job = make_job(job_id=2, chat_id="chat", message_id=shown.message_id, topic_id=shown.topic_id, execution_started=True,
                               detached_run_dir=Path("/runs/2"))
                self.app.runtime.jobs.by_id[2] = job
                upsert_job_record(self.ctx.state_dir, record["key"], status="failed", failure_code="request_hung",
                                  **{first_output.SWITCH: {"at": 1, "by": "owner"}})
                if way == "page":
                    ops = web_ops.Ops(self.app.butler_env, self.app.web_message)
                    with mock.patch.object(self.app.runtime.access, "owner_space", return_value="chat"), \
                            mock.patch.object(self.app.runtime.access, "owner_chat", return_value="chat"):
                        said = ops.run({"kind": "stop", "op_id": "op-1", "topic_key": shown.topic_id, "payload": {"target_job_id": "2"}})
                    self.assertEqual(said, ("done", "#2 已结束；不再换备用模型接着做"))
                else:
                    self.assertTrue(self.codex.controls.cancel_reply_job_from_card(self.source, stop, "chat", "om_click", operator="owner"))
                self.assertFalse(self.after(shown))
                self.assertEqual((self.topic()["harness_id"], self.queued()), ("codex", []))
                (self.ctx.state_dir / "jobs" / f"{record['key']}.json").unlink()
        self.app.runtime.jobs.by_id.clear()

    def ask_unsent(self, record, **how):
        """The click while no task runner takes it (``how``: ``forward_card_action``'s); what was said in Feishu meanwhile."""
        with mock.patch.object(runner_ipc, "forward_card_action", **(how or {"return_value": False})), \
                mock.patch.object(self.codex.controls.messenger, "reply") as said:
            try:
                return silent_switch.ask(self.env, self.ctx.state_dir, record, {}, "op1"), said.call_count
            except ValueError as exc:
                return exc, said.call_count

    def test_asked_of_a_turn_whose_process_cannot_be_reached_it_fails_and_the_page_may_ask_again(self):
        """Answered 正在停下 with nobody to stop it, the page said it was switching until the turn ended, and Feishu that it had."""
        self.pool(pools.TO_CLAUDE)
        cases = (("not here", None, {}), ("a runner of its own", "/runs/7", {}), ("its inbox", "/runs/7", {"side_effect": OSError(28, "full")}))
        for number, (name, directory, how) in enumerate(cases, 20):
            with self.subTest(name):
                job, record = self.running(number)
                self.app.runtime.jobs.by_id.clear()
                if directory:
                    self.app.runtime.jobs.by_id[number] = make_job(job_id=number, chat_id="chat", message_id=job.message_id,
                                                                   topic_id=job.topic_id, detached_run_dir=Path(directory))
                said, sent = self.ask_unsent(record, **how)
                self.assertRegex(str(said), "连不上，没有切备用$")
                self.assertEqual(sent, 0)
                record = find_job_record(self.ctx.state_dir, record["key"])
                self.assertFalse(record.get(first_output.SWITCH))
                self.assertNotIn("switching", self.view(record))
        self.app.runtime.jobs.by_id.clear()

    def test_asked_of_a_turn_this_process_runs_itself_it_is_stopped_here(self):
        self.pool(pools.TO_CLAUDE)
        shown, record = self.running(30)
        job = make_job(job_id=30, chat_id="chat", message_id=shown.message_id, topic_id=shown.topic_id)
        job.execution_started, job.activity_monitor = True, SimpleNamespace(output_at=None, reasoning_at=None)
        self.app.runtime.jobs.by_id[30] = job
        self.addCleanup(self.app.runtime.jobs.by_id.clear)
        said, sent = self.ask_unsent(record)
        self.assertIn("正在停下这一轮", str(said))
        self.assertEqual((job.cancel_event.is_set(), job.hung_stop["switch"], sent), (True, True, 0))

    def test_the_page_waits_on_no_check_of_the_backup_and_a_click_makes_it(self):
        self.pool(pools.TO_CLAUDE)
        _, record = self.running()
        modes = []
        real = availability.evaluate
        with mock.patch.object(availability, "evaluate", side_effect=lambda *a, **kw: modes.append(kw["mode"]) or real(*a, **kw)), \
                mock.patch.object(runner_ipc, "forward_card_action", return_value=True):
            self.assertIn("backup", self.view(record))
            self.assertEqual(set(modes), {"fast"})
            modes.clear()
            silent_switch.ask(self.env, self.ctx.state_dir, record, {}, "op1")
        self.assertEqual(modes[-1], "preflight")

    def test_a_hung_turn_nobody_asked_about_moves_nothing_by_itself(self):
        self.pool(pools.TO_CLAUDE)
        job, _ = self.failed(code="request_hung")
        self.assertFalse(self.after(job))
        self.assertEqual((self.topic()["harness_id"], self.queued()), ("codex", []))

    def test_asked_of_one_that_answered_thinks_or_ended_nothing_is_stopped(self):
        self.pool(pools.TO_CLAUDE)
        cases = (({"first_output": 1}, {}, silent_switch.ANSWERED),
                 ({}, {first_output.WAIT: {"stage": "thinking", "since": 1}}, "模型已经在思考"),
                 ({}, {first_output.WAIT: {"stage": "preparing", "since": 1}}, "还在准备运行环境"))
        for number, (activity, fields, words) in enumerate(cases, 2):
            _, record = self.running(number, **fields)
            with mock.patch.object(runner_ipc, "forward_card_action") as told, self.assertRaisesRegex(ValueError, words):
                silent_switch.ask(self.env, self.ctx.state_dir, record, activity, "op1")
            told.assert_not_called()
            self.assertFalse(find_job_record(self.ctx.state_dir, record["key"]).get(first_output.SWITCH))
        _, record = self.running(9)
        upsert_job_record(self.ctx.state_dir, record["key"], status="done")
        with self.assertRaisesRegex(ValueError, "已经结束"):
            silent_switch.ask(self.env, self.ctx.state_dir, record, {}, "op1")


class SchedulerSwitchTest(chains.SchedulerCase):
    """The butler's and the leads': the same pick their failed turns make, in both the view and the move."""

    def record(self, **fields):
        at = int(time.time()) - 600
        return upsert_job_record(self.state, fields.get("message_id", "om_7"), **{
            "job_id": 7, "message_id": "om_7", "chat_id": "oc_dm", "topic_id": self.tid, "backend": "claude",
            "model": "claude-opus-4-6", "effort": "high", "status": "running",
            "timings": {"backend_requested": at, "backend_started": at}, first_output.WAIT: {"stage": "waiting", "since": at}, **fields})

    def view(self, record=None):
        """What the page is told, judged anew."""
        silent_switch._kept.clear()
        env = SimpleNamespace(topics=SimpleNamespace(runtime=self.app.runtime, apps=self.apps), runtime=self.app.runtime)
        return silent_switch.view(env, self.state, record or self.record(), {}, time.time())

    def test_a_backup_that_rests_is_said_to_and_not_counted_as_one_that_can(self):
        """It said 现在没有能切的：管家和负责人有 1 个可用备用."""
        self.chain(chains.CODEX)
        pool_rules.rest(self.state, "codex", "gpt-5.4", "rate_limited", None, time.time())
        found = self.view()
        self.assertNotIn("backup", found)
        self.assertNotIn("可用备用", found["backup_why"])
        self.assertRegex(found["backup_why"], "^Codex · .*还在冷却$")

    def test_what_the_page_offers_is_what_the_turns_end_then_goes_on_with(self):
        """On the backup since the round's first turn was refused, the primary (which a refusal rests not) ran already: offered
        all the same, the click stopped the turn and nothing went on."""
        self.chain(chains.CODEX)
        for number in (1, 2):
            moved = self.turn_failed(number, "policy_refusal", now=time.time() - 700 + number)
        self.assertTrue(moved, self.lines[-3:])
        on_backup = self.record(backend="codex", model="gpt-5.4", retry_of="om_2", retry_of_job_id=2)
        found = self.view(on_backup)
        self.assertNotIn("backup", found)
        self.assertRegex(found["backup_why"], "^Claude Code · .*这一轮已经试过$")
        self.assertFalse(self.turn_failed(7, "request_hung", backend="codex", model="gpt-5.4", retry_of="om_2", now=time.time()))
        later = self.record(backend="codex", model="gpt-5.4", job_id=8, message_id="om_8", retry_of=None)
        self.assertIn("backup", self.view(later))  # Another message's round has not been on it.

    def test_one_look_reads_the_settings_once(self):
        self.chain(chains.MASO, chains.CODEX)
        record = self.record()
        for routes, field in (((chains.MASO, chains.CODEX), "backup"), ((chains.MASO,), "backup_why")):
            self.chain(*routes)
            with mock.patch.object(butler_settings, "load", wraps=butler_settings.load) as loads:
                self.assertIn(field, self.view(record))
            self.assertEqual(loads.call_count, 1, field)

    def test_the_backup_named_is_the_one_the_turn_then_goes_on_with(self):
        self.chain(chains.MASO)
        found = self.view()
        self.assertNotIn("backup", found)
        self.assertIn("管家和负责人没有备用能接手", found["backup_why"])
        self.chain(chains.MASO, chains.CODEX)
        found = self.view()
        self.assertIn("gpt-5.4", found["backup"].lower().replace(" ", "-"))
        self.assertTrue(self.turn_failed(7, "request_hung", now=time.time()))
        self.assertEqual(self.queued[-1][:2], ("codex", "gpt-5.4"))
        self.assertEqual(self.running()[0], "codex")

    def test_one_stopped_once_it_had_hung_does_not_go_on(self):
        """The butler's and the leads' hung turns go on by themselves, asked or not: what a stop calls off is on the record."""
        self.chain(chains.MASO, chains.CODEX)
        self.record(status="failed", failure_code="request_hung")
        pool_rules.stay(self.state, "om_7")
        self.assertFalse(self.turn_failed(7, "request_hung", now=time.time()))
        self.assertEqual((self.queued, self.running()[0]), ([], "claude"))

    def test_a_turn_of_a_model_that_is_no_longer_the_setting_is_offered_none(self):
        self.chain(chains.CODEX)
        self.assertEqual(self.view(self.record(model="claude-sonnet-4-6"))["backup_why"], silent_switch.NOT_ACTIVE)


if __name__ == "__main__":
    unittest.main()
