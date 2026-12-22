"""A DB-mode state directory keeps what a file-mode one keeps: writes of two processes to one record both land, a waiting
job and a one-time marker live and die in the database, a pairing token is taken once, and the service's generic writes
cannot empty a table, reset a counter or overwrite a claim. Each case runs the production entry against a real 状态服务;
the cross-process ones run their writers in processes of their own."""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from support.processes import leftover_check
from support import REPO
from support.state_db import DiskGuard, db_home, disk_files, file_home, finish_worker, start_worker
from support.state_service import local_temp_root

from covey.app.launch import rewind
from covey.app.runtime import Runtime
from covey.app.binding import marker_path, read_marker
from covey.app.turns import detached
from covey.core import inbound_ledger, memstore, projects, state_adapter, state_codecs, state_router, topics
from covey.core.jobs import BridgeReplyJob, find_job_record, upsert_job_record
from covey.core.state import claim_once, read_json, write_json
from covey.core.store import directory_store
from covey.service import pairing, state_import
from covey.state import client, db, ops, schema, wire

setUpModule, tearDownModule = leftover_check(timeout=5)

# Two writers of one record, each in a process of its own. Inside its read-change-write a writer says so and waits up to
# MEET seconds for the other to say so too, then takes its word back: the other gets that far meanwhile only when nothing
# excludes it, and then both change what each read before the other wrote ("overlap").
MEET = 1.5
RACE_WORKER = r"""
import sys, time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from covey.core import jobs, projects, saved_results, state_adapter

kind, state, signals, me, other, meet = sys.argv[1:7]
state, signals, meet = Path(state), Path(signals), float(meet)

def inside():
    (signals / me).write_text("in")
    deadline = time.monotonic() + meet
    while time.monotonic() < deadline:
        if (signals / other).exists():
            (signals / "overlap").write_text(me)
            break
        time.sleep(0.01)
    (signals / me).unlink()  # Leaving: what follows here is still under the lock, if one is held.

(signals / (me + ".ready")).write_text("")
deadline = time.monotonic() + 120  # Under a loaded test run a Python can take long to start (WORKER_SECONDS).
while not (signals / (other + ".ready")).exists():
    if time.monotonic() > deadline:
        raise SystemExit("the other writer never started")
    time.sleep(0.01)
if kind == "project":
    def change(record):
        inside()
        record[me] = "by-" + me
    projects.update(state, "abcdef", change)
elif kind == "job":
    write = state_adapter.upsert_turn
    def gated(*args, **kwargs):
        inside()
        return write(*args, **kwargs)
    with mock.patch.object(state_adapter, "upsert_turn", side_effect=gated):
        jobs.upsert_job_record(state, "job-race", job_id=1, status="queued", **{me: "by-" + me})
elif kind == "redelivery":
    with saved_results._redelivery_lock(SimpleNamespace(state_dir=state), {"key": "same"}):
        inside()
elif kind == "checkpoint":
    from covey.core.locks import resource_lock
    with resource_lock("checkpoint", state / "checkpoints" / "job-race.json"):
        inside()
print("done", flush=True)
"""


def race(test, home, kind, first, second) -> bool:
    """Run two writers of ``kind`` at once; whether they were inside together."""
    signals = Path(tempfile.mkdtemp(dir=home.root))
    children = [start_worker(home, RACE_WORKER, kind, str(home.state), str(signals), me, other, str(MEET))
                for me, other in ((first, second), (second, first))]
    for child in children:
        finish_worker(child)
    return (signals / "overlap").exists()


class CrossProcessLocksTest(unittest.TestCase):
    """Defect 1: in DB mode the record, question and card locks were a lock of the process only."""

    def test_two_processes_changing_one_project_keep_both_changes(self):
        home = db_home(self)
        projects.create(home.state, projects.new_record(chat_id="oc_race", name="initial", project_id="abcdef"))
        self.assertFalse(race(self, home, "project", "name", "goal"))
        record = state_adapter.read_project(home.state, "abcdef")
        self.assertEqual((record["name"], record["goal"]), ("by-name", "by-goal"))

    def test_two_processes_changing_one_job_record_keep_both_fields(self):
        home = db_home(self)
        upsert_job_record(home.state, "job-race", job_id=1, status="queued", first_field="initial",
                          second_field="initial")
        self.assertFalse(race(self, home, "job", "first_field", "second_field"))
        record = find_job_record(home.state, "job-race")
        self.assertEqual((record["first_field"], record["second_field"]), ("by-first_field", "by-second_field"))

    def test_one_redelivery_of_a_job_at_a_time_across_processes(self):
        home = db_home(self)
        self.assertFalse(race(self, home, "redelivery", "left", "right"))

    def test_one_writer_of_a_turns_checkpoint_at_a_time_across_processes(self):
        home = db_home(self)
        self.assertFalse(race(self, home, "checkpoint", "runner", "bridge"))

    def test_the_locks_of_database_records_leave_nothing_in_the_state_directory(self):
        home = db_home(self)
        projects.create(home.state, projects.new_record(chat_id="oc_race", name="initial", project_id="abcdef"))
        projects.update(home.state, "abcdef", lambda record: record.update(goal="g"))
        upsert_job_record(home.state, "job-a", job_id=3, status="queued")
        self.assertEqual([name for name in disk_files(home.state) if ".locks" in name], [])


