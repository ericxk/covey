"""首包长静默: why a running turn has said nothing yet (core/first_output.py, core/longtask.py ``model_wait``), what the page is told
of it (``progress.silence``), and 切备用重试 (app/turns/silent_switch.py): only a turn whose model neither answered nor began to
think is ended for it, by its own click, and it goes on on a backup the owner set."""
from __future__ import annotations

import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_scheduler_backup_chain as chains
import test_worker_failover as pools
from support import make_job
from support.processes import leftover_check

from covey.app import butler_harness, runner_ipc
from covey.app.butler import unstick
from covey.app.turns import silent_switch
from covey.app.turns import worker as turn_worker
from covey.app.turns import worker_failover as moves
from covey.core import first_output, longtask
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

    def test_a_stop_of_his_own_after_it_ends_the_turn_as_his(self):
        job = self.running_job()
        self.click(silence="1")
        self.click(by="web")
        ended = turn_worker._turn_from_exception(JobCancelled("stopped"), job, False)
        self.assertEqual((ended["status"], job.cancel_requested_by), ("cancelled", "web"))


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
        return upsert_job_record(self.state, "om_7", **{
            "job_id": 7, "message_id": "om_7", "chat_id": "oc_dm", "topic_id": self.tid, "backend": "claude",
            "model": "claude-opus-4-6", "effort": "high", "status": "running",
            "timings": {"backend_requested": at, "backend_started": at}, first_output.WAIT: {"stage": "waiting", "since": at}, **fields})

    def test_the_backup_named_is_the_one_the_turn_then_goes_on_with(self):
        env = SimpleNamespace(topics=SimpleNamespace(runtime=self.app.runtime, apps=self.apps), runtime=self.app.runtime)
        self.chain(chains.MASO)
        found = silent_switch.view(env, self.state, self.record(), {}, time.time())
        self.assertNotIn("backup", found)
        self.assertIn("管家和负责人没有备用能接手", found["backup_why"])
        self.chain(chains.MASO, chains.CODEX)
        found = silent_switch.view(env, self.state, self.record(), {}, time.time() + silent_switch.KEPT_SECONDS)
        self.assertIn("gpt-5.4", found["backup"].lower().replace(" ", "-"))
        self.assertTrue(self.fail(7, "request_hung", now=time.time()))
        self.assertEqual(self.queued[-1][:2], ("codex", "gpt-5.4"))
        self.assertEqual(self.running()[0], "codex")

    def test_a_turn_of_a_model_that_is_no_longer_the_setting_is_offered_none(self):
        self.chain(chains.CODEX)
        env = SimpleNamespace(topics=SimpleNamespace(runtime=self.app.runtime, apps=self.apps), runtime=self.app.runtime)
        found = silent_switch.view(env, self.state, self.record(model="claude-sonnet-4-6"), {}, time.time())
        self.assertEqual(found["backup_why"], silent_switch.NOT_ACTIVE)


if __name__ == "__main__":
    unittest.main()
