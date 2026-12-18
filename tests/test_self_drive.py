"""core/self_drive.py: Covey 自驱账 counts, from metadata alone, the work on the 群日报's project the owner raised himself
(one per message of his, whether to the lead, in a topic or passed on by the butler) against what Covey found and pushed
on its own (the 日报 candidates he ticked, the hard bugs fixed without asking, what a 周期任务 or the butler handed over),
in the last seven whole China days and the seven before; nothing of the project record or a job's words is read."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from covey.core import attention_scan, self_drive, turn_source
from covey.core.scan_io import Reads

NOW = time.time()
DAY = 86400
PID = "abc123def456"
LEAD = "1" * 32
TOPIC, OTHER_TOPIC, ELSEWHERE = "2" * 64, "3" * 64, "4" * 64
OWNER_MESSAGE = "om_x100b" + "a1b2c3d4" * 3
WEB_MESSAGE = "web-" + "f00d" * 6
SECRET = "专项目标里的私密原文-GOAL-7f3a"


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def at_days_ago(days: float) -> float:
    """``days`` whole China days before today's midnight, at noon."""
    midnight = attention_scan.midnight(dt.datetime.fromtimestamp(NOW, attention_scan.ZONE).date())
    return midnight - days * DAY + DAY / 2


def job(job_id, topic=LEAD, *, at=None, key="", source=None, **more):
    raw = {"job_id": job_id, "topic_id": topic, "key": key or f"k{job_id}", "status": "done",
           "created_at": iso(at if at is not None else at_days_ago(1)), "updated_at": iso(NOW - 60),
           "prompt_text": SECRET, **more}
    if source is not None:
        raw[turn_source.FIELD] = source
    return raw


class RaisedTest(unittest.TestCase):
    def test_whose_work_each_turn_began(self):
        owner_said = turn_source.make(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER,
                                      origin={"message_id": OWNER_MESSAGE})
        on_its_own = turn_source.make(turn_source.RELAY, asserted_by=turn_source.PARTY_BUTLER)
        picked = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": OWNER_MESSAGE})
        cases = (
            ("his message to the lead", job(1, key=OWNER_MESSAGE), ("lead", OWNER_MESSAGE)),
            ("his web message in a topic", job(2, TOPIC, key=WEB_MESSAGE), ("topics", WEB_MESSAGE)),
            ("an edit of his message is the message", job(3, key=f"edit-{OWNER_MESSAGE}-1797000000"),
             ("lead", OWNER_MESSAGE)),
            ("the butler passing his words on", job(4, source=owner_said), ("lead", OWNER_MESSAGE)),
            ("the butler on its own", job(5, source=on_its_own), ("relayed", "job-5")),
            ("a 周期任务", job(6, source=turn_source.make(turn_source.SCHEDULE, asserted_by=turn_source.PARTY_BRIDGE)),
             ("relayed", "job-6")),
            ("his words from a project card", job(7, source=picked), ("lead", OWNER_MESSAGE)),
            ("a 日报 pick: counted by its card", job(8, source=picked, handoff={"kind": "daily_briefing"}), None),
            ("the lead handing his words on", job(9, TOPIC, source=turn_source.make(
                turn_source.LEAD, asserted_by=turn_source.PARTY_LEAD, origin={"message_id": OWNER_MESSAGE})), None),
            ("the Bridge waking the lead", job(10, key="lead-wake-1"), None),
            ("his answer to a question card", job(11, key="answer-tok1"), None),
            ("a turn that never started", job(12, key=OWNER_MESSAGE, never_started=True), None),
        )
        for name, raw, want in cases:
            with self.subTest(name):
                got = self_drive.raised_of(raw, LEAD)
                self.assertEqual(None if got is None else (got.part, got.of), want)


class PartCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        (self.state / "jobs").mkdir()
        (self.state / "projects").mkdir()
        (self.state / "projects" / f"{PID}.json").write_text(json.dumps({
            "id": PID, "name": SECRET, "goal": SECRET, "lead_topic_id": LEAD, "threads": [TOPIC, OTHER_TOPIC]}))
        self.briefings = self.state / "daily-briefings"
        (self.briefings / "cards").mkdir(parents=True)

    def jobs(self, *raws):
        for raw in raws:
            (self.state / "jobs" / f"{raw['job_id']}.json").write_text(json.dumps(raw, ensure_ascii=False))

    def day(self, days_ago: int) -> str:
        return dt.datetime.fromtimestamp(at_days_ago(days_ago), attention_scan.ZONE).date().isoformat()

    def part(self, project=PID, index=None):
        return self_drive.part(self.state, project, NOW, Reads(30), index)


