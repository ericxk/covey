"""Business entries read and change a DB-mode state directory as they do a file-mode one: projects found by their chat, a
protected native session stays protected, a topic's archived turns still belong to it. Each case runs the production
entry in both modes, the DB one against a real 状态服务."""
from __future__ import annotations

import contextlib
import datetime
import errno
import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from support.processes import leftover_check
from support.records import write_job
from support.state_db import db_home, file_home

from covey.app.panels.first_import import FirstImport
from covey.app.turns import question_bounce, sessions as app_sessions
from covey.app.web.web_settings import WebSettings
from covey.backends.agy import accounts as agy_accounts
from covey.core import (attention_scan, checkpoint, devices, health_scan, job_archive, jobs, memory_words, memstore,
                        projects, session_guard, state_adapter, state_codecs, state_router, turn_index)
from covey.core.scan_io import Reads
from covey.core.maintenance import maintain
from covey.core.state import DAY, write_json
from covey.service import manager
from covey.service.down_notice import DownNotice
from covey.state import client, place

setUpModule, tearDownModule = leftover_check(timeout=5)

MODES = (("file", file_home), ("db", db_home))


class MemoryWordsTest(unittest.TestCase):
    """A memory's code in a reply is shown as its title, read again once the memory changed: in DB mode memory/.rev is
    never touched, so the memory tables' newest change says it."""

    def test_a_changed_title_is_shown_once_the_memory_changed(self):
        home = db_home(self)
        self.enterContext(mock.patch.dict(os.environ, {"COVEY_MEMORY": "1"}))
        entry = memstore.add(home.state, kind="note", scope="global", text="改完检查过就部署到本机。", title="旧标题",
                             said="owner", by="owner")
        self.assertEqual(memory_words.shown(f"按 {entry.code} 办", home.state), "按「旧标题」办")
        memstore.edit(home.state, entry.ref, title="新标题", who="owner")
        self.assertEqual(memory_words.shown(f"按 {entry.code} 办", home.state), "按「新标题」办")


class AttentionWindowTest(unittest.TestCase):
    def test_the_records_written_in_the_window_are_found_in_a_few_reads_whatever_their_number(self):
        home = db_home(self)
        folder = home.state / "questions"
        for n in range(6):
            write_json(folder / f"q_old{n}.json", {"token": f"q_old{n}", "topic_id": "t1", "status": "answered"})
        time.sleep(0.05)
        since = time.time()
        time.sleep(0.05)
        for n in range(6):
            write_json(folder / f"q_new{n}.json", {"token": f"q_new{n}", "topic_id": "t1", "status": "pending"})
        with mock.patch.object(attention_scan.deliveries, "CLOCK_SLACK", 0), \
                mock.patch.object(state_adapter, "call", wraps=state_adapter.call) as rpc:
            names, problems = attention_scan._written(folder, since, Reads(30))
        self.assertEqual((sorted(names), problems), ([f"q_new{n}.json" for n in range(6)], []))
        self.assertLessEqual(rpc.call_count, 3, "the rows and their change log, not each row and its log")