class WaitingJobsAndMarkersTest(unittest.TestCase):
    """Defects 2 and 3: a waiting job was not queued again after a restart; queued, turn-end and rewind entries were
    deleted from the disk only, so they stayed in the database."""

    def restart(self, home) -> list:
        """What a new Bridge process queues again at its start (``adopt_runners``), with no live task runner."""
        code = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "from unittest import mock\n"
            "from covey.app.turns import detached\n"
            "queued = []\n"
            "app = SimpleNamespace(runtime=SimpleNamespace(enqueue_reply_job=lambda job, name: queued.append(job.message_id)),\n"
            "                      harness=SimpleNamespace(name='claude'))\n"
            "gateway = SimpleNamespace(apps={'claude': app}, runtime=SimpleNamespace(log=lambda *a: None))\n"
            "with mock.patch.object(detached, 'live_dirs', return_value=[]):\n"
            "    detached.adopt_runners(gateway, SimpleNamespace(state_dir=Path(sys.argv[1])))\n"
            "print(json.dumps(queued))\n"
        )
        return json.loads(finish_worker(start_worker(home, code, str(home.state))).strip().splitlines()[-1])

    def test_a_waiting_job_is_queued_again_once_after_a_restart_and_then_forgotten(self):
        home = db_home(self)
        job = BridgeReplyJob(job_id=5, user_text="x", chat_id="oc_q", message_id="om_q5", timeout=0, prompt_text="x")
        upsert_job_record(home.state, "om_q5", job_id=5, status="queued", chat_id="oc_q")
        detached.remember_queued(home.state, "claude", job)
        self.assertFalse(detached.queued_path(home.state, "om_q5").exists())  # Kept in the database only.
        self.assertEqual(self.restart(home), ["om_q5"])
        detached.forget_queued(home.state, "om_q5")
        self.assertFalse(state_router.exists(detached.queued_path(home.state, "om_q5")))
        self.assertEqual(self.restart(home), [])
        self.assertEqual(find_job_record(home.state, "om_q5")["job_id"], 5)  # Forgetting the copy keeps the record.

    def test_forgetting_a_waiting_copy_keeps_its_runners_start(self):
        home = db_home(self)
        job = BridgeReplyJob(job_id=6, user_text="x", chat_id="oc_q", message_id="om_q6", timeout=0, prompt_text="x")
        upsert_job_record(home.state, "om_q6", job_id=6, status="queued", chat_id="oc_q")
        detached.remember_queued(home.state, "claude", job)
        read, started = state_adapter.read_turn_row, []

        def runner_starts_meanwhile(state_dir, key):
            found = read(state_dir, key)
            if not started:  # Between the forget's read and its write, the task runner says it runs.
                started.append(True)
                upsert_job_record(home.state, "om_q6", status="running", card_id="om_card")
            return found

        with mock.patch.object(state_adapter, "read_turn_row", side_effect=runner_starts_meanwhile):
            detached.forget_queued(home.state, "om_q6")
        record = find_job_record(home.state, "om_q6")
        self.assertEqual((record["status"], record.get("card_id")), ("running", "om_card"))
        self.assertFalse(state_router.exists(detached.queued_path(home.state, "om_q6")))

    def test_forgetting_the_waiting_copy_of_an_archived_turn_keeps_it_archived(self):
        home = db_home(self)
        row = state_codecs.encode_turn_row(home.state, "om_arch", {"job_id": 55, "topic_id": "t_q", "status": "done",
                                                                    "_queued_envelope": {"msg": "late"}},
                                           archived_month="2026-11")
        state_adapter.call(home.state, "table.upsert", {"table": "turns", "row": row})
        detached.forget_queued(home.state, "om_arch")
        kept = state_adapter.read_turn_row(home.state, "om_arch")
        self.assertEqual(kept["archived_month"], "2026-11")
        self.assertNotIn("_queued_envelope", json.loads(kept["payload_json"]))

    def test_a_waiting_copy_not_forgotten_leaves_the_job_ended_all_the_same(self):
        home = db_home(self)
        said, ended = [], []
        runtime = Runtime(script_path=home.root / "bridge.py", log_sink=said.append)
        runtime.state_dir = home.state
        runtime.job_ended.append(ended.append)
        job = BridgeReplyJob(job_id=7, user_text="x", chat_id="oc_q", message_id="om_q7", timeout=0, prompt_text="x")
        runtime.jobs.register(job)
        kept_changing = BlockingIOError("turn om_q7: its record kept changing while its queued copy was written")
        with mock.patch.object(detached, "forget_queued", side_effect=kept_changing):
            runtime.unregister_reply_job(job)
        self.assertEqual((ended, runtime.jobs.find(7, "om_q7")), ([job], None))
        self.assertIn("queued copy of job=#7 not removed", "\n".join(said))

    def test_a_turn_end_once_run_is_gone_from_the_database(self):
        home = db_home(self)
        job = SimpleNamespace(message_id="om_end", job_id=9)
        detached.end_due(home.state, job, self.fail)
        self.assertTrue(state_router.exists(detached.end_path(home.state, "om_end")))
        detached.end_done(home.state, "om_end")
        self.assertFalse(state_router.exists(detached.end_path(home.state, "om_end")))
        self.assertEqual(state_router.json_paths(home.state / detached.ENDS), [])

    def test_a_rewind_of_another_session_is_dropped_from_the_database(self):
        home = db_home(self)
        ctx = SimpleNamespace(topic_id="t_rewind", state_dir=home.state, options={},
                              history_path=home.state / "topics" / "t_rewind" / "history.jsonl")
        write_json(marker_path(ctx), {"token": "tk1", "session_id": "s_old", "keep": "u1", "job_id": 1})
        self.assertEqual(read_marker(ctx)["token"], "tk1")
        logs = []
        rewinds = rewind.Rewinds(SimpleNamespace(), runtime=SimpleNamespace(log=logs.append))
        with mock.patch.object(rewind.Rewinds, "supported", return_value=True):
            self.assertIs(rewinds.turn_context(ctx, SimpleNamespace(job_id=2), "s_new"), ctx)
        self.assertIsNone(read_marker(ctx))
        self.assertFalse(state_router.exists(marker_path(ctx)))


