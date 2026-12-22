"""Dual-mode (mode=file vs mode=db) contract and regression tests for the 24-table state adapter.

Covers every SQLite state table, short-transaction atomicity and optimistic concurrency, high-sensitivity
entity invariants (turns, verified results, questions, checkpoints, desk/seen/pins, co-creation branches,
projects and memories), strict disk boundaries (proxy settings/contacts and offline identity mirrors),
and cross-CLI / Feishu / backend read-write parity.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

from support.processes import leftover_check
from support.records import write_job, write_topic
from support.state_db import db_home, file_home

from covey.app.butler import butler_topics
from covey.app.project import project_lead
from covey.app.questions import question_display
from covey.app.web import web_pairing, web_sync as app_web_sync
from covey.backends.agy import accounts as agy_accounts
from covey.cards import question_cards
from covey.core import (
    branch_context,
    card_sequence,
    checkpoint,
    daily_briefing,
    desk_state,
    file_cache,
    first_import,
    inbound_ledger,
    job_archive,
    jobs,
    memstore,
    project_memory,
    projects,
    proxy,
    repomap,
    saved_results,
    state_adapter,
    state_router,
    store,
    topic_pins,
    topic_seen,
    topics,
    web_sync as core_web_sync,
    workspaces,
)
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.state import read_json, read_object, write_durable_json, write_json
from covey.feishu import transport
from covey.state import client, ops, place

setUpModule, tearDownModule = leftover_check(timeout=5)



class DualModeCase(unittest.TestCase):
    """Base test case providing isolated mode=file and real covey-state mode=db state directories."""

    def make_env(self, mode: str) -> Path:
        return (db_home(self) if mode == "db" else file_home(self)).state


class All24TablesContractTest(DualModeCase):
    def test_default_mode_is_file_and_switches_only_via_mode_json(self):
        state = self.make_env("file")
        self.assertEqual(state_adapter.mode_of(state), "file")
        self.assertFalse(state_adapter.is_db_mode(state))
        mode_file = place.folder(state) / place.MODE
        mode_file.parent.mkdir(mode=0o700, exist_ok=True)
        mode_file.write_text(json.dumps({"mode": "file"}), encoding="utf-8")
        state_adapter.reset_mode_cache()
        self.assertEqual(state_adapter.mode_of(state), "file")
        self.assertFalse(state_adapter.is_db_mode(state))

    def test_only_a_read_of_kept_copies_goes_by_the_mode_read_a_moment_ago(self):
        state = self.make_env("file")
        path = state / "projects" / "p1.json"
        mode_file = place.folder(state) / place.MODE
        mode_file.parent.mkdir(mode=0o700, exist_ok=True)

        def switch(text):
            staged = mode_file.with_suffix(".tmp")
            staged.write_text(text, encoding="utf-8")
            os.replace(staged, mode_file)

        def routed(read):
            return state_router.route_path(path, read=read) is not None

        file_mode, db_mode = json.dumps({"mode": "file"}), json.dumps({"mode": "db"})
        switch(file_mode)
        state_adapter.reset_mode_cache()
        with mock.patch.object(state_adapter, "MODE_KEPT", 3600.0):
            with file_cache.reading():
                self.assertFalse(routed(read=True))
                switch(db_mode)
                self.assertFalse(routed(read=True))  # The mode of a moment ago, as the copies are.
                self.assertTrue(routed(read=False))  # A write asks the disk, inside the scope too.
                self.assertTrue(routed(read=True))  # And what it found is what the reads go by from then on.
                switch(file_mode)
                with file_cache.bypass():  # The read a write is based on (core/state.py read_for_write).
                    self.assertFalse(routed(read=True))
                switch("{")
                with self.assertRaises(client.Unreachable):
                    routed(read=False)
                with self.assertRaises(client.Unreachable):  # Never the mode before, once the disk says none known.
                    routed(read=True)
            switch(db_mode)
            self.assertTrue(routed(read=True))  # Outside the scope every read asks the disk.
            switch(file_mode)
            self.assertFalse(routed(read=True))
        with mock.patch.object(state_adapter, "MODE_KEPT", 0.0), file_cache.reading():
            switch(db_mode)
            self.assertTrue(routed(read=True))

    def test_explicit_read_false_listings_see_a_mode_switch_inside_a_read_scope(self):
        """T3276: written_since/has_json default to read=False so write guards stay correct. Their internal directory
        listing must forward that flag; inside file_cache.reading() a file->db switch is seen at once instead of the
        cached file answer (which made written_since return None). Uses the DB home's live state service."""
        state = self.make_env("db")
        mode_file = place.folder(state) / place.MODE

        def switch(text):
            staged = mode_file.with_suffix(".tmp")
            staged.write_text(text, encoding="utf-8")
            os.replace(staged, mode_file)

        jobs = state / "jobs"
        switch(json.dumps({"mode": "file"}))
        state_adapter.reset_mode_cache()
        with mock.patch.object(state_adapter, "MODE_KEPT", 3600.0), file_cache.reading():
            # Warm the one-second read cache with the file answer.
            self.assertEqual(state_adapter.recent_mode_of(state), "file")
            switch(json.dumps({"mode": "db"}))
            # read=True keeps the stale file answer: jobs/ is not DB-routed, so written_since is None.
            self.assertIsNone(state_router.written_since(jobs, 0.0, read=True))
            # Explicit read=False asks the disk and reaches the live DB: an empty listing is []/False, never None.
            self.assertEqual(state_router.written_since(jobs, 0.0, read=False), [])
            self.assertFalse(state_router.has_json(jobs, read=False))

    def test_meta_next_seq_client_ops_and_card_sequences_quiet_invariants(self):
        state = self.make_env("db")
        before_count = int(state_adapter.call(state, "table.count", {"table": "changes"})["count"])

        # meta.next_seq increments monotonically for both allowed sequences.
        self.assertEqual(state_adapter.call(state, "meta.next_seq", {"key": "next_topic_number"})["value"], 1)
        self.assertEqual(state_adapter.call(state, "meta.next_seq", {"key": "next_topic_number"})["value"], 2)
        self.assertEqual(state_adapter.call(state, "meta.next_seq", {"key": "next_job_id"})["value"], 1)
        self.assertEqual(state_adapter.call(state, "meta.next_seq", {"key": "next_job_id"})["value"], 2)

        # client_ops idempotency never appends to changes.
        claimed = state_adapter.call(
            state,
            "client_op.claim",
            {"scope": "inbound", "op_id": "op_dedupe_1", "result_json": '{"status":"in_flight"}'},
        )
        self.assertTrue(claimed["claimed"])
        again = state_adapter.call(
            state,
            "client_op.claim",
            {"scope": "inbound", "op_id": "op_dedupe_1", "result_json": '{"status":"in_flight"}'},
        )
        self.assertFalse(again["claimed"])
        state_adapter.call(
            state,
            "client_op.finish",
            {"scope": "inbound", "op_id": "op_dedupe_1", "status": "done", "result_json": '{"status":"done"}'},
        )

        # card_sequences reserves monotonically via channel.reserve_card_seq without changes rows or disk lock dirs.
        handle = card_sequence.file_card(state / "browse-cards" / "demo.json", {"card_id": "card_abc"})
        seq1 = card_sequence.reserve(handle)
        seq2 = card_sequence.reserve(handle)
        self.assertGreater(seq1, 0)
        self.assertEqual(seq2, seq1 + 1)
        self.assertFalse((state / "browse-cards" / ".locks").exists())
        self.assertFalse((state / "browse-cards" / "demo.json").exists())

        after_count = int(state_adapter.call(state, "table.count", {"table": "changes"})["count"])
        self.assertEqual(after_count, before_count)

    def test_all_24_tables_crud_tx_batch_atomic_rollback_and_expect_rev_cas(self):
        state = self.make_env("db")
        now = time.time()
        self.assertEqual(len(ops.TABLE_SPECS), 24)

        # 1. meta
        state_adapter.meta_put(state, {"custom_marker": "v1"})
        self.assertEqual(state_adapter.meta_get(state, ["custom_marker"]).get("custom_marker"), "v1")

        # 2. kv_settings (+ expect_rev optimistic concurrency conflict check)
        put1 = state_adapter.call(
            state,
            "table.upsert",
            {
                "table": "kv_settings",
                "row": {
                    "namespace": "test_ns",
                    "key": "k1",
                    "value_json": '{"a":1}',
                    "schema_version": 1,
                    "updated_at": now,
                },
            },
        )
        self.assertEqual(put1["revision"], 1)
        with self.assertRaises(client.Refused) as cas_err:
            state_adapter.call(
                state,
                "table.upsert",
                {
                    "table": "kv_settings",
                    "expect_rev": 99,
                    "row": {
                        "namespace": "test_ns",
                        "key": "k1",
                        "value_json": '{"a":2}',
                        "schema_version": 1,
                        "updated_at": now + 1,
                    },
                },
            )
        self.assertEqual(cas_err.exception.code, "conflict")

        # Atomic tx.batch rollback: first op valid, second op fails CAS -> neither persists.
        with self.assertRaises(client.Refused) as batch_err:
            state_adapter.tx_batch(
                state,
                [
                    {
                        "op": "upsert",
                        "args": {
                            "table": "kv_settings",
                            "row": {
                                "namespace": "test_ns",
                                "key": "rolled_back",
                                "value_json": '{"rolled":true}',
                                "schema_version": 1,
                                "updated_at": now,
                            },
                        },
                    },
                    {
                        "op": "upsert",
                        "args": {
                            "table": "kv_settings",
                            "expect_rev": 77,
                            "row": {
                                "namespace": "test_ns",
                                "key": "k1",
                                "value_json": '{"a":3}',
                                "schema_version": 1,
                                "updated_at": now + 2,
                            },
                        },
                    },
                ],
            )
        self.assertEqual(batch_err.exception.code, "conflict")
        self.assertIsNone(state_adapter.kv_get(state, "test_ns", "rolled_back"))

        # 3..24: Exercise every remaining table in schema.py (direct short-tx CRUD round-trip).
        table_samples = [
            ("topics", {"topic_id": "t_all_1", "topic_number": 501, "title": "演示", "updated_at": now}, {"topic_id": "t_all_1"}),
            ("topic_aliases", {"alias_hash": "a" * 64, "topic_id": "t_all_1", "updated_at": now}, {"alias_hash": "a" * 64}),
            ("topic_desk", {"topic_id": "t_all_1", "desk_state": "open", "updated_at": now}, {"topic_id": "t_all_1"}),
            ("topic_pins", {"chat_id": "oc_p1", "topic_id": "t_all_1", "pinned_at": now}, {"chat_id": "oc_p1", "topic_id": "t_all_1"}),
            ("turns", {"job_key": "jk_1", "job_id": 1, "topic_id": "t_all_1", "status": "done", "created_at": now, "updated_at": now}, {"job_key": "jk_1"}),
            ("turn_steps", {"job_key": "jk_1", "step_seq": 1, "kind": "tool", "payload_json": "{}", "ts": now}, {"job_key": "jk_1", "step_seq": 1}),
            ("verified_results", {"record_kind": "reply", "lookup_key": "b" * 64, "job_key": "jk_1", "raw_json": '{"ok":1}', "updated_at": now}, {"record_kind": "reply", "lookup_key": "b" * 64}),
            ("checkpoints", {"job_key": "jk_1", "topic_id": "t_all_1", "phase": "收尾", "payload_json": "{}", "updated_at": now}, {"job_key": "jk_1"}),
            ("questions", {"token": "tok_all_1", "topic_id": "t_all_1", "status": "pending", "created_at": now, "updated_at": now}, {"token": "tok_all_1"}),
            ("interactions", {"kind": "note", "token": "int_1", "topic_id": "t_all_1", "status": "held", "payload_json": "{}", "created_at": now, "updated_at": now}, {"kind": "note", "token": "int_1"}),
            ("projects", {"project_id": "proj_all_1", "name": "专项甲", "created_at": now, "updated_at": now}, {"project_id": "proj_all_1"}),
            ("project_items", {"project_id": "proj_all_1", "kind": "inbox", "item_id": "it_1", "payload_json": "{}", "created_at": now, "updated_at": now}, {"project_id": "proj_all_1", "kind": "inbox", "item_id": "it_1"}),
            ("memories", {"entry_id": "global:m1", "short_code": "R2345", "scope": "global", "kind": "rule", "title": "规则", "body": "内容", "created_at": now, "updated_at": now}, {"entry_id": "global:m1"}),
            ("memory_codes", {"short_code": "R2345", "ref": "global:m1"}, {"short_code": "R2345"}),
            ("memory_aliases", {"old_ref": "legacy:1", "ref": "global:m1"}, {"old_ref": "legacy:1"}),
            ("timers", {"kind": "revisit", "timer_key": "tm_1", "topic_id": "t_all_1", "state": "waiting", "payload_json": "{}", "updated_at": now}, {"kind": "revisit", "timer_key": "tm_1"}),
            ("workflows", {"kind": "collab", "wf_id": "wf_1", "topic_id": "t_all_1", "state": "open", "payload_json": "{}", "created_at": now, "updated_at": now}, {"kind": "collab", "wf_id": "wf_1"}),
            ("accounts_runtime", {"kind": "quota", "item_key": "src1", "payload_json": "{}", "updated_at": now}, {"kind": "quota", "item_key": "src1"}),
            ("card_sequences", {"channel_id": "feishu", "card_id": "c_all_1", "seq": 1, "config_seq": 0, "updated_at": now}, {"channel_id": "feishu", "card_id": "c_all_1"}),
        ]
        covered = {"meta", "kv_settings", "changes", "channel_bindings"}
        for table, row, pk in table_samples:
            covered.add(table)
            state_adapter.call(state, "table.upsert", {"table": table, "row": row})
            fetched = state_adapter.call(state, "table.get", {"table": table, "key": pk})
            self.assertIsNotNone(fetched["row"], f"missing row after upsert for {table}")
            listed = state_adapter.list_all(state, table, where=pk)
            self.assertEqual(len(listed), 1, f"unexpected list count for {table}")

        # client_ops is written only by the client_op.* ops, which keep a claim's hash and lifecycle.
        covered.add("client_ops")
        op_row = {"scope": "inbound", "op_id": "c_op_1", "status": "done", "created_at": now}
        with self.assertRaises(client.Refused) as generic_err:
            state_adapter.call(state, "table.upsert", {"table": "client_ops", "row": op_row})
        self.assertEqual(generic_err.exception.code, "bad_request")
        state_adapter.call(state, "client_op.put", {"scope": "web_op", "op_id": "c_op_1", "result_json": "{}"})
        fetched = state_adapter.call(state, "table.get", {"table": "client_ops", "key": {"scope": "web_op", "op_id": "c_op_1"}})
        self.assertEqual(fetched["row"]["status"], "done")

        # channel_bindings uses dedicated upsert/delete RPC + partial unique index.
        state_adapter.upsert_channel_binding(
            state,
            {
                "channel_id": "feishu",
                "binding_kind": "browse_card",
                "entity_type": "record",
                "entity_id": "om_browse_1",
                "chat_id": "oc_p1",
                "message_id": "om_browse_1",
                "extra_json": '{"card_id":"c_1"}',
                "created_at": now,
                "updated_at": now,
            },
        )
        cb_rows = state_adapter.query_channel_bindings(state, {"binding_kind": "browse_card", "entity_id": "om_browse_1"})
        self.assertEqual(len(cb_rows), 1)
        state_adapter.delete_channel_bindings(state, {"binding_kind": "browse_card", "entity_id": "om_browse_1"})
        self.assertEqual(state_adapter.query_channel_bindings(state, {"binding_kind": "browse_card", "entity_id": "om_browse_1"}), [])

        # changes log has recorded the non-quiet mutations above.
        chg_count = int(state_adapter.call(state, "table.count", {"table": "changes"})["count"])
        self.assertGreater(chg_count, 0)
        self.assertEqual(covered, set(ops.TABLE_SPECS.keys()))