class PartTest(PartCase):
    def test_each_side_by_window_once_a_message_with_its_share(self):
        self.jobs(job(1, key=OWNER_MESSAGE, at=at_days_ago(1)),
                  job(2, key=OWNER_MESSAGE, at=at_days_ago(1)),  # Retried from the same message: once.
                  job(3, TOPIC, key=WEB_MESSAGE, at=at_days_ago(3)),
                  job(4, ELSEWHERE, key="om_x100b" + "0" * 24, at=at_days_ago(2)),  # Another project's topic.
                  job(5, source=turn_source.make(turn_source.SCHEDULE, asserted_by=turn_source.PARTY_BRIDGE),
                      at=at_days_ago(2)),
                  job(6, OTHER_TOPIC, key="om_x100b" + "9" * 24, at=at_days_ago(9)),  # The week before.
                  job(7, key="om_x100b" + "8" * 24, at=NOW - 60))  # Today: in no window yet.
        (self.briefings / "cards" / f"{self.day(2)}.json").write_text(json.dumps({
            "date": self.day(2), "project_id": PID, "status": "confirmed", "features": ["a", "b", "c"],
            "picked": ["a", "c"]}))
        (self.briefings / "cards" / f"{self.day(4)}.json").write_text(json.dumps({
            "date": self.day(4), "project_id": PID, "status": "expired", "features": ["d"], "picked": []}))
        (self.briefings / "cards" / f"{self.day(5)}.json").write_text(json.dumps({
            "date": self.day(5), "project_id": "other1", "status": "confirmed", "features": ["e"], "picked": ["e"]}))
        for days_ago in (2, 3):  # One bug fixed two days running counts once.
            (self.briefings / f"{self.day(days_ago)}.json").write_text(json.dumps({"today_bugs": [
                {"key": "log-1", "auto_fix": True}, {"key": f"log-{days_ago}", "auto_fix": False}]}))
        out = self.part()
        self.assertTrue(out["project_known"])
        last, prev = out["windows"]["last7"], out["windows"]["prev7"]
        self.assertEqual(last["owner"], {"total": 2, "lead": 1, "topics": 1})
        self.assertEqual(last["covey"], {"total": 4, "picked": 2, "auto_fix": 1, "relayed": 1})
        self.assertEqual((last["offered"], last["share"]), (4, round(4 / 6, 4)))
        self.assertEqual((prev["owner"]["total"], prev["covey"]["total"], prev["share"]), (1, 0, 0.0))
        self.assertEqual((last["from"], last["to"]), (self.day(7), self.day(1)))
        self.assertEqual(out["notes"], [])

    def test_nothing_of_the_project_or_the_jobs_words_leaves_it(self):
        self.jobs(job(1, key=OWNER_MESSAGE))
        self.assertNotIn(SECRET, json.dumps(self.part(), ensure_ascii=False))

    def test_the_index_spares_the_records_of_other_topics(self):
        self.jobs(job(1, key=OWNER_MESSAGE), job(2, ELSEWHERE, key=WEB_MESSAGE))
        (self.state / "jobs" / ".journal").write_text("")
        index = {"journal": [(self.state / "jobs" / ".journal").stat().st_ino, 0], "entries": {
            "1.json": [1, {"topic_id": LEAD, "updated_at": iso(NOW - 60)}],
            "2.json": [1, {"topic_id": ELSEWHERE, "updated_at": iso(NOW - 60)}]}}
        (self.state / "jobs" / "2.json").write_text("not json")  # Opened, it would count as unreadable.
        out = self.part(index=index)
        self.assertEqual((out["windows"]["last7"]["owner"]["total"], out["notes"]), (1, []))

    def test_without_the_project_s_record_nothing_is_counted_and_it_says_so(self):
        out = self.part(project="gone12")
        self.assertFalse(out["project_known"])
        self.assertEqual(out["windows"]["last7"]["share"], None)
        self.assertIn("专项记录读不到", out["notes"][0])

    def test_a_record_that_cannot_be_read_is_said(self):
        self.jobs(job(1, key=OWNER_MESSAGE))
        (self.state / "jobs" / "9.json").write_text("{broken")
        out = self.part()
        self.assertEqual(out["windows"]["last7"]["owner"]["total"], 1)
        self.assertEqual(out["notes"], ["1 份任务记录读不出"])


if __name__ == "__main__":
    unittest.main()
