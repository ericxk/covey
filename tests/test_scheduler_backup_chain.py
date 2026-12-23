"""The butler's and the project leads' backup models: which saved routes can take over (app/butler_harness.py ``judged``, the one
judgement of the settings page, the health check and the move itself), when a turn of theirs moves (app/turns/scheduler_failover.py),
what a move hands over, and the one notice when nothing is left. Kept in the state directory of either storage mode."""
from __future__ import annotations

import ast
import json
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_web_settings as web_base
from support import quiet
from support.butler import switch_on
from support.processes import leftover_check
from support.state_db import db_home, file_home
from support.world import UnifiedCase

from covey.app import butler_harness, health
from covey.app.launch import switch_handoff
from covey.app.turns import quota_failure
from covey.app.turns import scheduler_failover as turn_failover
from covey.app.web import web_settings, web_switch
from covey.cards import settings_rows
from covey.core import acp_agents, butler_settings, first_output, projects, providers, quota
from covey.core import butler as butler_contract
from covey.core import scheduler_failover as core_failover
from covey.core import worker_failover as pool_rules
from covey.core.butler_settings import WorkerFailover, WorkerRoute
from covey.core.jobs import find_job_record, update_job_record_if, upsert_job_record
from covey.core.state import write_json
from covey.core.topics import load_topic, read_topic, topic_file
from covey.service import doctor_words

setUpModule, tearDownModule = leftover_check(timeout=5)

REPO = Path(__file__).resolve().parents[1]
MASO = WorkerRoute("acp", "maso/gemini-4-neon", "")
CODEX = WorkerRoute("codex", "gpt-5.4", "high")
FLUX = WorkerRoute("claude", "flux/claude-opus-4-6", "high")  # Claude Code through another provider: a limit of its own.
GONE = WorkerRoute("claude", "gonegw/claude-opus-5", "high")  # Saved before its gateway's plugin was taken away.
T0 = 1_770_000_000.0


class SchedulerCase(UnifiedCase):
    """The butler on claude:claude-opus-4-6 with a 备用池 of ``chain``; every requeue is kept in ``queued``."""

    def setUp(self):
        super().setUp()
        switch_on(self)
        self.app.runtime.access.remember_owner_chat("oc_dm")
        acp_agents.configure({"maso": {"display": "MASO", "command": ["/absolute/maso-acp"]}})
        self.addCleanup(acp_agents.configure, {})
        self.apps = {name: self.app.apps[name] for name in ("claude", "codex")}
        self.sent = []
        self.gateway = SimpleNamespace(
            runtime=self.app.runtime, apps=self.apps, topics=self.app.topics, web_sync=None, voice=self.app.voice,
            messenger=SimpleNamespace(send_message=lambda *a, **kw: self.sent.append(a[2]) or True))
        self.state = self.ctx.state_dir
        self.tid = butler_contract.butler_topic_id("oc_dm")
        self.seed(self.tid, main_thread=True)
        self.queued = []
        for name, app in self.apps.items():
            self.enterContext(mock.patch.object(app.controls, "requeue", side_effect=lambda *a, _name=name, **kw:
                                                self.queued.append((_name, kw["model_override"][0], kw["queued_note"]))))
        self.enterContext(mock.patch.object(quota_failure, "own_login", return_value=False))
        flux = providers.Provider("flux", "claude", "Flux", "flux/", "Flux")
        self.enterContext(mock.patch.object(providers, "providers", return_value=(*providers.CORE_PROVIDERS, flux)))
        self.lines = quiet(self.app)

    def chain(self, *routes, enabled=True, on_refusal=True):
        butler_settings.update(self.state, harness="claude", model="claude-opus-4-6", effort="high",
                               fallback=butler_settings.FallbackChoice(),
                               worker_failover=WorkerFailover(enabled=enabled, on_refusal=on_refusal, chain=routes))

    def seed(self, topic_id, **extra):
        write_json(topic_file(self.state, topic_id), {
            "topic_id": topic_id, "chat_id": "oc_dm", "harness_id": "claude", "model": "claude-opus-4-6", "effort": "high",
            "workspace_name": "main", "workdir": str(self.work), "binding_revision": 1, **extra})

    def turn_failed(self, number, code="quota_exhausted", *, topic="", backend="claude", model="claude-opus-4-6", now=T0, **fields):
        """The turn ``number`` of the scheduler topic failed so; whether it went on by itself."""
        mid = f"om_{number}"
        upsert_job_record(self.state, mid, **{
            "job_id": number, "message_id": mid, "reply_to_message_id": mid, "chat_id": "oc_dm", "topic_id": topic or self.tid,
            "sender_id": self.app.runtime.owner_open_id, "backend": backend, "model": model, "effort": "high",
            "workspace_name": "main", "workdir": str(self.work), "prompt": "查一下", "status": "failed", "failure_code": code,
            "created_at": now, "updated_at": now, **fields})
        job = SimpleNamespace(job_id=number, message_id=mid, chat_id="oc_dm", topic_id=topic or self.tid)
        return turn_failover.after_turn(self.gateway, self.apps[backend], job, self.ctx, now=now)

    def running(self):
        found = butler_harness.effective(self.state, self.apps)
        return found["harness"], found["model"]