class TopicRowTest(unittest.TestCase):
    """A topic's doc, gist and group context are one topics row in DB mode: a write of one part names the revision it
    read, so another part written meanwhile is not put back as it was."""

    def test_a_title_set_while_a_gist_is_written_stays(self):
        home = db_home(self)
        write_json(topics.topic_file(home.state, "t_cas"), {"topic_id": "t_cas", "chat_id": "oc_1", "topic_number": 10,
                                                            "custom_title": "初始"})
        read, started = state_adapter._topic_raw_row, []

        def title_set_meanwhile(state_dir, topic_id):
            found = read(state_dir, topic_id)
            if not started:  # Between the gist write's read and its write, the title is set.
                started.append(True)
                topics.set_topic_title(home.state, "t_cas", "新标题")
            return found

        with mock.patch.object(state_adapter, "_topic_raw_row", side_effect=title_set_meanwhile):
            state_adapter.write_topic_gist(home.state, "t_cas", {"essence": "要点"})
        self.assertEqual(read_json(topics.topic_file(home.state, "t_cas"))["custom_title"], "新标题")
        self.assertEqual(state_adapter.read_topic_gist(home.state, "t_cas"), {"essence": "要点"})


class TopicNumberIndexTest(unittest.TestCase):
    def test_a_number_changed_without_moving_the_newest_time_is_seen(self):
        home = db_home(self)
        for topic_id, number in (("t_b", 2), ("t_a", 1)):  # t_a written last: the newest updated_at is its.
            write_json(topics.topic_file(home.state, topic_id), {"topic_id": topic_id, "chat_id": "oc_1",
                                                                 "topic_number": number})
        self.assertEqual(topics.topic_number_index(home.state).by_num[2][0], "t_b")
        row = state_adapter._topic_raw_row(home.state, "t_b")
        # As a write in the same second as the newest, or after the clock went back: the newest updated_at stays.
        state_adapter.call(home.state, "table.upsert", {"table": "topics", "row": {**row, "topic_number": 3},
                                                        "preserve_updated_at": True})
        index = topics.topic_number_index(home.state)
        self.assertEqual((index.by_num[3][0], 2 in index.by_num), ("t_b", False))


class MemoryMoveUndoTest(unittest.TestCase):
    """A memory moved and the move undone in DB mode: its short code names it again, and the copy the move made keeps
    none (one unique index over the rows' codes)."""

    def test_an_undone_move_gives_the_code_back(self):
        state = db_home(self).state
        projects.create(state, projects.new_record(chat_id="oc_m", name="专项", project_id="a1b2c3d4"))
        entry, _ = memstore.put(state, kind="rule", scope="global", owner_key="", text="规矩正文", title="规矩标题",
                                said="owner", by="owner")
        code = entry.code
        self.assertTrue(code)
        moved = memstore.move(state, entry.ref, scope="project", owner_key="a1b2c3d4", token="tok_mv")
        self.assertEqual(state_adapter.read_memory(state, moved.ref)["short_code"], code)
        # The global doc written again: the archived entry still names the code there.
        other, _ = memstore.put(state, kind="rule", scope="global", owner_key="", text="另一条全局规矩", said="owner",
                                by="owner")
        self.assertTrue(state_adapter.read_memory(state, other.ref)["short_code"])
        memstore.undo(state, "tok_mv")
        self.assertEqual(state_adapter.read_memory(state, entry.ref)["short_code"], code)
        left = state_adapter.read_memory(state, moved.ref)
        self.assertFalse(left and left.get("short_code"))
        self.assertEqual(memstore.codes(state)["codes"][code], entry.ref)
        self.assertEqual(memstore.codes(state)["refs"].get(moved.ref), None)

    def test_codes_not_written_to_the_rows_still_come_from_the_registry(self):
        state = db_home(self).state
        refused = client.Refused("conflict", "constraint failed", {})
        with mock.patch.object(state_adapter, "sync_memory_short_codes", side_effect=refused), \
                self.assertLogs("covey.core.memstore", "WARNING"):
            given = memstore.assign(state, [("project:a1b2c3d4:x1", "rule")])
        self.assertEqual(given, {"project:a1b2c3d4:x1": memstore.codes(state)["refs"]["project:a1b2c3d4:x1"]})


