"""What keeps a DB-mode state directory over time works on its database, not on files that are not there: the append-only
logs (session index, Antigravity's turns, a node's alerts) add a row a line from any number of writers, a backup holds the
database as the service copied it and restores it into a new directory, and the daily cleanup, the old-turn index and the
monthly archive see the records the database keeps. Each case runs the production entry against a real 状态服务."""
from __future__ import annotations

import json
import os
import shutil
import tarfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from support.processes import leftover_check
from support.records import write_job
from support.state_db import db_home, disk_files, file_home
from support.state_service import local_home

from covey.app.turns.sessions import Sessions
from covey.backends.agy import accounts as agy_accounts
from covey.core import (agent_history, backup, checkpoint, inbound_ledger, job_archive, local_paths, nodes, projects,
                        state_adapter, state_codecs, state_router, store, topics, turn_index)
from covey.core.jobs import find_job_record
from covey.core.maintenance import maintain
from covey.core.state import DAY, read_json, write_json
from covey.state import client, place

setUpModule, tearDownModule = leftover_check(timeout=5)


def record_session(state: Path, backend: str, session_id: str, workdir: str = "/w") -> None:
    """``Sessions.append_session_index`` as a turn's settling calls it."""
    owner = SimpleNamespace(harness=SimpleNamespace(spec=SimpleNamespace(name=backend)))
    ctx = SimpleNamespace(workspace_name="ws", state_dir=state, topic_id="t1", reply_to_message_id="om_1",
                          workdir=Path(workdir))
    Sessions.append_session_index(owner, ctx, session_id)