class JudgedTest(SchedulerCase):
    def test_a_backup_that_cannot_take_the_bridges_tools_is_no_backup_of_theirs(self):
        self.chain(MASO, CODEX)
        apps = {**self.apps, "acp": SimpleNamespace(backend=None, harness=SimpleNamespace(context=self.ctx))}
        with mock.patch.object(butler_harness, "takes_tools", side_effect=lambda app, **kw: app is not apps["acp"]):
            routes = butler_harness.backup_routes(self.state, apps, butler_harness.configured(self.state, apps))
            self.assertEqual([row["why"] for row in routes], [butler_harness.NO_TOOLS, ""])
            self.assertEqual([row["harness"] for row in butler_harness.backup_candidates(self.state, apps)], ["codex"])
            self.assertEqual(butler_harness.backup_report(self.state, apps)["ready"], 1)
            self.chain(MASO)
            report = butler_harness.backup_report(self.state, apps)
            self.assertEqual((report["ready"], report["issue"]), (0, "none_ready"))
            self.assertIn("接不了 Bridge 工具", report["words"])

    def test_one_not_enabled_here_or_on_the_primarys_own_limit_is_said_so(self):
        self.chain(MASO, WorkerRoute("claude", "claude-opus-4-5", "high"), WorkerRoute("claude", "claude-sonnet-4-6", "high"), FLUX)
        routes = butler_harness.backup_routes(self.state, self.apps, butler_harness.configured(self.state, self.apps))
        # An account's Opus and its Sonnet are two limits.
        self.assertEqual([row["why"] for row in routes], [butler_harness.OFF, butler_harness.SAME_POOL, "", ""])

    def test_one_whose_gateway_is_gone_is_no_backup_nor_the_one_an_older_release_is_left_with(self):
        """The settings page said its row was gone and, above it, that the butler had a backup ready."""
        self.chain(GONE)
        report = butler_harness.backup_report(self.state, self.apps)
        self.assertEqual((report["ready"], report["issue"]), (0, "none_ready"))
        self.assertIn("模型已失效", report["words"])
        self.assertEqual(butler_harness.backup_candidates(self.state, self.apps), [])
        self.assertTrue(turn_failover.note_backups(self.app.runtime, self.state, self.apps)["issue"])
        page = web_settings.WebSettings(SimpleNamespace(state_dir=self.state, profile=self.ctx.profile, topics=self.app.topics,
                                                        runtime=self.app.runtime, settings=None))
        kept = page._legacy_fallback_for(True, (GONE, CODEX))
        self.assertEqual((kept.harness, kept.model, kept.effort), ("codex", "gpt-5.4", "high"))
        self.assertEqual(page._legacy_fallback_for(True, (GONE,)), butler_settings.FallbackChoice())
        self.assertEqual(page._legacy_fallback_for(False, (CODEX,)), butler_settings.FallbackChoice())

    def test_no_backup_asked_for_is_no_trouble_and_an_empty_pool_that_is_on_is(self):
        self.chain(enabled=False)
        self.assertEqual(butler_harness.backup_report(self.state, self.apps)["issue"], "")
        self.chain()
        self.assertEqual(butler_harness.backup_report(self.state, self.apps)["issue"], "empty")

    def test_the_health_check_says_it_only_while_none_can_take_over(self):
        self.chain(MASO)
        report = turn_failover.note_backups(self.app.runtime, self.state, self.apps)
        body = health.bridge_snapshot(self.app.runtime, [], self.state)
        self.assertEqual(body["scheduler_backup"], report)
        rows = doctor_words.scheduler_backup_rows(body["scheduler_backup"])
        self.assertEqual(rows[0][1], report["words"])
        self.assertIn("补上可用备用", rows[0][2])
        self.chain(CODEX)
        turn_failover.note_backups(self.app.runtime, self.state, self.apps)
        self.assertNotIn("scheduler_backup", health.bridge_snapshot(self.app.runtime, [], self.state))
        self.assertEqual(doctor_words.scheduler_backup_rows({}), [])

    def test_neither_the_start_nor_a_save_fails_when_the_backups_cannot_be_judged(self):
        self.chain(MASO)
        with mock.patch.object(butler_harness, "backup_report", side_effect=OSError("disk")):
            report = turn_failover.note_backups(self.app.runtime, self.state, self.apps)
        self.assertEqual((report["issue"], self.app.runtime.scheduler_backup_health), ("", report))
        self.assertIn("scheduler backup not judged: OSError: disk", self.lines)

    def test_a_saved_backup_is_judged_in_one_place(self):
        """``takes_tools`` of a backup is asked by app/butler_harness.py alone (``judged``), and once more as a move is made
        (``backup_usable``): a second copy of the judgement had the settings page show a backup the move then skipped."""
        allowed = {"covey/app/butler_harness.py", "covey/app/turns/scheduler_failover.py",
                   # Of the model the owner picks for the butler or a lead to run on, no backup.
                   "covey/app/binding_switch.py", "covey/app/web/web_switch.py"}
        asks = set()
        for path in (REPO / "covey" / "app").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "takes_tools" not in text or not ("worker_failover" in text or "scheduler_failover" in text):
                continue
            if any(isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "takes_tools"
                   for node in ast.walk(ast.parse(text))):
                asks.add(str(path.relative_to(REPO)))
        self.assertEqual(asks, allowed, "judge a saved backup with butler_harness.judged")


