"""Business entries read and change a DB-mode state directory as they do a file-mode one: projects found by their chat, a
protected native session stays protected, a topic's archived turns still belong to it. Each case runs the production
entry in both modes, the DB one against a real 状态服务."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from support.processes import leftover_check
from support.records import write_job
from support.state_db import db_home, file_home

from covey.core import job_archive, jobs, projects, session_guard, state_router
from covey.core.maintenance import maintain
from covey.core.state import DAY

setUpModule, tearDownModule = leftover_check(timeout=5)

MODES = (("file", file_home), ("db", db_home))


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


if __name__ == "__main__":
    unittest.main()