class DailyBriefingTest(unittest.TestCase):
    def test_the_briefings_settings_and_cooldown_are_read_in_either_mode(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                folder = state / health_scan.BRIEFINGS
                write_json(folder / health_scan.CONFIG, {"max_bugs_per_day": 7, "cooldown_days": 3})
                write_json(folder / health_scan.COOLDOWN, {"version": 1, "items": {"fix-a": {
                    "title": "修 A", "status": "skipped", "updated_at": "2026-12-20T09:00:00+08:00"}}})
                self.assertEqual(health_scan.load_settings(state), ({"max_bugs_per_day": 7, "cooldown_days": 3}, []))
                ledger = health_scan.load_cooldown(folder / health_scan.COOLDOWN)
                self.assertEqual(([item.key for item in ledger.items], ledger.loaded), (["fix-a"], True))


class ProjectsByChatTest(unittest.TestCase):
    def test_a_chats_projects_are_found_in_either_mode(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                projects.create(state, projects.new_record(chat_id="oc_p", name="专项", project_id="a1b2c3d4"))
                self.assertEqual([record["id"] for record in projects.records(state, chat_id="oc_p")], ["a1b2c3d4"])
                self.assertEqual(projects.records(state, chat_id="oc_other"), [])
                self.assertEqual(len(projects.containers(state, chat_id="oc_p")), 1)


class NativeSessionGuardTest(unittest.TestCase):
    def test_a_refused_session_stays_protected_in_either_mode(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                ctx = SimpleNamespace(state_dir=state, workdir=Path(state.parent), topic_id="t_sg")
                session_guard.block_policy_session(ctx, "claude", "sess-1", "policy-stop")
                self.assertTrue(session_guard.session_is_blocked(ctx, "claude", "sess-1"))
                with self.assertRaisesRegex(ValueError, "已被保护"):
                    session_guard.claim_native_session(ctx, "claude", "sess-1", "run-2")
                self.assertFalse(session_guard.finish_native_session(ctx, "claude", "sess-1", "run-2", True))
                self.assertTrue(session_guard.session_is_blocked(ctx, "claude", "sess-1"))

    def test_a_finished_session_is_released_in_either_mode(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                ctx = SimpleNamespace(state_dir=state, workdir=Path(state.parent), topic_id="t_sg")
                session_guard.claim_native_session(ctx, "codex", "sess-2", "run-1")
                self.assertTrue(session_guard.session_is_blocked(ctx, "codex", "sess-2"))
                self.assertTrue(session_guard.finish_native_session(ctx, "codex", "sess-2", "run-1", True))
                self.assertFalse(session_guard.session_is_blocked(ctx, "codex", "sess-2"))
                self.assertFalse(state_router.exists(session_guard._path(ctx, "codex", "sess-2")))


class ArchivedTurnsTest(unittest.TestCase):
    def test_a_topics_archived_turns_are_its_turns_in_either_mode(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                for number in (1, 2):
                    write_job(state, f"om_a{number}", job_id=number, topic_id="t_arch", chat_id="oc_1", status="done",
                              final_text=f"历史{number}")
                maintain(state, apply=True, idle=lambda: True, backup=False, now=time.time() + 40 * DAY)
                self.assertEqual(job_archive.archived_count(state), 2)
                write_job(state, "om_a3", job_id=3, topic_id="t_arch", chat_id="oc_1", status="done", final_text="新的")
                self.assertEqual([record["job_id"] for record in jobs.topic_turns(state, "t_arch")], [3, 2, 1])
                self.assertEqual([record["job_id"] for record in jobs.topic_turns(state, "t_arch", oldest_first=True,
                                                                                    status="done")], [1, 2, 3])
                self.assertEqual([record["job_id"] for record in jobs.topic_window(state, "t_arch")], [1, 2, 3])

    def test_the_window_keeps_its_cap_on_archived_turns(self):
        state = db_home(self).state
        for number in (1, 2, 3):
            write_job(state, f"om_c{number}", job_id=number, topic_id="t_cap", chat_id="oc_1", status="done")
        maintain(state, apply=True, idle=lambda: True, backup=False, now=time.time() + 40 * DAY)
        write_job(state, "om_c4", job_id=4, topic_id="t_cap", chat_id="oc_1", status="done")
        with mock.patch.object(job_archive, "TURNS_KEPT", 2):
            self.assertEqual([record["job_id"] for record in jobs.topic_window(state, "t_cap")], [3, 4])


class IdentityMirrorTest(unittest.TestCase):
    """The disk copies of the identity files a DB-mode state directory keeps for a reader while the service is away."""

    def test_the_owner_of_a_down_service_is_read_from_the_mirror_while_the_state_service_is_away(self):
        home = db_home(self)
        write_json(home.state / "bot-identity.json", {"app_id": "cli_x", "owner": "ou_owner1"})
        notice = DownNotice(home.root / "svc", lambda line: None, lambda manifest: {})
        away = mock.Mock(**{"call.side_effect": client.Unreachable("down")})
        with mock.patch.object(state_adapter, "client_for", return_value=away):
            self.assertEqual(notice.owner({"state_dir": str(home.state)}), "ou_owner1")

    def test_a_damaged_bot_identity_copy_leaves_the_owner_identity_to_name_the_owner(self):
        home = db_home(self)
        write_json(home.state / "owner-identity.json", {"channel_actors": {"feishu": ["ou_owner2"]}})
        (home.state / "bot-identity.json").write_text('{"owner": "ou_', encoding="utf-8")  # Written half.
        notice = DownNotice(home.root / "svc", lambda line: None, lambda manifest: {})
        away = mock.Mock(**{"call.side_effect": client.Unreachable("down")})
        with mock.patch.object(state_adapter, "client_for", return_value=away), \
                self.assertLogs("covey.service.down_notice", "WARNING"):
            self.assertEqual(notice.owner({"state_dir": str(home.state)}), "ou_owner2")

    def test_deleting_an_identity_takes_its_mirror_too(self):
        home = db_home(self)
        write_json(home.state / "bot-identity.json", {"app_id": "cli_x", "owner": "ou_owner1"})
        self.assertTrue((home.state / "bot-identity.json").exists())  # The mirror.
        state_router.unlink(home.state / "bot-identity.json")
        self.assertFalse((home.state / "bot-identity.json").exists())

    def test_a_missing_mirror_is_made_again_from_the_database(self):
        home = db_home(self)
        write_json(home.state / "bot-identity.json", {"app_id": "cli_x", "owner": "ou_owner1"})
        (home.state / "bot-identity.json").unlink()  # As a restored or imported database starts.
        state_adapter.refresh_identity_mirrors(home.state)
        self.assertEqual(state_adapter.identity_mirror(home.state, "bot-identity.json")["owner"], "ou_owner1")


class ModeAndStatusTest(unittest.TestCase):
    """A damaged state/mode.json stops writes rather than sending them to files, and the Manager's status says a restart
    is not known to be safe while the 状态服务 does not answer."""

    def damage_mode(self, home):
        mode_file = place.folder(home.state) / place.MODE
        self.addCleanup(state_adapter.reset_mode_cache)
        self.addCleanup(mode_file.write_text, json.dumps({"mode": "db"}), encoding="utf-8")
        mode_file.write_text('{"mode": "db"', encoding="utf-8")  # Written half.

    def test_a_damaged_mode_file_stops_writes_instead_of_falling_back_to_files(self):
        home = db_home(self)
        self.damage_mode(home)
        state_adapter.reset_mode_cache()
        with self.assertRaises(OSError):
            write_json(home.state / "jobs" / "split.json", {"job_id": 1})
        self.assertFalse((home.state / "jobs" / "split.json").exists())

    def test_a_damaged_file_is_not_read_as_the_mode_read_before(self):
        # A mode switch half seen: one process kept on the mode it read before would write where the others do not read.
        home = db_home(self)
        self.assertTrue(state_adapter.is_db_mode(home.state))
        self.damage_mode(home)
        with self.assertRaises(client.Unreachable):
            state_adapter.is_db_mode(home.state)

    def test_a_mode_read_before_is_kept_while_the_disk_does_not_answer(self):
        home = db_home(self)
        self.assertTrue(state_adapter.is_db_mode(home.state))
        stale = OSError(errno.ESTALE, "Stale file handle")
        with mock.patch.object(state_adapter.os, "lstat", side_effect=stale), \
                mock.patch.object(state_adapter.os, "stat", side_effect=stale):
            self.assertTrue(state_adapter.is_db_mode(home.state))

    def test_a_mode_file_linking_to_nothing_is_not_read_as_no_mode_file(self):
        home = file_home(self)
        mode_file = place.folder(home.state) / place.MODE
        mode_file.parent.mkdir(mode=0o700, exist_ok=True)
        mode_file.symlink_to(home.state / "gone.json")
        self.addCleanup(state_adapter.reset_mode_cache)
        state_adapter.reset_mode_cache()
        with self.assertRaises(client.Unreachable):
            state_adapter.mode_of(home.state)

    def status(self, home, root) -> dict:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            manager.main(["--root", str(root), "status", "--state-dir", str(home.state)])
        return json.loads(out.getvalue())

    def test_status_while_the_state_service_is_away_blocks_a_restart(self):
        home = db_home(self)
        away = mock.Mock(**{"call.side_effect": client.Unreachable("down")})
        with mock.patch.object(state_adapter, "client_for", return_value=away):
            said = self.status(home, home.root / "svc")
        self.assertTrue(said["restart_blockers"])
        self.assertIn("did not answer", said["records_unread"])

    def test_status_takes_the_lock_directory_of_the_manifests(self):
        home = db_home(self)
        services = home.root / "svc" / "services"
        services.mkdir(parents=True)
        (services / "x.json").write_text(json.dumps({"id": "x", "state_dir": str(home.state),
                                                     "environment": {"COVEY_LOCK_ROOT": str(home.locks)}}))
        shell = {key: value for key, value in os.environ.items() if key not in ("COVEY_LOCK_ROOT", "LARK_BRIDGE_LOCK_ROOT")}
        with mock.patch.dict(os.environ, shell, clear=True):
            state_adapter.close_clients()
            said = self.status(home, services.parent)
        self.assertEqual((said["restart_blockers"], said.get("records_unread")), ([], None))


class _Past(Exception):
    """Raised by a stand-in reached only after the step a test looks at."""


class CheckpointReadersTest(unittest.TestCase):
    """What reads a turn's checkpoint reads the row the database keeps, with the size limit a file has."""

    def test_the_second_run_reads_the_checkpoint_the_database_keeps(self):
        state = db_home(self).state
        path = state / "checkpoints" / "om_b1.json"
        write_json(path, {"requires_user": True, "questions": []})
        runs = SimpleNamespace(runtime=SimpleNamespace(log=lambda line: None),
                               harness=SimpleNamespace(spec=SimpleNamespace(name="claude")), _bridge_note=lambda *a: None)
        job = SimpleNamespace(job_id=3, message_id="om_b1", checkpoint_path=str(path), result_backend="claude",
                              question_bounce={}, native_session_claims=set())
        bounce = SimpleNamespace(reasons=("cost",), note="补代价", prompt=lambda *a: "补")
        with mock.patch.object(question_bounce, "_role_and_target", return_value=("", None)), \
                mock.patch.object(question_bounce, "current_generation", return_value=1), \
                mock.patch.object(question_bounce, "HeldReplies", side_effect=_Past):  # Reached once the checkpoint was read.
            with self.assertRaises(_Past):
                question_bounce.rerun(runs, SimpleNamespace(state_dir=state, options={}), job,
                                      SimpleNamespace(session_id="sid-1"), bounce, None,
                                      SimpleNamespace(verified_reply=None), "规则")

    def test_a_device_turn_is_seeded_with_the_checkpoint_the_database_keeps(self):
        state = db_home(self).state
        path = state / "checkpoints" / "job_dev1.json"
        write_json(path, {"phase": "测试阶段"})
        ctx = SimpleNamespace(state_dir=state, device="mac1", options={})
        with mock.patch.object(devices, "checkpoint_mirror", return_value={"path": "/remote/cp.json"}), \
                mock.patch.object(devices.dataclasses, "replace", side_effect=lambda ctx, **kw: SimpleNamespace(**kw)):
            out = devices.spawn_extras(ctx, str(path))
        [seed] = out.options["device_spawn"]["files"]
        self.assertEqual((seed["path"], json.loads(seed["text"])), ("/remote/cp.json", {"phase": "测试阶段"}))

    def test_a_checkpoint_over_the_limit_is_refused_in_db_mode_too(self):
        state = db_home(self).state
        path = state / "checkpoints" / "big.json"
        write_json(path, {"phase": "大", "notes": "字" * (checkpoint.MAX_CHECKPOINT_BYTES // 3 + 10)})
        with self.assertLogs(checkpoint.LOG, "WARNING"):
            self.assertEqual(checkpoint.load_checkpoint(path), {})


class DatabaseFoldersTest(unittest.TestCase):
    """A folder a DB-mode state directory keeps as rows is looked at through them."""

    def test_an_import_in_db_mode_starts_the_first_import_thread(self):
        state = db_home(self).state
        panel = FirstImport(SimpleNamespace(state_dir=state), None, None, None, None)
        with mock.patch("covey.core.welcome.read", return_value={"state": "sent"}):
            self.assertEqual(panel.threads(), ())
            write_json(state / "import" / "imp-20261222-000000.json", {"id": "imp-20261222-000000", "state": "running"})
            self.assertEqual([name for name, _run in panel.threads()], ["first_import"])

    def test_a_session_marked_once_is_not_written_again(self):
        state = db_home(self).state
        ctx = SimpleNamespace(state_dir=state, topic_id="t1")
        app_sessions.mark_system_rules(ctx, "claude", "sid_1")
        with mock.patch.object(app_sessions, "write_json") as write:
            app_sessions.mark_system_rules(ctx, "claude", "sid_1")
        write.assert_not_called()
        self.assertTrue(app_sessions.started_with_system_rules(ctx, "claude", "sid_1"))

    def test_jobs_are_counted_not_listed(self):
        state = db_home(self).state
        self.assertFalse(state_router.has_json(state / "jobs"))
        write_job(state, "k1", job_id=1, topic_id="t1", chat_id="oc", status="done")
        seen, real = [], state_adapter.call

        def spy(state_dir, op, args=None, *rest, **kwargs):
            seen.append((op, (args or {}).get("columns")))
            return real(state_dir, op, args, *rest, **kwargs)

        with mock.patch.object(state_adapter, "call", side_effect=spy):
            self.assertTrue(state_router.has_json(state / "jobs"))
        self.assertEqual(seen, [("table.count", None)])

    def test_a_turn_deleted_while_the_turns_are_listed_takes_no_other_with_it(self):
        state = db_home(self).state
        rows = [{"op": "upsert", "args": {"table": "turns", "row": state_codecs.encode_turn_row(
            state, f"k{n:04d}", {"job_id": n, "topic_id": "t", "status": "done"})}} for n in range(1, 602)]
        for start in range(0, len(rows), 200):
            state_adapter.tx_batch(state, rows[start:start + 200])
        real, done = state_adapter.call, []

        def call(state_dir, op, args=None, *rest, **kwargs):
            out = real(state_dir, op, args, *rest, **kwargs)
            if op == "table.list" and (args or {}).get("table") == "turns" and not done:
                done.append(True)
                state_adapter.delete_turn(state_dir, "k0001")  # A turn dropped between two pages.
            return out

        with mock.patch.object(state_adapter, "call", side_effect=call):
            found = turn_index._db_listed(state)
        self.assertEqual({f"k{n:04d}.json" for n in range(2, 602)} - set(found), set())  # Each turn still there.


class ServiceAwayTest(unittest.TestCase):
    """Readers that fail open while the 状态服务 does not answer, and keep what they hold."""

    def test_the_account_records_fail_open_and_keep_what_they_hold(self):
        state = db_home(self).state
        records = agy_accounts.Records(state)
        sid1, sid2 = "10000000-0000-4000-8000-000000000001", "10000000-0000-4000-8000-000000000002"
        records.bind(sid1, "主号")
        busy = client.Refused("busy", "the service is draining")
        with mock.patch.object(state_adapter, "read_runtime", side_effect=busy):
            self.assertEqual(records.read(), {})
            self.assertEqual(records.sessions(), {})
            records.bind(sid2, "副号")  # Logged, not raised, nothing written.
            agy_accounts.hold(state, "gemini-4-neon", time.time() + 60)  # Logged, not raised.
            agy_accounts.invalidate_topic_counts(state)
            self.assertEqual(agy_accounts.topic_counts(state), {})
        self.assertEqual(set(records.sessions()), {sid1})

    def test_settings_stamps_never_raise_and_follow_running_turns_in_db_mode(self):
        state = db_home(self).state
        write_json(state / "launch-defaults.json", {"model": "x"})
        refused = mock.Mock(**{"call.side_effect": client.Refused("busy", "the service is draining")})
        with mock.patch.object(state_adapter, "client_for", return_value=refused):
            self.assertEqual(WebSettings.stamp(state / "launch-defaults.json"), 0)
            self.assertEqual(WebSettings.stamp(state / "jobs"), 0)
        index = state / "jobs" / ".index"
        before = WebSettings.stamp(index)
        write_job(state, "k1", job_id=1, topic_id="t1", chat_id="oc", status="running", workdir="/repo")
        self.assertNotEqual(WebSettings.stamp(index), before)


class EndedTopicWorktreeTest(unittest.TestCase):
    def test_the_worktree_of_an_ended_topic_kept_only_in_the_database_is_cleaned(self):
        from covey.core import maintenance_rules, topics
        home = db_home(self)
        state, tid = home.state, "11111111aaaa"
        write_json(topics.topic_file(state, tid), {"topic_id": tid, "chat_id": "oc", "topic_number": 1})
        self.assertFalse((state / "topics").exists())  # The topic has no folder on disk.
        old = datetime.datetime.fromtimestamp(time.time() - 30 * DAY, datetime.timezone.utc).isoformat()
        write_job(state, f"job-{tid}", job_id=1, topic_id=tid, chat_id="oc", status="done", created_at=old)
        state_adapter.upsert_turn(state, f"job-{tid}", {**jobs.find_job_record(state, f"job-{tid}"), "updated_at": old})
        worktree = home.root / "worktrees" / f"T1-{tid[:8]}" / "repo"
        worktree.mkdir(parents=True)
        with mock.patch.object(maintenance_rules, "worktree_root_override", return_value=home.root / "worktrees"), \
                mock.patch.object(maintenance_rules, "_worktree_gitdir", side_effect=lambda path: path / ".git"
                                  if path == worktree else None), \
                mock.patch.object(maintenance_rules, "_worktree_clean_and_merged", return_value=True), \
                mock.patch.object(maintenance_rules, "paths_in_use", return_value=set()):
            plan = maintain(state, apply=False, idle=lambda: True, backup=False)
        self.assertEqual(plan["remove_worktrees"], [str(worktree.resolve())])


class AttentionScanTest(unittest.TestCase):
    def test_a_topic_last_seen_three_weeks_ago_is_no_new_topic_in_db_mode(self):
        from covey.core import attention_scan, scan_io
        state = db_home(self).state
        now = time.time()
        write_job(state, "om_old20d", job_id=1, topic_id="t_old20", chat_id="oc_1", status="done")
        state_adapter.upsert_turn(state, "om_old20d", {**jobs.find_job_record(state, "om_old20d"),
                                                       "created_at": now - 20 * DAY, "updated_at": now - 20 * DAY})
        write_job(state, "om_today", job_id=2, topic_id="t_old20", chat_id="oc_1", status="done")
        found, notes = attention_scan.read(state, now - 14 * DAY, scan_io.Reads(10.0), scan_io.jobs_index(state))
        self.assertEqual(found.found_by, "index")
        self.assertIn("t_old20", found.before)
        self.assertEqual([(topic, job) for topic, job, _ in found.earlier], [("t_old20", 1)])
        self.assertEqual([note for note in notes if "jobs/.index" in note], [])


class MemoryBackupTest(unittest.TestCase):
    def test_the_memory_backup_keeps_the_knowledge_rows(self):
        from covey.core import migrate
        state = db_home(self).state
        write_json(state / "knowledge" / "k1.json", {"text": "旧知识"})
        self.assertFalse((state / "knowledge").exists())  # A row of the database.
        target = migrate._memory_backup(state)
        self.assertEqual(json.loads((target / "knowledge" / "k1.json").read_text(encoding="utf-8")), {"text": "旧知识"})


if __name__ == "__main__":
    unittest.main()