class MoveTest(SchedulerCase):
    def test_a_route_that_cannot_take_over_is_passed_and_the_next_one_runs_the_turn(self):
        self.chain(MASO, CODEX)
        self.assertTrue(self.turn_failed(1))
        self.assertEqual(self.queued[-1][:2], ("codex", "gpt-5.4"))
        self.assertEqual((self.running(), self.sent), (("codex", "gpt-5.4"), []))

    def test_the_second_server_fault_in_a_row_moves_and_a_turn_that_went_well_starts_over(self):
        self.chain(CODEX)
        self.assertFalse(self.turn_failed(1, "server_fault"))
        self.turn_failed(2, "", status="done", now=T0 + 10)
        self.assertFalse(self.turn_failed(3, "server_fault", now=T0 + 20))
        self.assertTrue(self.turn_failed(4, "server_fault", now=T0 + 30))
        self.assertEqual(self.running(), ("codex", "gpt-5.4"))

    def test_the_second_refusal_within_the_hour_moves_one_alone_or_with_the_switch_off_does_not(self):
        self.chain(CODEX)
        self.assertFalse(self.turn_failed(1, "policy_refusal"))
        self.turn_failed(2, "", status="done", now=T0 + 10)  # What was refused was one message: the next may be refused all the same.
        self.assertFalse(self.turn_failed(3, "policy_refusal", now=T0 + 3700))
        self.assertTrue(self.turn_failed(4, "policy_refusal", now=T0 + 3800))
        self.assertEqual(self.running(), ("codex", "gpt-5.4"))
        core_failover.restore(self.state, reason="test", now=T0 + 3900)
        self.chain(CODEX, on_refusal=False)
        self.assertFalse(self.turn_failed(5, "policy_refusal", now=T0 + 3950))
        self.assertFalse(self.turn_failed(6, "policy_refusal", now=T0 + 3960))

    def test_a_refusal_the_older_model_retries_is_counted_and_moves_nothing_yet(self):
        self.chain(CODEX)
        self.assertFalse(self.turn_failed(1, "policy_refusal"))
        self.assertFalse(self.turn_failed(2, "policy_refusal", policy_retry_state="pending", now=T0 + 10))
        self.assertEqual((self.queued, self.running()[0]), ([], "claude"))

    def test_one_message_refused_on_its_retries_too_is_one_refusal_and_a_second_message_is_another(self):
        """The first refusal's own retry on the older model counted as the second: one message moved the butler and every lead."""
        lead = projects.lead_topic_id("oc_dm", "proj_1")
        self.seed(lead, project={"key": "proj_1", "role": "lead"})
        self.chain(CODEX)
        with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}), \
                mock.patch.object(projects, "lead_standing", side_effect=lambda state, topic, *a, **kw:
                                  projects.LIVE_LEAD if topic == lead else ""):
            self.assertFalse(self.turn_failed(1, "policy_refusal", topic=lead, policy_retry_state="pending"))
            self.assertFalse(self.turn_failed(2, "policy_refusal", topic=lead, model="claude-opus-4-5", retry_of="om_1", retry_of_job_id=1,
                                       policy_retry={"of": "om_1"}, now=T0 + 15))
            self.assertFalse(self.turn_failed(3, "policy_refusal", topic=lead, retry_of="om_2", retry_of_job_id=2, now=T0 + 30))
            self.assertEqual((self.queued, self.running()[0]), ([], "claude"))
            self.assertTrue(self.turn_failed(4, "policy_refusal", topic=lead, now=T0 + 60), self.lines[-3:])
        self.assertEqual(self.running(), ("codex", "gpt-5.4"))

    def test_a_request_that_hung_moves_whatever_the_accounts_have_left_and_a_limit_of_another_does_not(self):
        """切备用重试 of a butler with more than one Claude account stopped its turn and moved nothing."""
        self.chain(CODEX)
        healthy = {"pooled": True, "accounts": [{"alias": "a", "state": quota.OK}, {"alias": "b", "state": quota.OK}]}
        with mock.patch.object(quota_failure, "own_login", return_value=True), \
                mock.patch.object(quota_failure, "snapshot", return_value=healthy) as read:
            self.assertFalse(self.turn_failed(1, "quota_exhausted"))
            self.assertTrue(any("active_subpool_healthy" in line for line in self.lines))
            read.reset_mock()
            self.assertTrue(self.turn_failed(2, "request_hung", now=T0 + 60), self.lines[-3:])
            read.assert_not_called()
        self.assertEqual(self.running(), ("codex", "gpt-5.4"))
        record = {"backend": "claude", "model": "claude-opus-4-6", "key": "om_3", "failure_code": "request_hung"}
        self.assertEqual(core_failover.lasting(self.state, "claude", "claude-opus-4-6", record, "request_hung",
                                               claude_snapshot=healthy, now=T0), (True, "request_hung"))

    def test_the_butler_and_a_lead_that_follows_it_move_alike(self):
        lead = projects.lead_topic_id("oc_dm", "proj_1")
        self.seed(lead, project={"key": "proj_1", "role": "lead"})
        for topic in (self.tid, lead):
            with self.subTest(topic="lead" if topic == lead else "butler"), \
                    mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}), \
                    mock.patch.object(projects, "lead_standing", return_value=projects.LIVE_LEAD if topic == lead else ""):
                self.chain(MASO, CODEX)
                self.queued.clear()
                self.assertTrue(self.turn_failed(1 if topic == lead else 2, topic=topic), self.lines[-3:])
                self.assertEqual(self.queued[-1][:2], ("codex", "gpt-5.4"))
                self.assertEqual(load_topic(self.state, topic)["harness_id"], "codex")
                turn_failover.restore_primary(self.state, self.apps, runtime=self.app.runtime)
                self.assertEqual(self.running(), ("claude", "claude-opus-4-6"))

    def test_a_round_tries_each_route_once_then_tells_the_owner_once_an_outage(self):
        self.chain(CODEX, FLUX)
        self.assertTrue(self.turn_failed(1))
        self.assertTrue(self.turn_failed(2, backend="codex", model="gpt-5.4", retry_of="om_1", retry_of_job_id=1, now=T0 + 60), self.lines[-3:])
        self.assertEqual(self.running(), ("claude", "flux/claude-opus-4-6"))
        self.assertFalse(self.turn_failed(3, model="flux/claude-opus-4-6", retry_of="om_2", retry_of_job_id=2, now=T0 + 120))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("管家和负责人暂时没有能用的模型", self.sent[0])
        for name in ("gpt-5.4", "claude-opus-4-6"):
            self.assertIn(name, self.sent[0])
        self.assertFalse(self.turn_failed(4, model="flux/claude-opus-4-6", now=T0 + 180))
        self.assertEqual(len(self.sent), 1)  # The same outage: not said again.
        self.turn_failed(5, "", model="flux/claude-opus-4-6", status="done", now=T0 + 240)
        self.assertFalse(self.turn_failed(6, model="flux/claude-opus-4-6", now=T0 + 300))
        self.assertEqual(len(self.sent), 2)  # It worked in between: a new one.

    def test_the_owner_puts_it_back_on_the_primary_from_any_backup_of_the_chain(self):
        self.chain(MASO, FLUX, CODEX)
        core_failover.activate(self.state, primary=butler_harness.configured(self.state, self.apps),
                               backup={"harness": "codex", "model": "gpt-5.4", "effort": "high"}, reason_code="quota_exhausted",
                               now=time.time())
        self.assertEqual(self.running(), ("codex", "gpt-5.4"))
        env = SimpleNamespace(runtime=self.app.runtime, topics=self.app.topics, state_dir=self.state, web_sync=None,
                              profile=self.ctx.profile, settings=self.app.butler_env.settings)
        with mock.patch("covey.app.web.web_launch.model_choice", return_value=(
                "claude", "claude:claude-opus-4-6", {"harness": "claude", "bridge_tools": True}, "high", "")):
            web_switch.switch_butler(env, "op-1", "oc_dm", {"model": "claude:claude-opus-4-6", "effort": "high"})
        self.assertEqual(self.running(), ("claude", "claude-opus-4-6"))