class ImportedDatabaseTest(unittest.TestCase):
    """A file-mode directory imported (service/state_import.py round 1), loaded as the database and switched to DB mode
    takes calls that name the newest version's columns: the import makes its tables as the service does."""

    def test_an_imported_directory_switched_to_db_mode_takes_a_claim(self):
        home = file_home(self)
        state = home.state
        self.addCleanup(state_adapter.close_clients)
        write_json(state / "repos.json", {"repos": {}})
        staging = home.root / "staging.sqlite"
        state_import.run_round1(state, staging)
        with contextlib.closing(sqlite3.connect(str(staging))) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode=DELETE")
            self.assertEqual(schema.missing_columns(conn), [])
        proc = home.serve()
        home.ping(pid=proc.pid)
        state_adapter.call(state, "mode.flip", {"to": "file", "flip_hold": True})
        sha = hashlib.sha256(staging.read_bytes()).hexdigest()
        state_adapter.call(state, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        state_adapter.call(state, "mode.flip", {"to": "db", "flip_hold": False})
        state_adapter.reset_mode_cache()
        self.assertEqual(state_adapter.mode_of(state), "db")
        self.assertTrue(claim_once(state / "inbound-messages", "om_after_import"))
        self.assertFalse(claim_once(state / "inbound-messages", "om_after_import"))


class WebPairingTest(unittest.TestCase):
    """Defect 4: issuing chmod-ed a file DB mode never writes, and verifying looked for that file."""

    def test_a_pairing_token_is_issued_and_taken_once_in_either_mode(self):
        for mode, make in (("file", file_home), ("db", db_home)):
            with self.subTest(mode=mode):
                home = make(self)
                url, code, path = pairing.issue_web_pair(home.state, "https://example.test/covey")
                self.assertTrue(url.endswith("/pair?token=" + code))
                self.assertFalse(pairing.verify_web_pair(home.state, code + "x"))
                self.assertTrue(pairing.verify_web_pair(home.state, code))
                self.assertFalse(pairing.verify_web_pair(home.state, code))
                self.assertIsNotNone(read_json(path)["used_at"])
                self.assertEqual(path.exists(), mode == "file")
                if mode == "file":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_of_two_processes_taking_one_token_one_wins(self):
        home = db_home(self)
        _url, code, _path = pairing.issue_web_pair(home.state, "https://example.test/covey")
        code_text = (
            "import sys\n"
            "from pathlib import Path\n"
            "from covey.service import pairing\n"
            "print(pairing.verify_web_pair(Path(sys.argv[1]), sys.argv[2]))\n"
        )
        children = [start_worker(home, code_text, str(home.state), code) for _ in range(4)]
        answers = sorted(finish_worker(child).strip().splitlines()[-1] for child in children)
        self.assertEqual(answers, ["False", "False", "False", "True"])


class GenericWritesTest(unittest.TestCase):
    """Defects 5, 6, 7, 13 and 14: what the generic table ops of the service may not do."""

    def setUp(self):
        self.state = db_home(self).state

    def call(self, op, args):
        return state_adapter.call(self.state, op, args)

    def refused(self, op, args) -> str:
        with self.assertRaises(client.Refused) as caught:
            self.call(op, args)
        return caught.exception.code

    def test_a_delete_names_its_rows(self):
        for n in (1, 2):
            self.call("table.upsert", {"table": "topic_desk", "row": {"topic_id": f"t_{n}", "desk_state": "open",
                                                                      "updated_at": time.time()}})
        for args in ({"where": {}}, {"key": {}}, {}, {"where": "topic_id = 't_1'"}, {"key": ["t_1"]},
                     {"key": {"topic_id": "t_1"}, "where": {"desk_state": "open"}}):
            with self.subTest(args=args):
                self.assertEqual(self.refused("table.delete", {"table": "topic_desk", **args}), "bad_request")
        self.assertEqual(self.call("table.count", {"table": "topic_desk"})["count"], 2)
        for table in ("card_sequences", "client_ops", "meta", "changes"):
            with self.subTest(table=table):
                self.assertEqual(self.refused("table.delete", {"table": table, "where": {"x": 1}}), "bad_request")

    def test_a_claim_is_written_by_the_claim_ops_only(self):
        claim = {"scope": "inbound", "op_id": "op_1", "req_hash": "h1", "result_json": '{"step":1}'}
        self.assertTrue(self.call("client_op.claim", claim)["claimed"])
        self.call("client_op.finish", {**claim, "status": "done", "result_json": '{"done":true}'})
        self.assertEqual(self.refused("table.upsert", {"table": "client_ops", "row": {
            "scope": "inbound", "op_id": "op_1", "req_hash": "h2", "status": "claimed", "created_at": time.time()}}),
            "bad_request")
        self.assertEqual(self.refused("client_op.claim", {**claim, "req_hash": "h2"}), "conflict")
        self.assertEqual(self.refused("client_op.finish", {**claim, "req_hash": "h2", "status": "done"}), "conflict")
        self.assertEqual(self.refused("client_op.put", {"scope": "inbound", "op_id": "op_1", "result_json": "{}"}),
                         "bad_request")
        self.assertEqual(self.refused("client_op.delete", {"scope": "inbound", "all": True}), "bad_request")
        row = state_adapter.read_client_op(self.state, "inbound", "op_1")
        self.assertEqual((row["req_hash"], row["status"], row["result_json"]), ("h1", "done", '{"done":true}'))

    def test_a_delete_key_holds_exact_values_only(self):
        for n in (1, 2):
            self.call("table.upsert", {"table": "topic_desk", "row": {"topic_id": f"t_{n}", "desk_state": "open"}})
        for key in ({"topic_id": {"is_null": False}}, {"topic_id": {"in": ["t_1", "t_2"]}},
                    {"topic_id": "t_1", "desk_state": "open"}):
            with self.subTest(key=key):
                self.assertEqual(self.refused("table.delete", {"table": "topic_desk", "key": key, "expect_rev": 1}),
                                 "bad_request")
        self.assertEqual(self.call("table.count", {"table": "topic_desk"})["count"], 2)
        self.assertEqual(self.call("table.delete", {"table": "topic_desk", "key": {"topic_id": "t_1"}})["deleted"], 1)

    def test_a_finished_claim_stays_finished(self):
        claim = {"scope": "inbound", "op_id": "op_done", "req_hash": "h1", "expires_at": time.time() + 3600}
        self.call("client_op.claim", {**claim, "result_json": '{"v":1}'})
        self.call("client_op.finish", {**claim, "status": "done", "result_json": '{"done":true}'})
        # A finish that leaves out the claim's request hash, or a reclaim, does not turn it back.
        self.assertEqual(self.refused("client_op.finish", {"scope": "inbound", "op_id": "op_done", "status": "claimed",
                                                           "fate": "hijacked", "result_json": "{}"}), "conflict")
        self.assertEqual(self.refused("client_op.claim", {**claim, "req_hash": "h2", "reclaim": True}), "conflict")
        self.assertFalse(self.call("client_op.claim", {**claim, "reclaim": True})["claimed"])
        # Expired before a time still to come is not expired: the live claim stays.
        self.call("client_op.claim", {"scope": "inbound", "op_id": "op_live", "expires_at": time.time() + 3600})
        self.assertEqual(self.call("client_op.delete", {"scope": "inbound", "expired_before": time.time() + 10**9})
                         ["deleted"], 0)
        self.assertEqual(self.refused("client_op.delete", {"scope": "inbound", "expired_before": float("inf")}),
                         "bad_request")
        row = state_adapter.read_client_op(self.state, "inbound", "op_done")
        self.assertEqual((row["req_hash"], row["status"], row["fate"]), ("h1", "done", ""))
        self.assertIsNotNone(state_adapter.read_client_op(self.state, "inbound", "op_live"))

    def test_an_inbound_marker_in_flight_is_claimed_until_it_completes(self):
        inbound_ledger.claim_in_flight(self.state, "om_status", {"chat_id": "oc_1", "content": "hi"})
        inbound_ledger.note(self.state, "om_status", "", event={"chat_id": "oc_1", "content": "hi"})
        op_id = hashlib.sha256(b"om_status").hexdigest()
        row = state_adapter.read_client_op(self.state, "inbound", op_id)
        self.assertEqual((row["status"], json.loads(row["result_json"])["in_flight"]), ("claimed", True))
        inbound_ledger.finish_claim(self.state, "om_status")
        self.assertEqual(state_adapter.read_client_op(self.state, "inbound", op_id)["status"], "done")

    def test_a_counter_never_goes_back(self):
        nexts = [self.call("meta.next_seq", {"key": "next_topic_number"})["value"] for _ in range(2)]
        self.assertEqual(nexts, [1, 2])
        self.assertEqual(self.refused("meta.put", {"entries": {"next_topic_number": "1"}}), "bad_request")
        self.assertEqual(self.refused("table.upsert", {"table": "meta", "row": {"k": "next_topic_number", "v": "1"}}),
                         "bad_request")
        state_router.write_routed_json(self.state / "topics" / "counter.json", {"next": 1})  # An old counter file.
        self.assertEqual(self.call("meta.next_seq", {"key": "next_topic_number"})["value"], 3)
        state_router.write_routed_json(self.state / "topics" / "counter.json", {"next": 10})  # A newer one lifts it.
        self.assertEqual(self.call("meta.next_seq", {"key": "next_topic_number"})["value"], 10)

    def test_a_row_given_by_its_key_alone_is_added_once(self):
        before = self.call("table.count", {"table": "changes"})["count"]
        first = self.call("table.upsert", {"table": "topic_desk", "row": {"topic_id": "t_k"}})
        again = self.call("table.upsert", {"table": "topic_desk", "row": {"topic_id": "t_k"}})
        self.assertEqual((first["revision"], again["revision"], again["inserted"]), (1, 1, False))
        row = self.call("table.get", {"table": "topic_desk", "key": {"topic_id": "t_k"}})["row"]
        self.assertEqual(row["revision"], 1)
        self.assertEqual(self.call("table.count", {"table": "changes"})["count"], before + 1)

    def test_a_key_alone_where_other_columns_are_required_is_refused(self):
        before = self.call("table.count", {"table": "changes"})["count"]
        for table, row in (("memory_aliases", {"old_ref": "ghost"}), ("meta", {"k": "phantom"})):
            with self.subTest(table=table):
                self.assertEqual(self.refused("table.upsert", {"table": table, "row": row}), "bad_request")
        self.assertEqual(self.call("table.count", {"table": "memory_aliases"})["count"], 0)
        self.assertEqual(self.call("table.count", {"table": "changes"})["count"], before)

    def test_bad_numbers_are_bad_requests_and_counters_stay_in_range(self):
        for op, args in (
                ("client_op.claim", {"scope": "inbound", "op_id": "bad1", "expires_at": "abc"}),
                ("table.upsert", {"table": "topic_desk", "row": {"topic_id": "t_bad", "desk_state": "open",
                                                                 "revision": "abc"}}),
                ("table.upsert", {"table": "card_sequences", "row": {"channel_id": "feishu", "card_id": "c1",
                                                                     "seq": "abc"}}),
                ("table.upsert", {"table": "topic_desk", "row": {"topic_id": "t_big", "desk_state": "open",
                                                                 "seen_at": 2**63}}),
                ("table.list", {"table": "topic_desk", "offset": 2**63}),
                ("meta.raise_seq", {"key": "next_job_id", "at_least": 2**63}),
                ("meta.next_seq", {"key": "next_job_id", "min_next": 2**53})):
            with self.subTest(op=op, args=args):
                self.assertEqual(self.refused(op, args), "bad_request")
        self.assertEqual(self.call("meta.next_seq", {"key": "next_job_id"})["value"], 1)

    def test_an_answer_never_echoes_more_than_its_frame_keeps(self):
        sock = client.connect(state_adapter.client_for(self.state).path, 5.0)
        try:
            client.introduce(sock, "test", "", 5.0)
            sock.sendall(wire.encode({"id": "x" * 100_000, "op": "status", "args": {}}))
            answer = wire.receive(sock)
        finally:
            sock.close()
        self.assertEqual((answer["id"], answer["ok"], answer["error"]["code"]), (None, False, "bad_request"))
        self.assertEqual(self.refused("kv.put", {"namespace": "ns", "key": "k" * 5000, "value": 1}), "bad_request")

    def test_a_typed_request_id_finds_its_own_card_only(self):
        for token, request_id in (("int-request", 1042), ("str-request", "1042")):
            write_json(self.state / "questions" / f"{token}.json",
                       {"token": token, "request_id": request_id, "status": "pending"})
        found = {repr(value): sorted(doc["token"] for _, doc in directory_store(self.state / "questions")
                                     .query(request_id=value)) for value in (1042, "1042")}
        self.assertEqual(found, {"1042": ["int-request"], "'1042'": ["str-request"]})


class TransactionsTest(unittest.TestCase):
    """Defects 8 and 10: an answer too large for a frame after the write committed; a rolled-back write that left the
    status mirror of meta changed."""

    def test_an_answer_over_the_frame_budget_writes_nothing(self):
        tmp = tempfile.TemporaryDirectory(dir=local_temp_root())
        self.addCleanup(tmp.cleanup)
        database = db.open_database(Path(tmp.name))
        self.addCleanup(database.conn.close)
        steps = [{"op": "upsert", "args": {"table": "kv_settings", "row": {
            "namespace": "ns", "key": f"k{n}", "value_json": json.dumps("v" * 400), "schema_version": 1,
            "updated_at": 1.0}}} for n in range(4)]
        with mock.patch.object(ops, "RESULT_BUDGET", 120):
            with self.assertRaises(ops.OpError) as caught:
                ops.tx_batch(database, {"ops": steps})
        self.assertEqual(caught.exception.code, "too_large")
        self.assertEqual(ops.table_count(database, {"table": "kv_settings"})["count"], 0)
        result, _seq = ops.tx_batch(database, {"ops": steps})
        self.assertEqual(len(result["results"]), 4)

    def test_a_claim_of_large_rows_answers_without_their_results(self):
        state = db_home(self).state
        big = json.dumps({"pad": "x" * (4_300_000)})
        for op_id in ("big_1", "big_2"):
            state_adapter.call(state, "client_op.claim", {"scope": "inbound", "op_id": op_id, "result_json": big})
        answer = state_adapter.tx_batch(state, [
            {"op": "client_op_claim", "args": {"scope": "inbound", "op_id": op_id, "result_json": "{}"}}
            for op_id in ("big_1", "big_2")])
        self.assertEqual([each["claimed"] for each in answer["results"]], [False, False])
        self.assertNotIn("result_json", answer["results"][0]["row"])
        self.assertEqual(state_adapter.read_client_op(state, "inbound", "big_1")["result_json"], big)

    def test_a_rolled_back_batch_leaves_the_status_meta_as_it_was(self):
        state = db_home(self).state

        def status_meta():
            return {row["k"]: row["v"] for row in state_adapter.call(state, "status")["meta"]}
        state_adapter.call(state, "meta.next_seq", {"key": "next_job_id"})
        before = status_meta()
        with self.assertRaises(client.Refused):
            state_adapter.tx_batch(state, [
                {"op": "meta_next_seq", "args": {"key": "next_job_id"}},
                {"op": "meta_put", "args": {"entries": {"custom_marker": "after"}}},
                {"op": "upsert", "args": {"table": "kv_settings", "expect_rev": 99, "row": {
                    "namespace": "ns", "key": "missing", "value_json": "1", "schema_version": 1, "updated_at": 1.0}}},
            ])
        self.assertEqual(status_meta(), before)
        self.assertEqual(state_adapter.meta_get(state, ["next_job_id"])["next_job_id"], before["next_job_id"])


class ClaimOnceTest(unittest.TestCase):
    """A one-time claim (state.claim_once) is had once in DB mode as on disk: a second call of the same process, the
    same event delivered again, finds it taken."""

    def test_the_same_process_claims_an_event_once(self):
        from covey.core.state import claim_once
        for mode, make in (("file", file_home), ("db", db_home)):
            with self.subTest(mode=mode):
                state = make(self).state
                self.assertEqual([claim_once(state / "inbound-messages", "evt-1") for _ in range(2)], [True, False])
                self.assertEqual([claim_once(state / "stranger-replies", "2026-12-22-ou_x") for _ in range(2)],
                                 [True, False])

    def test_of_two_threads_with_the_same_content_one_claims(self):
        import threading
        from covey.core.state import claim_once
        state = db_home(self).state
        barrier, wins = threading.Barrier(2), []

        def claim():
            barrier.wait()
            wins.append(claim_once(state / "inbound-messages", "race-evt", '{"same": 1}'))
        threads = [threading.Thread(target=claim) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(wins), [False, True])


class LostAnswersTest(unittest.TestCase):
    """Defect 9: a claim that committed but whose answer was lost was sent again and found "held by another"."""

    def lose_first_answer(self, op_name: str):
        """Patch the client so that the first answer to ``op_name`` is read and then lost, as a dropped connection does."""
        send = client._send_and_read
        lost = []

        def dropping(sock, frame, request_id, timeout):
            answer = send(sock, frame, request_id, timeout)
            if f'"op":"{op_name}"'.encode() in frame.replace(b" ", b"") and not lost:
                lost.append(request_id)
                raise client.Uncertain("answer lost")
            return answer
        patcher = mock.patch.object(client, "_send_and_read", dropping)
        patcher.start()
        self.addCleanup(patcher.stop)
        return lost

    def test_the_first_claim_of_an_inbound_message_is_its_own_after_a_lost_answer(self):
        state = db_home(self).state
        lost = self.lose_first_answer("client_op.claim")
        outcome = inbound_ledger.claim_in_flight(state, "om_lost_answer", {"chat_id": "oc_x"})
        self.assertEqual(len(lost), 1)
        self.assertEqual(outcome.state, inbound_ledger.CLAIM_CLAIMED)
        op_id = hashlib.sha256(b"om_lost_answer").hexdigest()
        row = state_adapter.read_client_op(state, "inbound", op_id)
        self.assertEqual(row["holder_pid"], state_adapter.holder_identity()[0])
        # Another process's claim of the same message is still turned away.
        other = state_adapter.call(state, "client_op.claim", {"scope": "inbound", "op_id": op_id, "holder_pid": 1,
                                                              "result_json": row["result_json"]})
        self.assertFalse(other["claimed"])

    def test_a_compare_and_set_whose_answer_was_lost_is_not_sent_again(self):
        state = db_home(self).state
        put = state_adapter.call(state, "table.upsert", {"table": "kv_settings", "row": {
            "namespace": "ns", "key": "cas", "value_json": "1", "schema_version": 1, "updated_at": 1.0}})
        self.lose_first_answer("table.upsert")
        with self.assertRaises(client.Uncertain):
            state_adapter.call(state, "table.upsert", {"table": "kv_settings", "expect_rev": put["revision"], "row": {
                "namespace": "ns", "key": "cas", "value_json": "2", "schema_version": 1, "updated_at": 2.0}})
        row = state_adapter.call(state, "table.get", {"table": "kv_settings", "key": {"namespace": "ns", "key": "cas"}})
        self.assertEqual((row["row"]["value_json"], row["row"]["revision"]), ("2", put["revision"] + 1))

    def test_which_requests_go_again_on_their_own(self):
        self.assertTrue(client.replay_safe("table.upsert", {"table": "t", "row": {}}))
        self.assertFalse(client.replay_safe("table.upsert", {"table": "t", "row": {}, "expect_rev": 3}))
        self.assertTrue(client.replay_safe("client_op.claim", {"attempt": "a1"}))
        self.assertFalse(client.replay_safe("client_op.claim", {}))
        self.assertFalse(client.replay_safe("tx.batch", {"ops": [{"op": "upsert", "args": {"expect_rev": 1}},
                                                                 {"op": "meta_next_seq", "args": {}}]}))
        self.assertFalse(client.replay_safe("tx.batch", {"ops": [{"op": "mystery", "args": {}}]}))
        self.assertFalse(client.replay_safe("channel.upsert", {"row": {}, "match_empty_msg": False}))


class DecisionWritersTest(unittest.TestCase):
    """A decision's writers in DB mode: naming it by its code writes that column only, and clearing void decisions leaves
    one brought back meanwhile."""

    def test_naming_a_decision_by_its_code_keeps_a_change_made_meanwhile(self):
        state = db_home(self).state
        entry = memstore.add_decision(state, scope="topic", owner_key="t_dec", question="q", answer="a")
        real, fired = state_adapter.tx_batch, []

        def changed_meanwhile(state_dir, ops, *args, **kwargs):
            if not fired:  # After the sync read the row, before it writes: the decision is settled.
                fired.append(True)
                memstore.set_status(state, entry.ref, "done")
            return real(state_dir, ops, *args, **kwargs)

        with mock.patch.object(state_adapter, "tx_batch", side_effect=changed_meanwhile):
            state_adapter.sync_memory_short_codes(state, {entry.ref: "DZZZZ"})
        row = state_adapter.read_memory(state, entry.ref)
        self.assertEqual((row["short_code"], row["status"]), ("DZZZZ", "done"))

    def test_clearing_void_decisions_keeps_one_brought_back_meanwhile(self):
        state = db_home(self).state
        old = time.time() - 400 * 86400
        entry = memstore.add_decision(state, scope="topic", owner_key="t_dec", question="q", answer="a", now=old)
        memstore.set_status(state, entry.ref, "void", now=old)
        real = state_adapter.call

        def brought_back(state_dir, op, args=None, *rest, **kwargs):
            if op == "table.delete" and (args or {}).get("table") == "memories":
                state_adapter.upsert_memory(state, {**state_adapter.read_memory(state, entry.ref), "status": "active"})
            return real(state_dir, op, args, *rest, **kwargs)

        with mock.patch.object(state_adapter, "call", side_effect=brought_back):
            memstore.compact_decisions(state, "topic", "t_dec", time.time() - 30 * 86400)
        self.assertEqual(state_adapter.read_memory(state, entry.ref)["status"], "active")


class SharedTopicNumbersTest(unittest.TestCase):
    """The shared T-number index of the main line, built from the topics table in DB mode."""

    def test_the_index_numbers_topics_per_chat_from_the_database(self):
        from covey.app import topic_links
        from covey.app.butler import butler_topics
        state = db_home(self).state
        for tid, chat, num, proxy in (("t_a", "oc_1", 1, False), ("t_b", "oc_2", 2, False), ("t_c", "oc_1", 3, True)):
            write_json(topics.topic_file(state, tid), {"topic_id": tid, "chat_id": chat, "topic_number": num,
                                                       "proxy": proxy, "title": tid})
        self.assertFalse((state / "topics").exists())
        index = topics.topic_number_index(state)
        self.assertEqual((index.by_chat_num[("oc_1", 1)], index.by_chat_num[("oc_2", 2)], index.by_num[2]),
                         ("t_a", "t_b", ("t_b", "oc_2")))
        self.assertEqual(index.entries["t_c"], (3, "oc_1", True))
        self.assertEqual(topics.find_topic_by_number(state, "T2", "oc_2")["topic_id"], "t_b")
        self.assertIsNone(topics.find_topic_by_number(state, "T2", "oc_1"))  # Another chat's T2.
        self.assertEqual(butler_topics.numbered_topic(state, "oc_1", 3), "t_c")
        self.assertEqual(topic_links.topic_numbers(state, "oc_1"), {1: "t_a", 3: "t_c"})  # Active by the row's time.
        write_json(topics.topic_file(state, "t_d"), {"topic_id": "t_d", "chat_id": "oc_1", "topic_number": 4})
        self.assertEqual(butler_topics.numbered_topic(state, "oc_1", 4), "t_d")
        state_router.unlink(topics.topic_file(state, "t_a"))
        self.assertEqual(butler_topics.numbered_topic(state, "oc_1", 1), "")

    def test_an_older_topic_written_back_moves_the_index_and_its_time(self):
        from covey.app.butler import butler_topics
        state = db_home(self).state
        path = topics.topic_file(state, "t_old")
        write_json(path, {"topic_id": "t_old", "chat_id": "oc_1", "topic_number": 1, "title": "old"})
        write_json(topics.topic_file(state, "t_new"), {"topic_id": "t_new", "chat_id": "oc_1", "topic_number": 2})
        self.assertEqual(butler_topics.numbered_topic(state, "oc_1", 1), "t_old")  # Built and kept.
        written = state_router.mtime(path)
        time.sleep(0.01)
        doc = read_json(path)  # As every topic.json writer does: read, change, write back.
        doc["chat_id"] = "oc_2"
        write_json(path, doc)
        self.assertGreater(state_router.mtime(path), written)
        self.assertEqual((butler_topics.numbered_topic(state, "oc_2", 1), butler_topics.numbered_topic(state, "oc_1", 1)),
                         ("t_old", ""))


PROBE = """
import glob, os
from os.path import exists as early_exists
from pathlib import Path

def owner_chat(state):
    return (Path(state) / "owner-identity.json").stat()

def replace_onto(state, spare):
    os.replace(spare, Path(state) / "jobs" / "k1.json")

def rename_onto(state, spare):
    Path(spare).rename(Path(state) / "questions" / "q1.json")

def mirror_write(state):
    with open(Path(state) / "owner-chat.json", "w", encoding="utf-8") as handle:
        handle.write("{}")

def os_open_write(state):
    os.close(os.open(Path(state) / "jobs" / "k3.json", os.O_WRONLY | os.O_CREAT, 0o600))

def path_exists(state):
    return os.path.exists(os.path.join(state, "jobs", "k4.json"))

def early(state):
    return early_exists(os.path.join(state, "jobs", "k4.json"))

def listed(state):
    return glob.glob(os.path.join(state, "jobs", "*.json"))

def resolved(state):
    return (Path(state) / "jobs" / "k5.json").resolve()
"""
# Never written: code compiled under this name counts as Covey's, as the guard tells Covey's frames by their file.
PROBE_FILE = REPO / "covey" / "core" / "disk_guard_probe.py"


class DiskGuardTest(unittest.TestCase):
    """tests/support/state_db.py DiskGuard: each way Covey's code can touch a database row as a file is noted."""

    def test_each_kind_of_bare_call_is_noted(self):
        probe = {}
        exec(compile(PROBE, str(PROBE_FILE), "exec"), probe)  # Before any guard: its early_exists is the real one.
        state = db_home(self).state
        for name in ("spare1.tmp", "spare2.tmp"):
            (state / name).write_text("{}", encoding="utf-8")
        guard = DiskGuard()  # Inside db_home's: Covey's calls are noted here, the outer one sees this guard's frame.
        try:
            for name, args in (("owner_chat", ()), ("replace_onto", (state / "spare1.tmp",)),
                               ("rename_onto", (state / "spare2.tmp",)), ("mirror_write", ()), ("os_open_write", ()),
                               ("path_exists", ()), ("early", ()), ("listed", ()), ("resolved", ())):
                with contextlib.suppress(OSError):
                    probe[name](state, *args)
        finally:
            found = guard.stop()
        self.assertCountEqual([line.split(" ", 1)[1] for line in found], [
            "owner_chat stat owner-identity.json",  # A mirror read by anyone but the routing layer.
            "replace_onto os.replace k1.json",  # A replace's target.
            "rename_onto rename q1.json",  # A rename's target.
            "mirror_write open owner-chat.json",  # An open for writing a mirror.
            "os_open_write os.open k3.json",
            "path_exists os.path.exists k4.json",
            "early os.stat (via exists) k4.json",  # Bound before the patch: found by walking up from os.stat.
            "listed glob.glob *.json"])  # resolved: a resolve's lstat is no read.

    def test_a_worker_is_guarded_too(self):
        home = db_home(self)
        code = ("import sys\nfrom pathlib import Path\n"
                "exec(compile('def touch(state):\\n    return (Path(state) / \"jobs\" / \"k.json\").exists()\\n',"
                " sys.argv[2], 'exec'), globals())\n"
                "touch(sys.argv[1])\n")
        child = start_worker(home, code, str(home.state), str(PROBE_FILE))
        with self.assertRaisesRegex(AssertionError, r"covey/core/disk_guard_probe\.py:\d+ touch exists k\.json"):
            finish_worker(child)


if __name__ == "__main__":
    unittest.main()