class HighSensitivityEntityParityTest(DualModeCase):
    def test_turns_slim_housekeep_paused_question_and_queued_unlink_parity(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                key = "job_msg_1"
                write_job(
                    state,
                    key,
                    topic_id="t_turn_1",
                    chat_id="oc_turn_1",
                    job_id=7,
                    status="queued",
                    message_id="om_turn_1",
                    paused_question={},
                    stdout_tail="hello " * 100,
                )
                # Write queued/<key>.json envelope beside jobs/<key>.json and verify unlink never drops the turn row.
                queued_path = state / "queued" / f"{key}.json"
                write_json(queued_path, {"envelope": "v1", "message_id": "om_turn_1"})
                self.assertEqual(read_json(queued_path)["envelope"], "v1")
                # Updating jobs/<key>.json while status == 'queued' preserves queued/<key>.json envelope.
                jobs.upsert_job_record(state, key, status="queued", note="still_queued")
                self.assertEqual(read_json(queued_path)["envelope"], "v1")
                # Unlinking queued/<key>.json strips envelope only; jobs/<key>.json must stay intact.
                state_router.unlink(queued_path)
                self.assertFalse(state_router.exists(queued_path))
                after_unlink = jobs.find_job_record(state, key)
                self.assertIsNotNone(after_unlink)
                self.assertEqual(after_unlink["job_id"], 7)

                # paused_question distinguishes {} vs None cleanly.
                self.assertEqual(after_unlink["paused_question"], {})
                jobs.upsert_job_record(state, key, paused_question=None, status="done", ended_at=time.time())
                done_rec = jobs.find_job_record(state, key)
                self.assertIsNone(done_rec.get("paused_question"))

                # slim_finished_job_record & housekeep_job_record preserve updated_at in DB mode.
                if mode == "db":
                    before_row = state_adapter.call(state, "table.get", {"table": "turns", "key": {"job_key": key}})["row"]
                    time.sleep(0.02)
                    jobs.slim_finished_job_record(state, key)
                    after_slim = state_adapter.call(state, "table.get", {"table": "turns", "key": {"job_key": key}})["row"]
                    self.assertEqual(after_slim["updated_at"], before_row["updated_at"])
                    jobs.housekeep_job_record(state, key, housekept=True)
                    after_hk = state_adapter.call(state, "table.get", {"table": "turns", "key": {"job_key": key}})["row"]
                    self.assertEqual(after_hk["updated_at"], before_row["updated_at"])

    def test_verified_results_byte_verbatim_roundtrip_and_delivery_authorization(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                workdir = state.parent / "abs_workdir_sample"
                workdir.mkdir(exist_ok=True)
                key = jobs.job_key("om_vr_1", 12)
                write_job(state, key, topic_id="t_vr_1", chat_id="oc_vr_1", job_id=12, status="running", message_id="om_vr_1")
                ctx = SimpleNamespace(state_dir=state, workdir=workdir, topic_id="t_vr_1")
                run_uuid = str(uuid.uuid4())
                job = SimpleNamespace(
                    job_id=12,
                    message_id="om_vr_1",
                    chat_id="oc_vr_1",
                    topic_id="t_vr_1",
                    bridge_run_id=run_uuid,
                    verified_reply=None,
                    verified_result_key=None,
                )
                reply = VerifiedRootReply(
                    backend="codex",
                    run_id=run_uuid,
                    session_id="sess_vr_1",
                    boundary=("turn_end",),
                    message_ids=("om_reply_1",),
                    text="已核对完毕的真实回复",
                    generation=1,
                )
                saved_results.observe_verified_reply(ctx, job, "codex", reply)
                saved_key = job.verified_result_key
                self.assertEqual(len(saved_key), 64)
                outcome = ExecutionOutcome(
                    status="completed",
                    identity_confirmed=True,
                    cleanup_confirmed=True,
                    protection_confirmed=True,
                    reply_fingerprint=reply.fingerprint,
                )
                authorized = saved_results.authorize_verified_reply(ctx, job, "codex", reply, outcome)
                self.assertTrue(authorized)
                loaded = saved_results.load_authorized_reply(ctx, jobs.find_job_record(state, key), "codex", "oc_vr_1")
                self.assertEqual(loaded[0].text, "已核对完毕的真实回复")
                if mode == "db":
                    self.assertFalse((state / "verified-results" / ".locks").exists())
                    raw_row = state_adapter.read_verified_result(state, "result", saved_key)
                    self.assertIsNotNone(raw_row)
                    self.assertEqual(json.loads(raw_row)["scope"]["workdir"], str(workdir.resolve()))

    def test_questions_checkpoints_request_id_type_and_provenance_four_files(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                with mock.patch.dict(os.environ, {projects.ENV: "1"}):
                    chat = "oc_prov_dual"
                    pid = "projprov0001"
                    lead = projects.lead_topic_id(chat, pid)
                    projects.create(
                        state,
                        projects.new_record(chat_id=chat, name="双模式验收", goal="核验", project_id=pid, now=time.time()),
                    )
                    write_topic(
                        state,
                        topic_id=lead,
                        chat_id=chat,
                        harness_id="claude",
                        project=projects.project_field(pid, projects.LEAD),
                    )
                    member = "prov_member_" + "d" * 20
                    write_topic(
                        state,
                        topic_id=member,
                        chat_id=chat,
                        harness_id="claude",
                        topic_number=2987,
                        custom_title="出处守卫回归",
                        root_id="om_root_2987",
                        thread_id="omt_2987",
                        project=projects.project_field(pid, projects.MEMBER),
                    )
                    projects.update(state, pid, lambda data: data.setdefault("threads", []).append(member))
                    write_json(
                        state / "topic-links.json",
                        {member: {"messages": {"om_root_2987": {"thread_id": "omt_2987", "position": "1", "at": time.time()}}}},
                    )
                    if mode == "db":
                        self.assertFalse((state / "topics" / member / "topic.json").exists())

                    # Verify int vs str request_id type fidelity and provenance fields via questions + checkpoints.
                    for tok, req_id in (("tok_int_1", 1042), ("tok_str_1", "1042")):
                        rec = {
                            "token": tok,
                            "topic_id": lead,
                            "chat_id": chat,
                            "job_id": 5,
                            "job_key": f"jk_{tok}",
                            "question_message_id": f"om_q_{tok}",
                            "request_id": req_id,
                            "origin": "project_ask",
                            "at_top": True,
                            "status": "pending",
                            "blocking": True,
                            "created_at": time.time(),
                            "summary": "汇总来源话题结论后请拍板发布方案。",
                            "source_topics": [member],
                            "auto_linked": True,
                            "source_topics_auto": [member],
                            "questions": [
                                {
                                    "id": "q1",
                                    "header": "策略",
                                    "question": "先灰度还是全量？",
                                    "kind": "decision",
                                    "background": "压测延迟显著下降。",
                                    "evidence": "核心测试全绿",
                                    "cost": "全量风险更大",
                                    "options": [{"label": "先灰度（推荐）"}, {"label": "全量"}],
                                }
                            ],
                        }
                        write_json(state / "questions" / f"{tok}.json", rec)
                    q_store = store.directory_store(state / "questions")
                    self.assertEqual(len(q_store.query()), 2)
                    got_int = read_json(state / "questions" / "tok_int_1.json")
                    got_str = read_json(state / "questions" / "tok_str_1.json")
                    self.assertIs(type(got_int["request_id"]), int)
                    self.assertEqual(got_int["request_id"], 1042)
                    self.assertIs(type(got_str["request_id"]), str)
                    self.assertEqual(got_str["request_id"], "1042")
                    self.assertEqual(got_int["summary"], "汇总来源话题结论后请拍板发布方案。")
                    self.assertEqual(got_int["source_topics"], [member])
                    self.assertTrue(got_int["auto_linked"])
                    self.assertEqual(got_int["source_topics_auto"], [member])

                    # Checkpoint persistence round-trip.
                    cp_path = jobs.checkpoint_file(state, "jk_tok_int_1")
                    write_json(
                        cp_path,
                        {
                            "phase": "验证",
                            "next_step": "等待拍板",
                            "requires_user": True,
                            "summary": got_int["summary"],
                            "source_topics": [member],
                        },
                    )
                    self.assertEqual(checkpoint.read_checkpoint(cp_path)["source_topics"], [member])

                    # Provenance readers work identically with zero disk topic.json in DB mode.
                    paired = web_pairing.question(got_int, lead, 1, project=pid, number=0, records=(), state=state)
                    self.assertEqual(paired["source_topic_key"], member)
                    self.assertEqual(paired["source_topics"][0]["number"], 2987)
                    ctx = SimpleNamespace(state_dir=state, profile=None)
                    with mock.patch("covey.core.web_sync.page_url", return_value="https://web.example.com"):
                        view = question_display.owner_view(ctx, got_int)
                        card = question_display.standalone_card(ctx, got_int)
                    self.assertEqual(len(view[question_cards.SOURCE_LINKS]), 1)
                    self.assertIn("omt_2987", view[question_cards.SOURCE_LINKS][0]["thread_url"])
                    self.assertIn("body", card)
                    self.assertTrue(any(p.parent.name == member for p in topics.topic_files(state)))
                    self.assertEqual(butler_topics.numbered_topic(state, chat, 2987), member)

    def test_cocreation_branch_purge_and_pending_context_parity(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                origin = "origin_" + "a" * 20
                branch_tid = "branch_" + "b" * 20
                other_tid = "other_" + "c" * 20
                write_topic(state, topic_id=origin, chat_id="oc_br", harness_id="claude", topic_number=101, custom_title="主话题")
                write_topic(
                    state,
                    topic_id=branch_tid,
                    chat_id="oc_br",
                    harness_id="claude",
                    topic_number=102,
                    custom_title="共创分支",
                    branch={
                        "origin_topic_id": origin,
                        "origin_topic_number": 101,
                        "origin_title": "主话题",
                        "origin_turn_key": "jk_origin_1",
                        "state": "exploring",
                        "created_at": 1700000000.0,
                        "merged_at": 0.0,
                    },
                )
                write_topic(state, topic_id=other_tid, chat_id="oc_br", harness_id="claude", topic_number=103, custom_title="别的话题")

                # Verify all 7 branch keys round-trip cleanly.
                loaded_branch = topics.load_topic(state, branch_tid)
                self.assertEqual(loaded_branch["branch"]["origin_topic_id"], origin)
                self.assertEqual(loaded_branch["branch"]["state"], "exploring")

                # Pending branch context add / list / consume without disk lock in DB mode.
                added = branch_context.add_pending(
                    state,
                    origin,
                    kind="merge",
                    source_key=branch_tid,
                    source_number=102,
                    source_title="共创分支",
                    text="分支得出的核心结论",
                )
                self.assertTrue(added["id"])
                pending_rows = branch_context.list_pending(state, origin)
                self.assertEqual(len(pending_rows), 1)
                self.assertEqual(pending_rows[0]["text"], "分支得出的核心结论")
                consumed = branch_context.consume_pending(state, origin, [added["id"]])
                self.assertEqual(consumed, 1)
                self.assertEqual(branch_context.list_pending(state, origin), [])

                # web_sync._purge_discarded_topic removes ONLY discarded topic's question cache in DB mode with no questions/ dir.
                write_json(state / "questions" / "tok_br.json", {"token": "tok_br", "topic_id": branch_tid, "status": "pending", "created_at": time.time()})
                write_json(state / "questions" / "tok_ot.json", {"token": "tok_ot", "topic_id": other_tid, "status": "pending", "created_at": time.time()})
                if mode == "db":
                    self.assertFalse((state / "questions").exists())
                shared = SimpleNamespace(
                    lock=threading.Lock(),
                    prints={branch_tid: ("fp1", []), other_tid: ("fp2", [])},
                    hot_prints={},
                    pushed_topics={("topic", branch_tid), ("topic", other_tid)},
                    pass_seen={("topic", branch_tid), ("topic", other_tid)},
                    dirty={branch_tid},
                    settled_turns={branch_tid: 1},
                    history={branch_tid: []},
                    labels={branch_tid: "T102"},
                    later={branch_tid: 0.0},
                    record_stats_cache={branch_tid: {}},
                    job_seqs={branch_tid: 1},
                )
                sync_stub = SimpleNamespace(
                    env=SimpleNamespace(state_dir=state),
                    shared=shared,
                    client=mock.MagicMock(),
                    backlog_lock=threading.Lock(),
                    topic_items={branch_tid: [], other_tid: []},
                    sent={
                        ("topic", branch_tid): "h1",
                        ("topic", other_tid): "h2",
                        ("question", "tok_br"): "q1",
                        ("question", "tok_ot"): "q2",
                    },
                    sent_ver={},
                    sent_ver_at={},
                    whose_ver={},
                    whose_ver_at={},
                    backlog={},
                    sent_changed=False,
                    clock=None,
                    runtime=SimpleNamespace(log=lambda _msg: None),
                    why=lambda exc: str(exc),
                )
                app_web_sync.WebSync._purge_discarded_topic(sync_stub, branch_tid)
                self.assertNotIn(("question", "tok_br"), sync_stub.sent)
                self.assertIn(("question", "tok_ot"), sync_stub.sent)
                self.assertNotIn(("topic", branch_tid), sync_stub.sent)
                self.assertIn(("topic", other_tid), sync_stub.sent)

    def test_topic_desk_seen_monotonic_and_pins_parity(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                tid = "desk_t_" + "e" * 20
                write_topic(state, topic_id=tid, chat_id="oc_desk", harness_id="claude", topic_number=301)

                # desk_state open -> mark_unseen -> record_reads clears unseen atomically & monotonically.
                now = time.time()
                desk_state.mark_unseen(state, tid, seen_now=now - 100.0, job_id=5, now=now)
                entry1 = desk_state.read_entry(state, tid)
                self.assertIsNotNone(entry1)
                self.assertIsNotNone(entry1.unseen_mark)
                self.assertAlmostEqual(entry1.unseen_mark.at, now, places=2)
                topic_seen.record_reads(state, {tid: now + 200.0}, now=now + 200.0)
                self.assertEqual(topic_seen.read_seen(state).get(tid), now + 200.0)
                # Older seen_at never moves backwards.
                topic_seen.record_reads(state, {tid: now - 50.0}, now=now + 210.0)
                self.assertEqual(topic_seen.read_seen(state).get(tid), now + 200.0)
                entry2 = desk_state.read_entry(state, tid)
                self.assertIsNotNone(entry2)
                self.assertIsNone(entry2.unseen_mark)
                self.assertGreaterEqual(entry2.unseen_cleared_at, now + 200.0)
                # Raw desk-state.json document preserves exact schema_version and desk_state field.
                raw_desk = read_object(desk_state.path(state))
                self.assertEqual(raw_desk.get("schema_version"), 1)
                self.assertIn("desk_state", raw_desk["topics"][tid])

                # Multi-chat topic_pins round-trip.
                write_topic(state, topic_id=tid + "_b", chat_id="oc_chat_b", harness_id="claude", topic_number=302)
                topic_pins.set_pin(state, "oc_desk", tid, True, at=500.0, now=500.0)
                topic_pins.set_pin(state, "oc_chat_b", tid + "_b", True, at=600.0, now=600.0)
                self.assertEqual(topic_pins.read(state, "oc_desk"), {tid: 500.0})
                self.assertEqual(topic_pins.read(state, "oc_chat_b"), {tid + "_b": 600.0})
                topic_pins.set_pin(state, "oc_desk", tid, False, now=650.0)
                self.assertEqual(topic_pins.read(state, "oc_desk"), {})
                self.assertEqual(topic_pins.read(state, "oc_chat_b"), {tid + "_b": 600.0})


class ProjectsMemoriesAndBoundariesTest(DualModeCase):
    def test_projects_stamp_false_style_rows_and_memory_tombstones_undo(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                pid = "projmem00001"
                projects.create(
                    state,
                    projects.new_record(chat_id="oc_pm", name="记忆验收", goal="双模式", project_id=pid, now=1000.0),
                )
                # projects.update(..., stamp=False) must NOT bump updated_at or revision.
                before = projects.read_record(state, pid)
                projects.update(state, pid, lambda d: d.__setitem__("last_ping", 1234.0), stamp=False)
                after = projects.read_record(state, pid)
                self.assertEqual(after.get("updated_at"), before.get("updated_at"))
                self.assertEqual(after.get("last_ping"), 1234.0)
                if mode == "db":
                    row = state_adapter.call(state, "table.get", {"table": "projects", "key": {"project_id": pid}})["row"]
                    self.assertEqual(row["revision"], 1)

                # project_lead inbox receipt round-trip via project_items.
                receipt = project_lead.add_receipt(state, pid, "thread_end", "子话题完成", thread="t_sub_1")
                self.assertTrue(receipt["id"])
                self.assertTrue(state_router.exists(project_lead.inbox_dir(state, pid) / f"{receipt['id']}.json"))

                # project_memory: kind=='style' lives in projects.config_json['style_rows']; non-style in memories.
                project_memory.add(state, pid, "回复用大白话", kind="style", source="owner", now=1100.0)
                project_memory.add(state, pid, "默认主干为 main", kind="fact", source="lead", now=1101.0)
                loaded = read_object(project_memory.memory_path(state, pid))
                kinds = {e["kind"]: e["text"] for e in loaded.get("entries") or []}
                self.assertEqual(kinds.get("style"), "回复用大白话")
                self.assertEqual(kinds.get("fact"), "默认主干为 main")
                if mode == "db":
                    self.assertEqual(len(state_adapter.read_project_style_rows(state, pid)), 1)

                # memstore global/project/topic/decision + retired short-code tombstone + undo.
                tid = "mem_topic_" + "f" * 20
                write_topic(state, topic_id=tid, chat_id="oc_pm", harness_id="claude", topic_number=401)
                entry_g = memstore.add(
                    state,
                    scope="global",
                    owner_key="",
                    kind="rule",
                    text="上线前必须先看当前状态",
                    who="owner",
                    now=1200.0,
                )
                code = entry_g.code
                self.assertTrue(code)
                memstore.add_decision(
                    state,
                    scope="topic",
                    owner_key=tid,
                    question="先跑哪套检查？",
                    answer="先跑核心门禁",
                    text="先跑核心门禁",
                    who="owner",
                    now=1210.0,
                )
                archived = memstore.archive(state, code, who="owner", now=1220.0)
                self.assertEqual(archived.status, "archived")
                if mode == "db":
                    # Retired short code stays registered in memory_codes and disk .rev / topics.json are absent.
                    code_row = state_adapter.call(state, "table.get", {"table": "memory_codes", "key": {"short_code": code}})["row"]
                    self.assertIsNotNone(code_row)
                    self.assertFalse((state / "memory" / ".rev").exists())
                    self.assertFalse((state / "memory" / "topics.json").exists())
                log_rows = memstore.log_read(state)
                undo_token = next((r.get("undo_token") for r in log_rows if r.get("undo_token")), "")
                self.assertTrue(undo_token)
                undone = memstore.undo(state, undo_token, who="owner", now=1230.0)
                self.assertTrue(undone)

    def test_decision_a_proxy_disk_boundary_and_three_identity_offline_mirrors(self):
        state = self.make_env("db")

        # proxy/batches, proxy/resend, proxy/panels enter DB (workflows) with zero disk files.
        batch_path = state / proxy.PROXY_DIR / "batches" / "b_001.json"
        resend_path = state / proxy.PROXY_DIR / "resend" / "b_001.json"
        panel_path = state / proxy.PROXY_DIR / "panels" / "p_001.json"
        write_json(batch_path, {"id": "b_001", "status": "queued", "contact": "c1"})
        write_json(resend_path, {"batch_id": "b_001", "card_id": "c_r1"})
        write_json(panel_path, {"token": "p_001", "status": "open"})
        self.assertEqual(read_json(batch_path)["status"], "queued")
        self.assertEqual(read_json(resend_path)["card_id"], "c_r1")
        self.assertEqual(read_json(panel_path)["token"], "p_001")
        self.assertFalse(batch_path.exists())
        self.assertFalse(resend_path.exists())
        self.assertFalse(panel_path.exists())

        # proxy/settings.json, proxy/contacts/*.json, proxy/reply-checks.json stay STRICTLY on disk.
        settings_path = state / "proxy" / "settings.json"
        contact_path = state / "proxy" / "contacts" / "c_hash.json"
        checks_path = state / "proxy" / "reply-checks.json"
        write_json(settings_path, {"enabled": True, "user_profile": "me"})
        write_json(contact_path, {"kind": "p2p", "target": "ou_contact", "name": "同事甲"})
        write_json(checks_path, {"checked": 3})
        self.assertTrue(settings_path.is_file())
        self.assertTrue(contact_path.is_file())
        self.assertTrue(checks_path.is_file())
        self.assertIsNone(state_router.route_path(settings_path))
        self.assertIsNone(state_router.route_path(contact_path))
        self.assertIsNone(state_router.route_path(checks_path))

        # Only the 3 identity singletons maintain an offline read-only disk mirror for down_notice.py.
        for name, payload in (
            ("bot-identity.json", {"open_id": "ou_bot_1", "name": "Covey"}),
            ("owner-identity.json", {"open_id": "ou_owner_1", "name": "主人"}),
            ("owner-chat.json", {"chat_id": "oc_owner_1"}),
        ):
            target = state / name
            write_json(target, payload)
            self.assertEqual(read_json(target), payload)
            self.assertTrue(target.is_file(), f"offline mirror missing for {name}")
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), payload)

        # Non-mirror kv settings and disk-only files (group-gate-log.jsonl, library files) obey boundaries.
        other_kv = state / "main-thread.json"
        write_json(other_kv, {"enabled": True})
        self.assertEqual(read_json(other_kv), {"enabled": True})
        self.assertFalse(other_kv.exists())
        self.assertIsNone(state_router.route_path(state / "group-gate-log.jsonl"))
        self.assertIsNone(state_router.route_path(state / "nodes" / "tls" / "ca.pem"))
        self.assertIsNone(state_router.route_path(state / "projects" / "p1" / "library" / "pic.png"))

    def test_four_m1_p4_cross_cli_stores_dual_mode_parity(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)
                sample_repo = state.parent / "demo_repo"
                sample_repo.mkdir(exist_ok=True)

                # 1. repomap: DB stores repos.json while repos.md stays rendered on disk; no .lock file in DB mode.
                repomap.update(state, lambda _rs: [repomap.Repo(name="demo", path=str(sample_repo), note="演示仓库")])
                repomap.render(state)
                got_repos = repomap.read(state)
                self.assertEqual(len(got_repos), 1)
                self.assertEqual(got_repos[0].name, "demo")
                self.assertTrue((state / "repos.md").is_file())
                if mode == "db":
                    self.assertFalse((state / "repos.json").exists())
                    self.assertFalse((state / "repos.json.lock").exists())

                # 2. daily_briefing: config + briefing parse + cooldown round-trip.
                cfg_path = daily_briefing.folder(state) / "config.json"
                write_json(cfg_path, {"chat_id": "oc_brief", "project_id": "p_brief", "send_at": "10:00"})
                cfg = daily_briefing.config(state)
                self.assertIsNotNone(cfg)
                self.assertEqual(cfg.chat_id, "oc_brief")
                now = time.time()
                feat = daily_briefing.Feature(key="feat_alpha", title="优化首屏", why="提速", plan_url="")
                daily_briefing.cool_down(
                    state,
                    [(feat, daily_briefing.SKIPPED)],
                    briefing_id="2026-12-21",
                    now=now,
                    days=14,
                )
                cooled = daily_briefing.cooling(state, now + 60)
                self.assertTrue(cooled.holds(feat))

                # 3. first_import: batch records + card record round-trip.
                batch_doc = {"id": "imp-20261221-000001", "status": first_import.DONE, "at": now}
                write_json(first_import.folder(state) / "imp-20261221-000001.json", batch_doc)
                self.assertEqual([b["id"] for b in first_import.batches(state)], ["imp-20261221-000001"])
                first_import.update_card(state, lambda rec: {**rec, "status": "open", "message_id": "om_imp_1"})
                self.assertEqual(first_import.read_card(state).get("message_id"), "om_imp_1")

                # 4. workspaces: load_config + add_workspace round-trip.
                ws_cfg = workspaces.load_config(state, sample_repo)
                self.assertIn("workspaces", ws_cfg)
                ws_extra = state.parent / "extra_ws"
                ws_extra.mkdir(exist_ok=True)
                added_name, created = workspaces.add_workspace(state, sample_repo, str(ws_extra))
                self.assertTrue(created)
                self.assertEqual(added_name, "extra_ws")
                self.assertIn("extra_ws", workspaces.load_config(state, sample_repo)["workspaces"])

    def test_feishu_backends_inbound_web_sync_ledger_and_job_archive_parity(self):
        for mode in ("file", "db"):
            with self.subTest(mode=mode):
                state = self.make_env(mode)

                # feishu/transport write_durable_json + receipt / tried check.
                prev_receipts = transport.configure_receipts(state)
                self.addCleanup(transport.configure_receipts, prev_receipts)
                with transport.receipt(["im", "+messages-send"], "rcpt_001") as (receipt_path, saved):
                    self.assertIsNotNone(receipt_path)
                    write_durable_json(receipt_path, {**saved, "delivered": True, "message_id": "om_sent_1"})
                self.assertTrue(transport.tried("rcpt_001"))
                with transport.receipt(["im", "+messages-send"], "rcpt_001") as (receipt_path2, saved2):
                    self.assertIsNotNone(receipt_path2)
                    self.assertTrue(saved2.get("delivered"))
                    self.assertEqual(saved2.get("message_id"), "om_sent_1")

                # core/inbound_ledger bare sha256 marker claim / finish / release / recent.
                c1 = inbound_ledger.claim_in_flight(state, "om_in_1", {"chat_id": "oc_in"})
                self.assertEqual(c1.state, inbound_ledger.CLAIM_CLAIMED)
                c2 = inbound_ledger.claim_in_flight(state, "om_in_1", {"chat_id": "oc_in"})
                self.assertEqual(c2.state, inbound_ledger.CLAIM_IN_FLIGHT)
                inbound_ledger.finish_claim(state, "om_in_1")
                self.assertEqual(inbound_ledger.claim_in_flight(state, "om_in_1").state, inbound_ledger.CLAIM_COMPLETED)
                self.assertTrue(any(r.get("message_id") == "om_in_1" for r in inbound_ledger.recent(state)))
                c3 = inbound_ledger.claim_in_flight(state, "om_in_2", {"chat_id": "oc_in"})
                self.assertEqual(c3.state, inbound_ledger.CLAIM_CLAIMED)
                self.assertTrue(inbound_ledger.release_if_uncommitted(state, "om_in_2"))
                self.assertEqual(inbound_ledger.claim_in_flight(state, "om_in_2").state, inbound_ledger.CLAIM_CLAIMED)

                # core/web_sync Ledger take / finish / get / after.
                ledger = core_web_sync.Ledger(state, "https://web.example.com")
                self.assertIsNone(ledger.get("wop_1"))
                ledger.take("wop_1", 1)
                self.assertEqual(ledger.get("wop_1")["state"], "received")
                ledger.finish("wop_1", "done", "ok", {"ok": True})
                self.assertEqual(ledger.get("wop_1")["state"], "done")
                ledger.acked(["wop_1"])
                self.assertEqual(ledger.after(), 1)

                # backends/agy/accounts Records.turn + recent_use + topic_counts without disk sessions.json.
                now = time.time()
                records = agy_accounts.Records(state)
                records.turn({"account": "acc_alpha", "group": "gemini", "topic_id": "t_agy_1", "at": now})
                used = agy_accounts.recent_use(state, now=now + 10)
                self.assertIn("acc_alpha", used.get("gemini", set()))
                counts = agy_accounts.topic_counts(state, now=now + 10)
                self.assertIsInstance(counts, dict)
                if mode == "db":
                    self.assertFalse((state / "agy-accounts" / "turns.jsonl").exists())

                # core/job_archive archive_one + locate + archived_count + read_archived.
                arch_key = "arch_job_1"
                write_job(
                    state,
                    arch_key,
                    topic_id="t_arch_1",
                    chat_id="oc_arch",
                    job_id=21,
                    status="done",
                    message_id="om_arch_1",
                    ended_at=now - 3600,
                )
                moved = job_archive.archive_one(state, f"{arch_key}.json", "2026-11", lambda _rec: True)
                self.assertTrue(moved)
                self.assertFalse(state_router.exists(jobs.job_path(state, arch_key)))
                self.assertIsNotNone(jobs.find_job_record(state, arch_key))
                found_path = job_archive.locate(state, f"{arch_key}.json")
                self.assertIsNotNone(found_path)
                self.assertEqual(job_archive.read_archived(jobs.job_path(state, arch_key))["job_id"], 21)
                self.assertEqual(job_archive.archived_count(state), 1)
                self.assertIn("t_arch_1", job_archive.archived_topic_ids(state))