class HandoffTest(SchedulerCase):
    def test_the_backups_first_turn_is_told_of_the_move_and_the_failed_message_may_still_be_retried(self):
        self.chain(CODEX)
        self.assertTrue(self.turn_failed(1))
        topic = load_topic(self.state, self.tid)
        move = topic[core_failover.MOVE]
        self.assertEqual((move["from"]["model"], move["to"]["model"], move["failover"]["reason"], move["summary"]),
                         ("claude-opus-4-6", "gpt-5.4", "quota_exhausted", False))
        self.assertNotIn("switches", topic)  # Those would make the failed turn's own card stale.
        ctx = turn_failover._target_context(self.apps["codex"], self.state, topic, find_job_record(self.state, "om_1"))
        shown = switch_handoff.with_scheduler_move(ctx, read_topic(ctx))
        self.assertIs(shown["switches"][-1]["summary"], False)
        # A turn that finished with a session of its own on the backup has it all: not told again.
        upsert_job_record(self.state, "om_9", job_id=9, message_id="om_9", chat_id="oc_dm", topic_id=self.tid, status="done",
                          backend="codex", session_id="s-1", native_resume_allowed=True,
                          created_at=datetime.fromtimestamp(move["at"] + 5, timezone.utc).isoformat())
        self.assertNotIn("switches", switch_handoff.with_scheduler_move(ctx, read_topic(ctx)))


