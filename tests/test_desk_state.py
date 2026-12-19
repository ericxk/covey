"""Unit tests for core/desk_state.py, topic_seen strict read_for_write, and ArchiveJobs revisit/bg keep-alive."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.core import bg, desk_state, projects, revisits, topic_seen, topics
from covey.core.state import Unreadable, write_json

DAY = 86400.0
T0 = 1_766_000_000.0


def _write_topic(state: Path, topic_id: str, chat: str = "oc_owner", **extra) -> None:
    payload = {"topic_id": topic_id, "chat_id": chat, "root_id": f"om_{topic_id}", "number": 1, **extra}
    write_json(topics.topic_file(state, topic_id), payload, ensure_ascii=False, indent=2)


class DeskStateCoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_auto_settle_after_3_days_when_read_and_idle(self):
        tid = "a" * 32
        entry = desk_state.set_initial(self.state, tid, desk_state=desk_state.STATE_OPEN, now=T0)
        signals = desk_state.DeskSignals(last_ended_at=T0, seen_at=T0)
        before = desk_state.effective_desk(entry, signals, now=T0 + 3 * DAY - 1)
        self.assertEqual(before.state, desk_state.STATE_OPEN)
        self.assertIsNone(before.closed_at)

        settled1 = desk_state.effective_desk(entry, signals, now=T0 + 3 * DAY)
        settled2 = desk_state.effective_desk(entry, signals, now=T0 + 5 * DAY)
        self.assertEqual(settled1.state, desk_state.STATE_CLOSED)
        self.assertEqual(settled1.closed_by, desk_state.CLOSED_BY_AUTO)
        self.assertEqual(settled1.closed_at, T0 + 3 * DAY)
        # Deterministic closed_at prevents cache churn after crossing the 3-day threshold.
        self.assertEqual(settled1, settled2)

    def test_reading_4_day_old_result_does_not_evaporate_immediately(self):
        tid = "b" * 32
        entry = desk_state.set_initial(self.state, tid, desk_state=desk_state.STATE_OPEN, now=T0)
        day5 = T0 + 4 * DAY
        signals = desk_state.DeskSignals(last_ended_at=T0, seen_at=day5)
        self.assertEqual(desk_state.effective_desk(entry, signals, now=day5).state, desk_state.STATE_OPEN)
        self.assertEqual(desk_state.effective_desk(entry, signals, now=day5 + 3 * DAY - 1).state, desk_state.STATE_OPEN)
        settled = desk_state.effective_desk(entry, signals, now=day5 + 3 * DAY)
        self.assertEqual(settled.state, desk_state.STATE_CLOSED)
        self.assertEqual(settled.closed_by, desk_state.CLOSED_BY_AUTO)
        self.assertEqual(settled.closed_at, day5 + 3 * DAY)

    def test_auto_settle_exemptions(self):
        tid = "c" * 32
        entry = desk_state.set_initial(self.state, tid, desk_state=desk_state.STATE_OPEN, now=T0)
        later = T0 + 10 * DAY
        base = dict(last_ended_at=T0, seen_at=T0)
        for field in ("pinned", "unseen", "running", "waiting_non_idle", "stopped_unignored", "has_revisit", "has_bg"):
            sig = desk_state.DeskSignals(**base, **{field: True})
            view = desk_state.effective_desk(entry, sig, now=later)
            self.assertEqual(view.state, desk_state.STATE_OPEN, f"{field} must exempt from 3-day auto settle")
        # Dropping the exemption settles immediately when idle > 3 days.
        settled = desk_state.effective_desk(entry, desk_state.DeskSignals(**base), now=later)
        self.assertEqual(settled.state, desk_state.STATE_CLOSED)
        self.assertEqual(settled.closed_by, desk_state.CLOSED_BY_AUTO)

        # Active revisit & active bg helpers recognize pending/fired revisits and running/ended-unseen bg commands.
        revisits.change(
            self.state,
            tid,
            lambda _: revisits.armed(tid, "oc_owner", {"minutes": 5 * 24 * 60, "look": "check"}, by="j1", round_=1, now=T0),
        )
        self.assertTrue(desk_state.has_active_revisit(self.state, tid))
        self.assertIn(tid, desk_state.active_revisit_topics(self.state))

        bg_item = bg.BgCommand(
            id="bg-abcdef12",
            kind=bg.KIND_MANAGED,
            label="train",
            command=("echo", "ok"),
            command_text="echo ok",
            cwd="/tmp",
            log_path="/tmp/out.log",
            task_dir="/tmp/run",
            pid=12345,
            start_ticks="999",
            boot_id="boot-1",
            pgid=12345,
            started_at=T0,
            state=bg.STATE_EXITED,
            rc=0,
            ended_at=T0 + 60,
            end_reason=bg.END_OK,
            seen=False,
            stopped=False,
        )
        bg.change_topic_record(
            self.state,
            tid,
            lambda _: bg.TopicBgRecord(topic_id=tid, chat_id="oc_owner", items=(bg_item,), updated_at=T0),
        )
        self.assertTrue(desk_state.has_active_bg(self.state, tid))
        self.assertIn(tid, desk_state.active_bg_topics(self.state))

    def test_manual_close_and_reopen_events(self):
        tid = "d" * 32
        desk_state.set_initial(self.state, tid, desk_state=desk_state.STATE_OPEN, now=T0)
        closed, changed = desk_state.set_desk(self.state, tid, desk_state.STATE_CLOSED, now=T0 + 10)
        self.assertTrue(changed)
        self.assertEqual(closed.desk_state, desk_state.STATE_CLOSED)
        self.assertEqual(closed.closed_at, T0 + 10)
        # Idempotent close.
        _, changed_again = desk_state.set_desk(self.state, tid, desk_state.STATE_CLOSED, now=T0 + 20)
        self.assertFalse(changed_again)

        view = desk_state.effective_desk(closed, desk_state.DeskSignals(last_ended_at=T0, seen_at=T0, pinned=True), now=T0 + 30)
        self.assertEqual(view.state, desk_state.STATE_CLOSED)
        self.assertEqual(view.closed_by, desk_state.CLOSED_BY_OWNER)

        self.assertTrue(desk_state.reopen(self.state, tid, now=T0 + 40))
        reopened = desk_state.read_entry(self.state, tid)
        self.assertIsNotNone(reopened)
        self.assertEqual(reopened.desk_state, desk_state.STATE_OPEN)
        self.assertIsNone(reopened.closed_at)
        self.assertEqual(reopened.reopened_at, T0 + 40)

    def test_ephemeral_classification_and_promotion(self):
        tid_light = "e" * 32
        tid_agent = "f" * 32
        _write_topic(self.state, tid_light, origin={"kind": "main", "requested_light": True})
        _write_topic(self.state, tid_agent, answer_only=True)
        self.assertEqual(desk_state.default_desk_state(self.state, tid_light), desk_state.STATE_EPHEMERAL)
        self.assertEqual(desk_state.default_desk_state(self.state, tid_agent, user_turns=1), desk_state.STATE_EPHEMERAL)
        self.assertEqual(desk_state.default_desk_state(self.state, tid_agent, user_turns=2), desk_state.STATE_OPEN)

        # Without promote_ephemeral, reopen does not promote an ephemeral topic.
        desk_state.set_initial(self.state, tid_light, desk_state=desk_state.STATE_EPHEMERAL, now=T0)
        self.assertFalse(desk_state.reopen(self.state, tid_light, promote_ephemeral=False, now=T0 + 100))
        self.assertEqual(desk_state.read_entry(self.state, tid_light).desk_state, desk_state.STATE_EPHEMERAL)

        # With promote_ephemeral=True, it promotes to open.
        self.assertTrue(desk_state.reopen(self.state, tid_light, promote_ephemeral=True, now=T0 + 120))
        promoted = desk_state.read_entry(self.state, tid_light)
        self.assertEqual(promoted.desk_state, desk_state.STATE_OPEN)
        self.assertEqual(promoted.reopened_at, T0 + 120)

    def test_mark_unseen_decoupled_from_monotonic_topic_seen(self):
        tid = "1" * 32
        topic_seen.record_reads(self.state, {tid: T0 + 100}, now=T0 + 100)
        desk_state.set_desk(self.state, tid, desk_state.STATE_CLOSED, now=T0 + 150)

        entry = desk_state.mark_unseen(self.state, tid, seen_now=T0 + 100, job_id=7, now=T0 + 200)
        # topic-seen.json stays strictly monotonic and untouched.
        self.assertEqual(topic_seen.read_seen(self.state)[tid], T0 + 100)
        # Marking a closed topic unseen automatically reopens it.
        self.assertEqual(entry.desk_state, desk_state.STATE_OPEN)
        self.assertIsNotNone(entry.unseen_mark)
        self.assertTrue(desk_state.is_manual_unseen(tid, topic_seen.read_seen(self.state), entry))

        # Delayed Feishu read receipt with older timestamp does NOT clear manual unseen.
        topic_seen.record_reads(self.state, {tid: T0 + 150}, now=T0 + 210)
        self.assertTrue(desk_state.is_manual_unseen(tid, topic_seen.read_seen(self.state), entry))

        # Newer read receipt immediately clears effective manual unseen AND purges unseen_mark on disk (P1-5).
        topic_seen.record_reads(self.state, {tid: T0 + 300}, now=T0 + 300)
        self.assertFalse(desk_state.is_manual_unseen(tid, topic_seen.read_seen(self.state), entry))
        auto_cleared = desk_state.read_entry(self.state, tid)
        self.assertIsNone(auto_cleared.unseen_mark)
        self.assertGreaterEqual(auto_cleared.unseen_cleared_at, T0 + 300)

        # Explicit clear_unseen_mark also clears an active manual mark.
        desk_state.mark_unseen(self.state, tid, seen_now=T0 + 300, job_id=8, now=T0 + 301)
        self.assertTrue(desk_state.clear_unseen_mark(self.state, tid, now=T0 + 305))
        cleared = desk_state.read_entry(self.state, tid)
        self.assertIsNone(cleared.unseen_mark)
        self.assertEqual(cleared.unseen_cleared_at, T0 + 305)

    def test_pinned_board_old_seen_cache_does_not_swallow_mark_unseen(self):
        from covey.app.panels import pins
        from covey.core import board_read

        tid = "6" * 32
        chat = "oc_owner"
        _write_topic(self.state, tid, chat=chat)
        job_rec = {
            "job_id": 11,
            "topic_id": tid,
            "chat_id": chat,
            "status": "done",
            "card_message_id": "om_card11",
            "timings": {"backend_started": T0 - 60, "execution_finished": T0},
        }
        # Simulate pinned-topics.json holding a stale seen timestamp from >12h ago.
        old_seen = T0 + 10
        write_json(self.state / pins.RECORD, {
            "schema_version": 1,
            "chat_id": chat,
            "since": T0 - 86400,
            "keep_since": T0 - 86400,
            "stopped_since": T0 - 86400,
            "pins": [],
            "dismissed": {},
            "results": {tid: {"at": T0, "seen": old_seen}},
        })
        topic_seen.record_reads(self.state, {tid: old_seen}, now=old_seen)
        later = T0 + 24 * 3600
        desk_state.mark_unseen(self.state, tid, seen_now=old_seen, job_id=11, now=later)
        pins.clear_result_seen(self.state, chat, tid)
        board_rec = json.loads((self.state / pins.RECORD).read_text(encoding="utf-8"))
        self.assertIsNone(board_rec["results"][tid]["seen"])

        rules = board_read.rules(board_rec, chat, later, topic_seen.read_seen(self.state))
        found = board_read.groups([], [job_rec], topic_seen.read_seen(self.state), later, rules,
                                  desk=desk_state.read_all(self.state))
        self.assertIn(tid, board_read.unseen(found))

    def test_effective_custody_group_and_historical_fallback(self):
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            # Plain group topic is always owner_driven even if desk-state says delegated.
            grp = projects.new_record(chat_id="oc_owner", name="分组", mode=projects.MODE_GROUP, project_id="grp123456")
            projects.create(self.state, grp)
            tid_grp = "2" * 32
            _write_topic(self.state, tid_grp, project=projects.project_field("grp123456", projects.MEMBER))
            desk_state.set_custody(self.state, tid_grp, desk_state.CUSTODY_DELEGATED, by="lead_open", now=T0)
            self.assertEqual(desk_state.effective_custody(self.state, tid_grp), desk_state.CUSTODY_OWNER)

            # Managed project historical fallback without desk-state entry.
            proj = projects.new_record(chat_id="oc_owner", name="专项", mode=projects.MODE_PROJECT, project_id="prj123456")
            projects.create(self.state, proj)
            tid_lead_old = "3" * 32
            tid_web_old = "4" * 32
            tid_user_old = "5" * 32
            _write_topic(self.state, tid_lead_old, project=projects.project_field("prj123456", projects.MEMBER),
                         origin={"kind": "main"})
            _write_topic(self.state, tid_web_old, project=projects.project_field("prj123456", projects.MEMBER),
                         origin={"kind": "web"})
            _write_topic(self.state, tid_user_old, project=projects.project_field("prj123456", projects.MEMBER),
                         origin={"kind": "main", "message_id": "om_user1"})
            self.assertEqual(desk_state.effective_custody(self.state, tid_lead_old), desk_state.CUSTODY_DELEGATED)
            self.assertEqual(desk_state.effective_custody(self.state, tid_web_old), desk_state.CUSTODY_OWNER)
            self.assertEqual(desk_state.effective_custody(self.state, tid_user_old), desk_state.CUSTODY_OWNER)

    def test_topic_seen_and_desk_state_strict_read_for_write(self):
        seen_file = topic_seen.seen_path(self.state)
        seen_file.write_text("{corrupt json", encoding="utf-8")
        with self.assertRaises(Unreadable):
            topic_seen.record_reads(self.state, {"t1": T0}, now=T0)
        self.assertEqual(seen_file.read_text(encoding="utf-8"), "{corrupt json")

        desk_file = desk_state.path(self.state)
        desk_file.write_text("{corrupt json", encoding="utf-8")
        with self.assertRaises(Unreadable):
            desk_state.set_desk(self.state, "a" * 32, desk_state.STATE_CLOSED, now=T0)
        self.assertEqual(desk_file.read_text(encoding="utf-8"), "{corrupt json")

    def test_prune_protects_active_project_threads_and_pins(self):
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            proj = projects.new_record(chat_id="oc_owner", name="专项", mode=projects.MODE_PROJECT, project_id="prj999999")
            proj["threads"] = ["a" * 32]
            projects.create(self.state, proj)
            # Seed a tiny threshold via monkeypatch to verify pruning keeps protected entries and drops old closed ones.
            old_topics = {
                "a" * 32: {"desk_state": "closed", "closed_at": 100.0, "updated_at": 100.0},
                "b" * 32: {"desk_state": "closed", "closed_at": 100.0, "updated_at": 100.0},
                "c" * 32: {"desk_state": "open", "updated_at": 100.0},
            }
            desk_state.path(self.state).write_text(json.dumps({"schema_version": 1, "topics": old_topics}), encoding="utf-8")
            with mock.patch.object(desk_state, "PRUNE_THRESHOLD", 3):
                desk_state.set_initial(self.state, "d" * 32, desk_state=desk_state.STATE_OPEN, now=T0)
            after = desk_state.read_all(self.state)
            self.assertIn("a" * 32, after)  # Protected by active project threads.
            self.assertNotIn("b" * 32, after)  # Old closed unprotected entry pruned.
            self.assertIn("c" * 32, after)
            self.assertIn("d" * 32, after)

    def test_malformed_schema_rejected_without_wiping_other_entries(self):
        desk_file = desk_state.path(self.state)
        desk_file.write_text(json.dumps({"schema_version": 1, "topics": None}), encoding="utf-8")
        with self.assertRaises(Unreadable):
            desk_state.set_desk(self.state, "a" * 32, desk_state.STATE_CLOSED, now=T0)
        desk_file.write_text(
            json.dumps({"schema_version": 1, "topics": {"t-good": {"desk_state": "closed", "closed_at": T0}, "t-bad": "oops"}}),
            encoding="utf-8",
        )
        with self.assertRaises(Unreadable):
            desk_state.set_desk(self.state, "b" * 32, desk_state.STATE_OPEN, now=T0)
        self.assertIn("t-good", desk_file.read_text(encoding="utf-8"))

    def test_feishu_read_clears_unseen_mark_preventing_90d_ghost_resurrection(self):
        tid = "7" * 32
        desk_state.set_desk(self.state, tid, desk_state.STATE_CLOSED, now=T0 - 10)
        desk_state.mark_unseen(self.state, tid, seen_now=T0 - 20, now=T0)
        topic_seen.record_reads(self.state, {tid: T0 + 10}, now=T0 + 10)
        t91 = T0 + 91 * DAY
        topic_seen.record_reads(self.state, {"8" * 32: t91}, now=t91)
        entry = desk_state.read_entry(self.state, tid)
        self.assertIsNone(entry.unseen_mark)
        self.assertFalse(desk_state.is_manual_unseen(tid, topic_seen.read_seen(self.state), entry))

    def test_prune_aborts_when_pins_unreadable_and_batch_matches_inferred_custody(self):
        (self.state / "topic-pins.json").write_text("{corrupt", encoding="utf-8")
        old_topics = {
            f"{i:032x}": {"desk_state": "closed", "closed_at": 100.0, "updated_at": 100.0 + i * 0.01}
            for i in range(4)
        }
        desk_state.path(self.state).write_text(json.dumps({"schema_version": 1, "topics": old_topics}), encoding="utf-8")
        with mock.patch.object(desk_state, "PRUNE_THRESHOLD", 3):
            desk_state.set_desk(self.state, "f" * 32, desk_state.STATE_OPEN, now=T0)
        self.assertEqual(len(desk_state.read_all(self.state)), 5)

        t_old = "9" * 32
        desk_state.set_desk(self.state, t_old, desk_state.STATE_CLOSED, now=T0)
        changed = desk_state.set_custody_batch(
            self.state, [t_old], desk_state.CUSTODY_OWNER, by="group_downgrade",
            open_desk=True, only_if_currently=desk_state.CUSTODY_DELEGATED, now=T0 + 10,
        )
        self.assertEqual(changed, [])
        self.assertEqual(desk_state.read_entry(self.state, t_old).desk_state, desk_state.STATE_CLOSED)

    def test_legacy_multiturn_answer_only_defaults_open_and_created_at_settles(self):
        from covey.core.jobs import job_key, upsert_job_record

        t_single, t_multi = "a1" * 16, "a2" * 16
        _write_topic(self.state, t_single, answer_only=True)
        _write_topic(self.state, t_multi, answer_only=True)
        upsert_job_record(self.state, job_key("ms1", 1), job_id=1, topic_id=t_single, chat_id="oc_owner", status="done")
        upsert_job_record(self.state, job_key("mm1", 1), job_id=1, topic_id=t_multi, chat_id="oc_owner", status="done")
        upsert_job_record(self.state, job_key("mm2", 2), job_id=2, topic_id=t_multi, chat_id="oc_owner", status="done")
        self.assertEqual(desk_state.default_desk_state(self.state, t_single), desk_state.STATE_EPHEMERAL)
        self.assertEqual(desk_state.default_desk_state(self.state, t_multi), desk_state.STATE_OPEN)
        settled = desk_state.effective_desk(
            None, desk_state.DeskSignals(last_ended_at=0.0, topic_created_at=T0 - 4 * DAY), now=T0,
        )
        self.assertEqual((settled.state, settled.closed_by), (desk_state.STATE_CLOSED, desk_state.CLOSED_BY_AUTO))

    def test_quiet_skip_turn_never_reopens_closed_or_promotes_ephemeral(self):
        from types import SimpleNamespace
        from covey.app.butler import butler_relay
        from covey.core.jobs import job_key, upsert_job_record

        t_closed = "b1" * 16
        _write_topic(self.state, t_closed, chat="oc_owner")
        desk_state.set_desk(self.state, t_closed, desk_state.STATE_CLOSED, now=T0 - 10)
        upsert_job_record(
            self.state, job_key("om_qs", 1), job_id=1, topic_id=t_closed, chat_id="oc_owner",
            message_id="om_qs", status="done", quiet_skip=True,
        )
        gw = SimpleNamespace(
            runtime=SimpleNamespace(log=lambda _: None, access=SimpleNamespace(owner_space=lambda: "oc_owner")),
        )
        ctx = SimpleNamespace(state_dir=self.state)
        job = SimpleNamespace(job_id=1, message_id="om_qs", topic_id=t_closed, chat_id="oc_owner")
        butler_relay.after_runner(gw, job, ctx)
        self.assertEqual(desk_state.read_entry(self.state, t_closed).desk_state, desk_state.STATE_CLOSED)

        t_eph = "b2" * 16
        _write_topic(self.state, t_eph, chat="oc_owner", answer_only=True)
        upsert_job_record(self.state, job_key("om_q1", 1), job_id=1, topic_id=t_eph, chat_id="oc_owner", status="done")
        upsert_job_record(
            self.state, job_key("om_q2", 2), job_id=2, topic_id=t_eph, chat_id="oc_owner", status="done", quiet_skip=True,
        )
        self.assertEqual(desk_state.default_desk_state(self.state, t_eph), desk_state.STATE_EPHEMERAL)

    def test_cold_import_topic_seen_clears_unseen_mark_and_remove_listener(self):
        import subprocess
        import sys
        import time

        tid = "c1" * 16
        now = time.time()
        desk_state.mark_unseen(self.state, tid, now - 200, now=now - 100)
        repo_root = str(Path(__file__).resolve().parents[1])
        code = (
            f"import sys; sys.path.insert(0, {repo_root!r}); "
            f"from pathlib import Path; from covey.core import topic_seen; "
            f"topic_seen.record_reads(Path({str(self.state)!r}), {{{tid!r}: {now!r}}})"
        )
        subprocess.run([sys.executable, "-B", "-c", code], check=True)
        self.assertIsNone(desk_state.read_entry(self.state, tid).unseen_mark)

        seen_events = []
        cb = lambda topics: seen_events.append(topics)
        desk_state.add_listener(cb)
        desk_state.set_desk(self.state, "c2" * 16, desk_state.STATE_CLOSED, now=now)
        self.assertEqual(len(seen_events), 1)
        desk_state.remove_listener(cb)
        desk_state.set_desk(self.state, "c2" * 16, desk_state.STATE_OPEN, now=now + 1)
        self.assertEqual(len(seen_events), 1)

    def test_answer_only_assistant_json_strict_schema_and_batch_custody_at(self):
        from covey.core import topic_pins
        from covey.core.state import Unreadable

        t_ao = "c3" * 16
        _write_topic(self.state, t_ao, chat="oc_owner", answer_only=True)
        hist = self.state / "topics" / t_ao / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text(
            json.dumps({"role": "user", "text": "举例"}, ensure_ascii=False) + "\n"
            + json.dumps({"role": "assistant", "text": '示例 {"role": "user", "content": "hi"}'}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(desk_state.default_desk_state(self.state, t_ao), desk_state.STATE_EPHEMERAL)

        write_json(desk_state.path(self.state), {"schema_version": 99, "topics": {}})
        with self.assertRaises(Unreadable):
            desk_state.set_desk(self.state, "c4" * 16, desk_state.STATE_CLOSED, now=100.0)
        write_json(desk_state.path(self.state), {
            "schema_version": 1, "topics": {"c4" * 16: {"desk_state": "open", "unseen_mark": {"at": "bad"}}},
        })
        with self.assertRaises(Unreadable):
            desk_state.set_desk(self.state, "c4" * 16, desk_state.STATE_CLOSED, now=100.0)
        desk_state.path(self.state).unlink()

        write_json(topic_pins.path(self.state), {"chats": None})
        with self.assertRaises(Unreadable):
            topic_pins.all_pinned(self.state, strict=True)

        t_keep = "c5" * 16
        desk_state.set_custody(self.state, t_keep, desk_state.CUSTODY_DELEGATED, by="lead_open", now=500.0)
        desk_state.set_custody_batch(self.state, [t_keep], desk_state.CUSTODY_DELEGATED, by="group_upgrade", now=900.0)
        self.assertEqual(desk_state.read_entry(self.state, t_keep).custody_at, 500.0)

    def test_bg_commands_settle_probes_dead_pid_before_quiet_keep_seen(self):
        import time
        from covey.app.panels import bg_commands
        from covey.core import bg, topic_seen, turn_source
        from covey.core.jobs import job_key, upsert_job_record

        t_bg, chat, now = "c6" * 16, "oc_owner", time.time()
        _write_topic(self.state, t_bg, chat=chat)
        topic_seen.record_reads(self.state, {t_bg: now - 200}, now=now - 200)
        write_json(self.state / "bg" / f"{t_bg}.json", {
            "schema_version": 1, "topic_id": t_bg, "chat_id": chat,
            "items": [{"id": "bg1", "label": "build", "state": bg.STATE_RUNNING,
                       "pid": 99999999, "pgid": 99999999, "started_at": now - 120}],
        })
        cp = self.state / "cp_bg_dead.json"
        write_json(cp, {"unchanged": True})
        rec = upsert_job_record(
            self.state, job_key("bg-wake-dead", 2), job_id=2, topic_id=t_bg, chat_id=chat,
            message_id="bg-wake-dead", status="done", checkpoint_path=str(cp),
            timings={"execution_finished": now - 10},
            **{turn_source.FIELD: {"kind": turn_source.BRIDGE_WAKE}},
        )
        before = topic_seen.read_seen(self.state).get(t_bg, 0.0)
        bg_commands.settle(lambda _m: None, self.state, rec, now=now)
        self.assertEqual(topic_seen.read_seen(self.state).get(t_bg, 0.0), before)

    def test_turn_count_cache_busts_without_index_rewrite_and_strict_ts_and_pins(self):
        from pathlib import Path
        from unittest import mock
        from covey.core import topic_pins
        from covey.core.jobs import job_key, upsert_job_record
        from covey.core.state import Unreadable

        t_ao = "c7" * 16
        _write_topic(self.state, t_ao, chat="oc_owner", answer_only=True)
        jobs_dir = self.state / "jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        write_json(jobs_dir / ".index", {"version": 1, "entries": {}})
        upsert_job_record(self.state, job_key("m1", 1), job_id=1, topic_id=t_ao, chat_id="oc_owner",
                          message_id="m1", status="done", timings={"execution_finished": 100.0})
        self.assertEqual(desk_state.default_desk_state(self.state, t_ao), desk_state.STATE_EPHEMERAL)
        # Adding a 2nd job without rewriting jobs/.index must still bust the turn-count cache immediately.
        upsert_job_record(self.state, job_key("m2", 2), job_id=2, topic_id=t_ao, chat_id="oc_owner",
                          message_id="m2", status="done", timings={"execution_finished": 200.0})
        self.assertEqual(desk_state.default_desk_state(self.state, t_ao), desk_state.STATE_OPEN)

        # Transient OSError reading history.jsonl must NOT poison the cache.
        t_err = "c8" * 16
        _write_topic(self.state, t_err, chat="oc_owner", answer_only=True)
        hist = self.state / "topics" / t_err / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text(
            json.dumps({"role": "user", "text": "问1"}, ensure_ascii=False) + "\n"
            + json.dumps({"role": "user", "text": "问2"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        orig_open = Path.open
        flaky = {"fail": True}

        def flaky_open(p, *args, **kwargs):
            if p == hist and flaky["fail"]:
                flaky["fail"] = False
                raise OSError("transient nfs glitch")
            return orig_open(p, *args, **kwargs)

        with mock.patch.object(Path, "open", flaky_open):
            self.assertEqual(desk_state.default_desk_state(self.state, t_err), desk_state.STATE_EPHEMERAL)
            self.assertEqual(desk_state.default_desk_state(self.state, t_err), desk_state.STATE_OPEN)

        # Strict parsers reject illegal string timestamps and non-dict chat pin entries.
        write_json(desk_state.path(self.state), {
            "schema_version": 1, "topics": {"c9" * 16: {"desk_state": "open", "reopened_at": "bad-ts"}},
        })
        with self.assertRaises(Unreadable):
            desk_state.set_desk(self.state, "c9" * 16, desk_state.STATE_CLOSED, now=100.0)
        desk_state.path(self.state).unlink()
        write_json(topic_pins.path(self.state), {"chats": {"oc_owner": "not-a-dict"}})
        with self.assertRaises(Unreadable):
            topic_pins.all_pinned(self.state, strict=True)


if __name__ == "__main__":
    unittest.main()