class AppendedLinesTest(unittest.TestCase):
    """A DB-kept ``*.jsonl`` takes a row a line: no writer reads the file back to add to it."""

    def test_the_session_index_keeps_one_row_a_session_beside_the_imported_array(self):
        state = db_home(self).state
        # What the import stored: the whole file as one array.
        state_adapter.upsert_runtime(state, "session_index", "default", [{"session_id": "imported", "backend": "claude"}])
        record_session(state, "claude", "s1")
        record_session(state, "claude", "s1")  # A session recorded again replaces its line.
        record_session(state, "codex", "s2")
        rows = state_adapter.list_runtime(state, "session_index", prefix="default#")
        self.assertEqual(sorted(key for key, _value in rows), ["default#claude:s1", "default#codex:s2"])
        self.assertEqual(agent_history.covey_sessions(state), {"imported", "s1", "s2"})
        self.assertEqual(len(state_router.read_text(state / "session_index.jsonl").splitlines()), 3)
        self.assertGreater(state_router.mtime(state / "session_index.jsonl"), 0)
        self.assertEqual(disk_files(state), [])

    def test_a_whole_write_or_a_delete_takes_the_appended_rows_with_it(self):
        state = db_home(self).state
        path = state / "session_index.jsonl"
        record_session(state, "claude", "s1")
        state_router.write_routed_text(path, json.dumps({"session_id": "only"}) + "\n")
        self.assertEqual(agent_history.covey_sessions(state), {"only"})
        self.assertEqual(state_adapter.list_runtime(state, "session_index", prefix="default#"), [])
        record_session(state, "claude", "s2")
        state_router.unlink(path)
        self.assertFalse(state_router.exists(path))
        self.assertEqual(state_adapter.list_runtime(state, "session_index"), [])
        self.assertEqual(agent_history.covey_sessions(state), set())

    def test_a_service_that_does_not_answer_is_no_empty_index(self):
        state = db_home(self).state
        record_session(state, "claude", "s1")
        with mock.patch.object(state_adapter, "list_runtime", side_effect=client.Refused("busy", "busy")):
            with self.assertRaises(client.Refused):
                agent_history.covey_sessions(state)  # Empty would import Covey's own sessions as the owner's.

    def test_a_whole_write_between_a_reads_two_calls_is_read_again(self):
        state = db_home(self).state
        path = state / "session_index.jsonl"
        state_adapter.upsert_runtime(state, "session_index", "default", [{"session_id": "imported"}])
        record_session(state, "claude", "s1")
        listing, rewrites = state_adapter.list_runtime, []

        def rewrite():  # Another process's whole-file write (it takes the appended rows in) after this read took the array.
            rewrites.append(path)
            state_router.write_routed_text(path, "".join(json.dumps({"session_id": sid}) + "\n"
                                                         for sid in ("imported", "s1", f"s{len(rewrites) + 1}")))

        def once(*args, **kwargs):
            if not rewrites:
                rewrite()
            return listing(*args, **kwargs)

        def always(*args, **kwargs):
            rewrite()
            return listing(*args, **kwargs)

        with mock.patch.object(state_adapter, "list_runtime", once):
            lines = state_router.read_text(path).splitlines()
        self.assertEqual([json.loads(line)["session_id"] for line in lines], ["imported", "s1", "s2"])
        with mock.patch.object(state_adapter, "list_runtime", always):
            with self.assertRaises(BlockingIOError):  # Writes that keep coming: not read, rather than read torn.
                state_router.read_text(path)

    def test_a_file_mode_index_is_written_as_before(self):
        state = file_home(self).state
        record_session(state, "claude", "s1")
        line = (state / "session_index.jsonl").read_text(encoding="utf-8")
        self.assertEqual(json.loads(line)["session_id"], "s1")
        self.assertTrue(line.endswith("}\n"))
        self.assertEqual(agent_history.covey_sessions(state), {"s1"})

    def test_writers_on_several_threads_lose_no_alert(self):
        state = db_home(self).state
        path = nodes.node_dir(state, "n1") / "alerts.jsonl"

        def write(first):
            for number in range(first, first + 20):
                nodes.append_line(path, {"rule": "disk", "n": number})

        workers = [threading.Thread(target=write, args=(first,)) for first in (0, 100, 200)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        numbers = sorted(json.loads(line)["n"] for line in state_router.read_text(path).splitlines())
        self.assertEqual(numbers, [*range(20), *range(100, 120), *range(200, 220)])

    def test_only_a_line_kept_file_takes_lines(self):
        state = db_home(self).state
        with self.assertRaises(ValueError):
            state_router.append_routed_jsonl(state / "principles.json", {"x": 1})


def members(archive: Path) -> dict[str, bytes]:
    with tarfile.open(archive, "r:gz") as tar:
        return {member.name: tar.extractfile(member).read() for member in tar.getmembers()}


class BackupTest(unittest.TestCase):
    """A DB-mode backup holds the database as the service copied it; a restore brings it back in a new directory."""

    def setUp(self):
        self.home = db_home(self)
        self.state = self.home.state
        self.workdir = str(self.state / "topics" / "t1" / "work")
        write_json(topics.topic_file(self.state, "t1"), {"topic_id": "t1", "chat_id": "oc_1", "topic_number": 1,
                                                         "title": "备份里的话题", "workdir": self.workdir})
        write_json(self.state / "repos.json", {"repos": {"covey": {"path": "/r/covey"}}})

    def test_the_backup_holds_the_database_and_its_hash_is_the_services(self):
        archive = backup.create_backup(self.state)
        found = members(archive)
        self.assertIn(backup.STATE_DB_MEMBER, found)
        manifest = read_json(archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.json"))
        metadata = read_json(archive.with_name(archive.name.removesuffix(".tar.gz") + ".metadata.json"))
        self.assertEqual(manifest[backup.STATE_DB_MEMBER], metadata["state_db"]["sha256"])
        self.assertEqual(len(found[backup.STATE_DB_MEMBER]), metadata["state_db"]["bytes"])
        self.assertEqual([path.name for path in (self.state / "backups").iterdir() if path.suffix == ".sqlite"], [])
        # The service copied the database on this host's disk, and that copy is gone once it is in the archive.
        copies = local_paths.state_cache_dir(self.state, "state-backup")
        self.assertEqual(sorted(path.name for path in copies.iterdir()), [])
        backup.verify_backup(archive)

    def test_a_backup_whose_manifest_lost_the_database_does_not_verify(self):
        archive = backup.create_backup(self.state)
        manifest_path = archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.json")
        manifest = read_json(manifest_path)
        del manifest[backup.STATE_DB_MEMBER]
        write_json(manifest_path, manifest)
        with self.assertRaisesRegex(ValueError, "状态库快照"):
            backup.verify_backup(archive)

    def test_a_service_that_does_not_answer_fails_the_backup(self):
        with mock.patch.object(state_adapter, "backup_database", side_effect=client.Unreachable("gone")):
            with self.assertRaises(client.Unreachable):
                backup.create_backup(self.state)
        self.assertEqual([path.name for path in (self.state / "backups").iterdir() if path.name.endswith(".tar.gz")], [])

    def test_a_restore_brings_the_database_back_in_the_new_directory(self):
        other = self.restore(backup.create_backup(self.state))
        self.assertEqual(json.loads((other.state / "state" / "mode.json").read_text()), {"mode": "db"})
        # The service of the new directory took the restored database over and reads its records.
        topic = read_json(topics.topic_file(other.state, "t1"))
        self.assertEqual(topic["title"], "备份里的话题")
        self.assertEqual(topic["workdir"], str(other.state.resolve() / "topics" / "t1" / "work"))
        self.assertEqual(read_json(other.state / "repos.json"), {"repos": {"covey": {"path": "/r/covey"}}})

    def restore(self, archive, destination: Path | None = None):
        """``archive`` restored into a new directory whose service is running: its Home."""
        other = local_home(self)
        shutil.rmtree(other.state)
        if destination is not None:
            other.state, other.key, other.folder = destination, place.service_key(destination), place.folder(destination)
        other.locks, other.socket = self.home.locks, place.socket_path(str(self.home.locks), other.key)
        backup.restore_backup(archive, other.state)
        proc = other.serve()
        other.ping(pid=proc.pid)
        state_adapter.reset_mode_cache()
        return other

    def test_a_restore_moves_paths_and_leaves_words_and_signed_replies(self):
        from covey.core import result, saved_results
        from covey.core.jobs import upsert_job_record
        workdir = Path(local_home(self).root) / "w"
        ctx = SimpleNamespace(state_dir=self.state, workdir=workdir, topic_id="t1")
        run_id = str(uuid.uuid4())  # A run's identity is a UUID (result.VerifiedRootReply checks it).
        job = SimpleNamespace(job_id=7, message_id="om_vr7", chat_id="oc_1", topic_id="t1", bridge_run_id=run_id,
                              verified_reply=None, verified_result_key=None)
        upsert_job_record(self.state, "om_vr7", job_id=7, chat_id="oc_1", topic_id="t1", status="running")
        # The reply mentions the old directory in its words: those are the words the reply was signed with.
        reply = result.VerifiedRootReply(backend="claude", run_id=run_id, session_id="s7", boundary=("b1",),
                                         message_ids=("m1",), generation=1,
                                         text=f"巡检完成，检查点在 {self.state.resolve()}/checkpoints/om_vr7.json。")
        outcome = result.ExecutionOutcome(status="completed", identity_confirmed=True, cleanup_confirmed=True,
                                          protection_confirmed=True, resume_allowed=True,
                                          reply_fingerprint=reply.fingerprint)
        saved_results.observe_verified_reply(ctx, job, "claude", reply)
        self.assertTrue(saved_results.authorize_verified_reply(ctx, job, "claude", reply, outcome))
        write_json(self.state / "repos.json", {"repos": {"demo": {"path": f"{self.state.resolve()}/work/demo"}}})
        destination = Path(local_home(self).root) / 'restored "quoted" \\ dir'
        other = self.restore(backup.create_backup(self.state), destination)
        record = find_job_record(other.state, "om_vr7")
        loaded = saved_results.load_authorized_reply(SimpleNamespace(state_dir=other.state, workdir=workdir,
                                                                     topic_id="t1"), record, "claude", "oc_1")[0]
        self.assertEqual(loaded.text, reply.text)
        # A path moves even into a directory whose name a JSON string has to escape.
        self.assertEqual(read_json(topics.topic_file(other.state, "t1"))["workdir"],
                         str(other.state.resolve() / "topics" / "t1" / "work"))
        self.assertEqual(read_json(other.state / "repos.json"),
                         {"repos": {"demo": {"path": f"{other.state.resolve()}/work/demo"}}})

    def test_the_owner_chat_of_a_restored_directory_is_read_from_its_database(self):
        from covey.core import memory_words
        write_json(self.state / "owner-chat.json", {"chat_id": "oc_owner_dm"})
        self.assertEqual(memory_words.owner_chat(self.state), "oc_owner_dm")
        other = self.restore(backup.create_backup(self.state))
        self.assertFalse((other.state / "owner-chat.json").exists())  # No mirror on disk: only the database has it.
        self.assertEqual(memory_words.owner_chat(other.state), "oc_owner_dm")

    def test_a_db_backup_without_its_metadata_is_refused(self):
        archive = backup.create_backup(self.state)
        archive.with_name(archive.name.removesuffix(".tar.gz") + ".metadata.json").unlink()
        with self.assertRaisesRegex(ValueError, "元数据"):
            backup.verify_backup(archive)
        destination = Path(local_home(self).root) / "restored"
        with self.assertRaisesRegex(ValueError, "元数据"):
            backup.restore_backup(archive, destination)
        self.assertFalse(destination.exists())

    def test_a_newer_database_is_not_restored(self):
        archive = backup.create_backup(self.state)
        destination = Path(local_home(self).root) / "restored"
        with mock.patch.object(backup.version, "SCHEMA_VERSION", 1):
            with self.assertRaisesRegex(ValueError, "表版本"):
                backup.restore_backup(archive, destination)
        self.assertFalse((destination / "state" / "mode.json").exists())


class FileModeBackupTest(unittest.TestCase):
    def test_a_file_mode_backup_holds_no_database(self):
        state = file_home(self).state
        write_json(state / "repos.json", {"repos": {}})
        # Nor a folder on this host's cache for a database copy it does not make.
        with mock.patch.object(local_paths, "state_cache_dir", side_effect=AssertionError("a database copy's folder")):
            archive = backup.create_backup(state)
        self.assertEqual(sorted(members(archive)), ["repos.json"])
        metadata = read_json(archive.with_name(archive.name.removesuffix(".tar.gz") + ".metadata.json"))
        self.assertNotIn("state_db", metadata)
        destination = state.parent / "restored"
        backup.restore_backup(archive, destination)
        self.assertFalse((destination / "state").exists())



class CleanupTest(unittest.TestCase):
    """The daily cleanup (core/maintenance.py) on records the database keeps."""

    def setUp(self):
        self.state = db_home(self).state

    def test_old_records_are_archived_by_month_and_all_brought_back(self):
        write_job(self.state, "old", job_id=1, topic_id="t-old", chat_id="chat", status="done", final_text="归档前")
        later = time.time() + 40 * DAY
        plan = maintain(self.state, apply=True, idle=lambda: True, backup=False, now=later)
        self.assertEqual([key for key, _month in plan["archive_jobs"]], ["old"])
        self.assertEqual((plan["archived"], job_archive.archived_count(self.state)), (1, 1))
        self.assertEqual(find_job_record(self.state, "old")["final_text"], "归档前")
        self.assertIsNotNone(job_archive.locate(self.state, "old.json"))
        self.assertEqual(job_archive.unarchive_all(self.state), 1)
        self.assertEqual(job_archive.archived_count(self.state), 0)
        self.assertIsNone(job_archive.locate(self.state, "old.json"))
        self.assertEqual(find_job_record(self.state, "old")["final_text"], "归档前")

    def test_scratch_rows_go_by_their_last_write_or_their_lifetime(self):
        write_json(self.state / "turn-ends" / "old.json", {"job": "k1"})
        # A time in its fields does not keep it: as a file's mtime, its last write does.
        write_json(self.state / "turn-ends" / "fresh.json", {"job": "k2", "at": time.time() + 30 * DAY})
        inbound_ledger.note(self.state, "om_old", "replied")
        maintain(self.state, apply=True, idle=lambda: True, backup=False, now=time.time() + DAY)
        self.assertTrue(state_router.exists(self.state / "turn-ends" / "old.json"))
        plan = maintain(self.state, apply=True, idle=lambda: True, backup=False, now=time.time() + 8 * DAY)
        self.assertEqual(sorted(Path(path).name.removesuffix(".json") for path in plan["remove_temporary"]),
                         sorted(["fresh", "old", inbound_ledger.marker(self.state, "om_old").name]))
        self.assertFalse(state_router.exists(self.state / "turn-ends" / "fresh.json"))
        self.assertEqual(inbound_ledger.entry(self.state, "om_old"), {})

    def test_a_rows_time_is_its_last_write_whatever_its_fields_say(self):
        start = time.time()
        bare = self.state / "checkpoints" / "k1.json"
        write_json(bare, {"phase": "一"})  # No time field at all.
        self.assertGreaterEqual(state_router.mtime(bare), start)
        made = self.state / "interaction-deliveries" / "tok1.json"
        write_json(made, {"created_at": 1700000000.0, "status": "pending", "topic_id": "t1"})
        write_json(made, {"created_at": 1700000000.0, "status": "delivered", "topic_id": "t1"})
        self.assertGreaterEqual(state_router.mtime(made), start)
        state_router.unlink(bare)
        self.assertEqual(state_router.mtime(bare), 0.0)

    def test_an_ended_project_goes_with_its_items(self):
        record = projects.new_record(chat_id="oc_1", name="旧专项", project_id="abcdef")
        projects.transition(record, projects.DONE)
        projects.create(self.state, record)
        write_json(self.state / "projects" / "abcdef" / "inbox" / "note.json", {"text": "收件"})
        plan = maintain(self.state, apply=True, idle=lambda: True, backup=False, now=time.time() + 181 * DAY)
        self.assertEqual([Path(path).name for path in plan["remove_projects"]], ["abcdef.json"])
        self.assertIsNone(state_adapter.read_project(self.state, "abcdef"))
        self.assertEqual(state_adapter.list_all(self.state, "project_items", where={"project_id": "abcdef"}), [])

    def test_a_cleanup_with_its_backup_backs_the_database_up(self):
        write_job(self.state, "k1", job_id=1, topic_id="t1", chat_id="chat", status="done")
        maintain(self.state, apply=True, idle=lambda: True)
        archives = sorted((self.state / "backups").glob("*.tar.gz"))
        self.assertEqual(len(archives), 1)
        self.assertIn(backup.STATE_DB_MEMBER, members(archives[0]))

    def test_no_backup_no_cleanup(self):
        with mock.patch.object(state_adapter, "backup_database", side_effect=client.Refused("busy", "busy")):
            with self.assertRaises(client.Refused):
                maintain(self.state, apply=True, idle=lambda: True)


class OldTurnIndexTest(unittest.TestCase):
    """The old-turn index (core/turn_index.py) built from, followed along and reconciled with the database's records."""

    def setUp(self):
        self.state = db_home(self).state
        self.folder = turn_index.place(self.state)[0]
        self.folder.mkdir(parents=True, exist_ok=True)

    def turn(self, number, words, **checkpoint):
        fields = {"chat_id": "oc_dm", "topic_id": "a1" * 16, "job_id": number, "status": "done",
                  "user_text": f"第 {number} 轮", "final_text": words, "sender_id": "ou_owner"}
        if checkpoint:
            path = self.state / "checkpoints" / f"k{number}.json"
            write_json(path, checkpoint)
            fields["checkpoint_path"] = str(path)
        write_job(self.state, f"k{number}", **fields)
        store.flush_notes()

    def found(self, *needles):
        result = turn_index.older(self.state, needles, ("oc_dm",))
        self.assertEqual(result.missing, "")
        return sorted(record["job_id"] for record, _ in result.turns)

    def test_a_reconcile_keeps_the_rows_of_records_only_the_database_has(self):
        self.turn(1, "库里才有的第一轮")
        self.turn(2, "第二轮", phase="检查点里的独有词")
        target = turn_index.next_generation(self.folder)
        turn_index._point(self.folder, target, turn_index.build(self.state, target))
        self.assertEqual((self.found("库里才有的"), self.found("检查点里的独有词")), ([1], [2]))
        index, why = turn_index._open(turn_index.current(self.folder))
        self.assertEqual(why, "")
        self.addCleanup(index.close)
        self.assertEqual(index.reconcile(self.state), 0)  # On disk there is no jobs/: nothing is gone.
        self.turn(3, "后来的第三轮")
        self.assertIsNotNone(index.follow(self.state))
        self.assertEqual((self.found("库里才有的"), self.found("后来的第三轮")), ([1], [3]))
        self.assertEqual(disk_files(self.state), [])


class AntigravityTest(unittest.TestCase):
    """Antigravity's turns and topic counts in DB mode."""

    def test_turns_of_several_threads_all_count_and_old_rows_go(self):
        state = db_home(self).state
        now = time.time()
        old = state_codecs.encode_runtime_row("account_turns", "turns.jsonl#old", {"at": now, "group": "3p", "account": "旧"},
                                              now=now - agy_accounts.TURNS_KEEP_SECONDS - 60)
        state_adapter.call(state, "table.upsert", {"table": "accounts_runtime", "row": old})
        records = agy_accounts.Records(state)

        def run(account):
            for _ in range(25):
                records.turn({"account": account, "group": "gemini", "topic_id": "t", "at": now})

        workers = [threading.Thread(target=run, args=(name,)) for name in ("甲", "乙", "丙", "丁")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(agy_accounts.recent_use(state, now), {"gemini": {"甲", "乙", "丙", "丁"}})
        self.assertEqual(len(state_adapter.list_runtime(state, "account_turns", prefix="turns.jsonl#")), 100)

    def test_a_turn_the_service_does_not_take_is_only_logged(self):
        state = db_home(self).state
        records = agy_accounts.Records(state)
        with mock.patch.object(state_adapter, "upsert_runtime", side_effect=client.Refused("busy", "busy")):
            records.turn({"account": "甲", "group": "gemini", "topic_id": "t", "at": time.time()})

    def test_topic_counts_are_cached_in_db_mode_too(self):
        state = db_home(self).state
        records = agy_accounts.Records(state)
        records.bind("10000000-0000-4000-8000-000000000001", "主号")
        folder = state / "topics" / "t1"
        folder.mkdir(parents=True)
        (folder / agy_accounts.SESSION_FILE).write_text("10000000-0000-4000-8000-000000000001", encoding="utf-8")
        (folder / agy_accounts.HISTORY_FILE).write_text("{}\n", encoding="utf-8")
        write_json(topics.topic_file(state, "t1"), {"topic_id": "t1", "chat_id": "oc", "topic_number": 1,
                                                    "harness_id": "agy", "model": "gemini-4-neon"})
        agy_accounts.invalidate_topic_counts(state)
        self.assertEqual(agy_accounts.topic_counts(state), {"gemini": {"主号": 1}})
        topics_root, real_scandir = os.path.realpath(state / "topics"), os.scandir

        def scandir(path="."):
            # topics/ and what is under it only: on the way the accounts' log folder and a sandbox HOME's look-up
            # (core/private_home.py) list folders of their own.
            real = os.path.realpath(path)
            if real == topics_root or real.startswith(topics_root + os.sep):
                raise AssertionError(f"topics/ scanned again: {path}")
            return real_scandir(path)

        with mock.patch("os.scandir", side_effect=scandir):
            self.assertEqual(agy_accounts.topic_counts(state), {"gemini": {"主号": 1}})
        records.bind("10000000-0000-4000-8000-000000000002", "副号")  # A new binding is seen at once.
        (folder / agy_accounts.SESSION_FILE).write_text("10000000-0000-4000-8000-000000000002", encoding="utf-8")
        self.assertEqual(agy_accounts.topic_counts(state), {"gemini": {"副号": 1}})


class CheckpointReadTest(unittest.TestCase):
    def test_a_checkpoint_the_service_does_not_give_is_unread_not_empty(self):
        state = db_home(self).state
        path = state / "checkpoints" / "k1.json"
        write_json(path, {"phase": "改代码"})
        self.assertEqual(checkpoint.load_checkpoint(path), {"phase": "改代码"})
        gone = mock.Mock(**{"call.side_effect": client.Unreachable("gone")})
        with mock.patch.object(state_adapter, "client_for", return_value=gone), self.assertLogs(checkpoint.LOG, "WARNING"):
            with self.assertRaises(checkpoint.Unreadable):
                checkpoint.load_checkpoint(path)
            self.assertIsNone(checkpoint.read_checkpoint_bytes(path))


if __name__ == "__main__":
    unittest.main()