class SettingsPageTest(web_base.SettingsCase):
    """设置 → 模型 → 自动备用 says which backup the butler and the leads cannot use, and offers one they can."""

    def op(self, kind, option):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": f"op-{time.monotonic()}",
                                 "payload": {"what": "row", "kind": kind, "option": option}})

    def pool(self):
        return self.snap()["config"]["worker_failover"]

    def save(self, *routes):
        return self.op(settings_rows.WORKER_BACKUP_RULES, json.dumps(
            [{"harness": route[0], "model": route[1], "effort": "high"} for route in routes]))

    def test_a_backup_they_cannot_use_is_saved_marked_and_mended_with_what_the_page_offers(self):
        real = butler_harness.takes_tools
        self.assertEqual(self.op(settings_rows.WORKER_BACKUP, "on")[0], "done")
        with mock.patch.object(butler_harness, "takes_tools", side_effect=lambda app, model="", **kw:
                               app is not self.app.apps["codex"] and real(app, model, **kw)):
            state, words = self.save(("codex", "codex-model"))
            self.assertEqual(state, "done")  # An ordinary topic may still move to it.
            self.assertIn("接不了 Bridge 工具", words)
            pool = self.pool()
            self.assertIn("接不了 Bridge 工具", pool["chain"][0]["scheduler_why"])
            self.assertEqual((pool["scheduler"]["ready"], pool["scheduler"]["issue"]), (0, "none_ready"))
            self.assertEqual(self.app.runtime.scheduler_backup_health["issue"], "none_ready")
        self.assertEqual(self.save(("codex", "codex-model"))[0], "done")
        pool = self.pool()
        self.assertNotIn("scheduler_why", pool["chain"][0])
        self.assertEqual((pool["scheduler"]["ready"], pool["scheduler"]["issue"]), (1, ""))
        self.assertNotIn("suggest", pool["scheduler"])

    def test_an_empty_pool_is_offered_a_model_of_this_machine_that_the_page_can_save(self):
        self.assertEqual(self.op(settings_rows.WORKER_BACKUP, "on")[0], "done")
        scheduler = self.pool()["scheduler"]
        self.assertEqual((scheduler["ready"], scheduler["issue"]), (0, "empty"))
        with mock.patch.object(turn_failover, "backup_usable", return_value=(True, "")) as asked:
            suggest = self.pool()["scheduler"]["suggest"]
        self.assertEqual(asked.call_args.kwargs["mode"], "fast")  # The page waits on no check of a sign-in or a program.
        self.assertTrue(suggest["label"])
        self.assertEqual(self.op(settings_rows.WORKER_BACKUP_RULES, json.dumps([
            {key: suggest[key] for key in ("harness", "model", "effort")}]))[0], "done")
        self.assertEqual(self.pool()["scheduler"]["issue"], "")


class StorageModesTest(unittest.TestCase):
    """What the moves keep reads the same whichever way the state directory is stored."""

    def test_the_streaks_the_notice_and_the_waiting_turns_fields_in_both_modes(self):
        for mode, home_of in (("file", file_home), ("db", db_home)):
            with self.subTest(mode=mode):
                state = home_of(self).state
                key = core_failover.pool_identity(state, "codex", "gpt-5.4")["key"] + core_failover.FAULT
                self.assertEqual([core_failover.note_hit(state, key, f"j{n}", T0 + n) for n in range(2)], [1, 2])
                self.assertTrue(core_failover.claim_alert(state, "j1", T0))
                self.assertFalse(core_failover.claim_alert(state, "j2", T0))
                core_failover.clear_streak(state, "codex", "gpt-5.4")
                self.assertEqual(core_failover.note_hit(state, key, "j3", T0 + 3), 1)
                self.assertTrue(core_failover.claim_alert(state, "j3", T0))
                core_failover.drop_alert(state, "j3")
                self.assertTrue(core_failover.claim_alert(state, "j4", T0))
                wait = {"stage": first_output.WAITING, "since": int(T0)}
                upsert_job_record(state, "om_w", job_id=5, message_id="om_w", chat_id="oc_dm", topic_id="om_t", status="running",
                                  **{first_output.WAIT: wait})
                asked = {"at": T0, "by": "ou_owner"}
                self.assertIsNotNone(update_job_record_if(state, "om_w", lambda r: r.get("status") == "running",
                                                          **{first_output.SWITCH: asked}))
                record = find_job_record(state, "om_w")
                self.assertEqual((record[first_output.WAIT], record[first_output.SWITCH]), (wait, asked))
                upsert_job_record(state, "om_w", **{first_output.WAIT: None, first_output.SWITCH: None})
                record = find_job_record(state, "om_w")
                self.assertEqual([record.get(name) for name in (first_output.WAIT, first_output.SWITCH)], [None, None])
                self.assertEqual(pool_rules.rest(state, "codex", "gpt-5.4", "request_hung", None, T0),
                                 T0 + pool_rules.REST_SECONDS["request_hung"])


if __name__ == "__main__":
    unittest.main()
