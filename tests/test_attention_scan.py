"""core/attention_scan.py and scripts/daily_health_scan.py --attention-only: 人参与率 counts, per whole China day, the work
topics of the owner's own chats he stepped into after they began (answers, supplements, stops, follow-ups) against those
that moved, with groups and rooms apart; it reads only the metadata of the job, question and supplement records, never
what the owner or a model wrote, and keeps nothing but counts, shares and names of a known set."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.core import attention_scan as ats
from covey.core import health_scan as hs
from covey.core import roster
from covey.core import turn_source as ts

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("daily_health_scan_script", REPO / "scripts" / "daily_health_scan.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

ZONE = dt.timezone(dt.timedelta(hours=8))
# What the owner and the model wrote: none of it may be read, let alone kept. Ids built at run time.
SECRETS = ("工资表在哪-PROMPT-7f3a", "私密结论-FINAL-9c2e", "用户原话-USER-41b0", "题面-QUESTION-5d21", "选项-OPTION-0be4",
           "补充-SUPPLEMENT-77aa", "回答-ANSWER-31cc", "插话正文-STEER-9e10", "插话预览-SHOWN-2f2f", "背景-CONTEXT-4a4a")
OPEN_ID = "ou_" + "0123456789abcdef" * 2
OWNER_CHAT = "oc_" + "fedcba9876543210" * 2
GROUP_CHAT = "oc_" + "1234123412341234" * 2
OTHER_ACCOUNT_CHAT = "oc_" + "5678567856785678" * 2
# What a record's harness_id may hold that is no Harness's name: none of it may come out.
NOT_HARNESSES = ("abcdef0123456789abcdef0123456789", "/home/user/work/x", "bob:hunter2",
                 "abcdefghijklmnopqrstuvwxyz01234", "lead-77", "answer-q9", "web-m1n2o3p4", "h13912345678",
                 "abc123def456ghi789jkl0", "Claude", "")


def at(month, day, hour=12, minute=0, second=0) -> float:
    return dt.datetime(2026, month, day, hour, minute, second, tzinfo=ZONE).timestamp()


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = at(12, 16, 10)  # yesterday 12-15, last7 12-09 to 12-15, prev7 12-02 to 12-08


def work(name: str) -> str:
    return name.encode().hex().ljust(64, "0")  # one letter: 2 hex digits, padded


def room(name: str) -> str:
    return name.encode().hex().ljust(32, "0")


def mid(n: int) -> str:
    return f"om_x100b{n:04d}" + "a1b2c3d4" * 3


A, B, C, D, E, F, G, H, I, J, K, L, M, N = (work(name) for name in "ABCDEFGHIJKLMN")
R = room("R")
TOPICS = (A, B, C, D, E, F, G, H, I, J, K, L, M, N, R)

WAKE = ts.make(ts.WAKE, asserted_by=ts.PARTY_BRIDGE)
PLAIN_LEAD = ts.make(ts.LEAD, asserted_by=ts.PARTY_LEAD, origin={"topic": R})
ANSWERED = ts.make(ts.ANSWER, asserted_by=ts.PARTY_OWNER, origin={"question": "q1"})
OWNER_RELAY = ts.make(ts.RELAY, asserted_by=ts.PARTY_OWNER, origin={"message_id": mid(900)})
LEAD_PASSING_HIS = ts.make(ts.LEAD, asserted_by=ts.PARTY_LEAD, origin={"message_id": mid(901)})
PICKED = ts.make(ts.OWNER, asserted_by=ts.PARTY_OWNER, origin={"message_id": mid(902)})


def job(job_id, topic, created, source=None, key=None, chat=OWNER_CHAT, **fields) -> dict:
    raw = {"job_id": job_id, "key": key or f"lead-{job_id}", "topic_id": topic, "chat_id": chat, "status": "done",
           "created_at": iso(created), "updated_at": iso(created + 600), "harness_id": "claude", "sender_id": OPEN_ID,
           "message_id": mid(job_id), "card_message_id": mid(job_id + 5000), "prompt_text": SECRETS[0],
           "final_text": SECRETS[1], "user_text": SECRETS[2], "polished_final_text": SECRETS[1],
           "status_message": SECRETS[1], "workdir": "/home/user/work/private-project", **fields}
    if source is not None:
        raw["turn_source"] = source
    return raw


# Each turn of the state the counting tests read: (record, what it is).
TURNS = (
    (job(10, A, at(12, 15, 9), PLAIN_LEAD), "launch-lead"),
    (job(11, A, at(12, 15, 10), WAKE, key="revisit-11"), ""),
    (job(12, A, at(12, 15, 11), ANSWERED, key="answer-q1"), "answer"),
    (job(13, A, at(12, 15, 12), key=mid(13)), "followup"),  # 50 min after turn 12 ended
    (job(20, B, at(12, 15, 9), key=mid(20)), "launch-owner"),
    (job(21, B, at(12, 15, 9, 11), OWNER_RELAY), "followup"),  # a minute after turn 20 ended
    (job(30, C, at(12, 15, 9), PLAIN_LEAD, harness_id="codex"), "launch-lead"),
    (job(31, C, at(12, 15, 10), PLAIN_LEAD, harness_id="codex"), ""),
    (job(32, C, at(12, 15, 11), WAKE, harness_id="codex", cancel_requested_by="web", status="cancelled"), ""),
    (job(40, D, at(12, 15, 9), PLAIN_LEAD), "launch-lead"),
    (job(50, E, at(12, 15, 9), key=mid(50)), "followup"),  # E has an older record: it began before
    (job(60, F, at(12, 15, 9), key=mid(60), chat=GROUP_CHAT), "launch-owner"),
    (job(61, F, at(12, 15, 10), key=mid(61), chat=GROUP_CHAT), "followup"),
    (job(70, G, at(12, 10, 9), PLAIN_LEAD), "launch-lead"),
    (job(71, G, at(12, 10, 10), LEAD_PASSING_HIS), "followup"),
    (job(80, H, at(12, 5, 9), OWNER_RELAY), "launch-relay"),
    (job(81, H, at(12, 5, 10), key="answer-q3"), "answer"),
    (job(90, I, at(12, 15, 9), key=mid(90), never_started=True, status="cancelled"), None),
    (job(95, J, at(12, 14, 9), key=mid(95)), "followup"),  # J's earlier records were archived
    (job(100, R, at(12, 15, 9), key=mid(100)), "launch-owner"),  # a room's: its counts stand apart
    (job(101, R, at(12, 15, 10), ANSWERED, key="answer-q2"), "answer"),
    (job(102, R, at(12, 15, 11), PICKED, handoff={"kind": "daily_briefing"}), ""),
    (job(103, K, at(12, 15, 9), PICKED, handoff={"kind": "daily_briefing"}), ""),
    (job(110, L, at(12, 15, 23, 59, 59), PLAIN_LEAD), "launch-lead"),
    (job(111, L, at(12, 16, 0, 0, 0), key=mid(111)), "followup"),  # today: in no window
    (job(120, M, at(12, 8, 23, 59, 59), PLAIN_LEAD), "launch-lead"),
    (job(121, M, at(12, 9, 0, 0, 0), key=mid(121)), "followup"),
    # Made before every window, changed in it: read, left out of the counts, and N began before.
    (job(130, N, at(11, 30, 9), PLAIN_LEAD, updated_at=iso(at(12, 3))), "launch-lead"),
    (job(131, N, at(12, 5, 9), key=mid(131)), "followup"),
)


def card(name, topic, created, items, chose, answered=None, party=None, harness="claude") -> dict:
    raw = {"token": name, "topic_id": topic, "created_at": created, "status": "answered" if answered else "pending",
           "harness_id": harness, "chat_id": OWNER_CHAT, "question_message_id": mid(700), "supplement": SECRETS[5],
           "answers": {item_id: {"choice": SECRETS[6]} for item_id, _ in items}, "feedback": SECRETS[6],
           "questions": [{"id": item_id, "header": SECRETS[3], "question": SECRETS[3], "context": SECRETS[9],
                          "options": [{"label": SECRETS[4], "description": SECRETS[4]}],
                          **({"kind": kind} if kind else {})} for item_id, kind in items],
           "chose_recommended": chose}
    if answered:
        raw.update(answered_at=answered, answer_by={"party": party, "channel": "card", "message_id": mid(701)})
    return raw


CARDS = (
    card("q1", A, at(12, 15, 10, 50), (("x1", "deploy"), ("x2", "made-up")), {"x1": True, "x2": False},
         answered=at(12, 15, 12), party="owner"),
    card("q2", R, at(12, 15, 10), (("y1", None),), {}),
    card("q3", H, at(12, 5, 9, 30), (("z1", "other"),), {"z1": True}, answered=at(12, 5, 9, 40), party="lead"),
    card("q4", A, at(11, 20), (("w1", "deploy"),), {"w1": True}, answered=at(11, 20, 13), party="owner"),
)


def steer(name, topic, saved, status="read", mid_="", **fields) -> dict:
    return {"token": name, "topic_id": topic, "saved_at": saved, "status": status, "mid": mid_ or mid(800),
            "chat_id": OWNER_CHAT, "job_key": f"lead-{name}", "text": SECRETS[7], "shown": SECRETS[8], **fields}


STEERS = (
    steer("s1", A, at(12, 15, 10, 30)),
    steer("s2", A, at(12, 15, 10, 31), status="sent", mid_="queued-steer-" + mid(801)),
    steer("s3", A, at(12, 15, 10, 32), mid_="steer-form-" + mid(802)),
    steer("s4", A, at(12, 15, 10, 33), internal=True),  # the Bridge's own reminder
    steer("s5", A, at(12, 15, 10, 34), status="held"),  # never reached the turn
    steer("s6", A, at(12, 15, 10, 35), mid_="lead-s6"),  # not the owner's message
    steer("s7", R, at(12, 15, 10, 36), mid_="web-" + "m1n2o3p4" * 2),
    steer("s8", A, at(11, 20, 10)),  # before every window
)


class Recorder(dict):
    """A record that notes, in ``seen``, the dotted name of each field read (``*`` for the whole of one walked)."""

    def __init__(self, data, seen, prefix=""):
        super().__init__({key: self.wrap(value, seen, f"{prefix}{key}.") for key, value in data.items()})
        self.seen, self.prefix = seen, prefix

    @classmethod
    def wrap(cls, value, seen, prefix):
        if isinstance(value, dict):
            return cls(value, seen, prefix)
        if isinstance(value, list):
            return [cls.wrap(item, seen, prefix) for item in value]
        return value

    def get(self, key, default=None):
        self.seen.add(self.prefix + str(key))
        return super().get(key, default)

    def __getitem__(self, key):
        self.seen.add(self.prefix + str(key))
        return super().__getitem__(key)

    def walked(self):
        self.seen.add(self.prefix + "*")

    def items(self):
        self.walked()
        return super().items()

    def values(self):
        self.walked()
        return super().values()

    def __iter__(self):
        self.walked()
        return super().__iter__()


class FieldsTest(unittest.TestCase):
    def test_a_turn_is_told_from_its_source_and_key_without_reading_what_anyone_wrote(self):
        for raw, _ in TURNS:
            seen = set()
            ats.turn_of(Recorder(raw, seen), frozenset({OWNER_CHAT}))
            with self.subTest(raw["job_id"]):
                self.assertFalse(seen & {*hs.BODY_FIELDS, "workdir", "sender_id", "status_message", "card_message_id"})
                self.assertFalse(any(name.endswith("*") for name in seen), seen)

    def test_a_card_gives_kinds_and_picks_and_never_its_words(self):
        for raw in CARDS:
            seen = set()
            ats.card_of(Recorder(raw, seen))
            with self.subTest(raw["token"]):
                self.assertFalse(seen & {*ats.QUESTION_TEXT, *(f"questions.{name}" for name in ats.ITEM_TEXT)}, seen)
                self.assertFalse(any(name.endswith("*") for name in seen), seen)
                self.assertIn("questions.kind", seen)

    def test_a_supplement_is_the_owner_s_by_its_id_and_its_words_are_never_read(self):
        for raw in STEERS:
            seen = set()
            ats.steer_of(Recorder(raw, seen))
            with self.subTest(raw["token"]):
                self.assertFalse(seen & set(ats.STEER_TEXT), seen)
                self.assertFalse(any(name.endswith("*") for name in seen), seen)
        counted = [raw["token"] for raw in STEERS if ats.steer_of(raw)]
        self.assertEqual(counted, ["s1", "s2", "s3", "s7", "s8"])

    def test_a_harness_is_named_only_when_known_or_shaped_like_one(self):
        for name in (*roster.HARNESSES, *roster.RETIRED, "maso"):  # maso: an extension's, no longer loaded
            self.assertEqual(ats.harness_of(name), name)
        for value in (*NOT_HARNESSES, None, 7, ["claude"]):
            with self.subTest(value):
                self.assertEqual(ats.harness_of(value), "?")
        raw, _ = TURNS[0]
        self.assertEqual(ats.turn_of({**raw, "harness_id": "lead-77"}, frozenset()).harness, "?")
        self.assertEqual(ats.turn_of({key: value for key, value in raw.items() if key != "harness_id"},
                                     frozenset()).harness, "?")
        self.assertEqual(ats.card_of({**CARDS[0], "harness_id": "/home/user/work/x"}).harness, "?")

    def test_a_card_s_kind_is_as_declared_and_a_wait_only_after_it_was_made(self):
        raw = card("q9", A, at(12, 15, 10), (("k1", " Deploy "), ("k2", "made-up"), ("k3", None)), {},
                   answered=at(12, 15, 9), party="owner")  # answered before it was made: another machine's clock
        found = ats.card_of(raw)
        self.assertEqual([kind for kind, _ in found.items], ["deploy", "unlabeled", "unlabeled"])
        self.assertIsNone(found.waited)
        self.assertEqual(ats.card_of({**raw, "answered_at": at(12, 15, 10)}).waited, 0)

    def test_how_each_turn_came_about(self):
        chats = frozenset({OWNER_CHAT})
        found = ats.Found(turns=tuple(sorted((turn for raw, _ in TURNS if (turn := ats.turn_of(raw, chats))),
                                             key=lambda turn: turn.job_id)),
                          before=frozenset({E, J}), earlier=(), cards=(), steers=(), found_by="index", owner_chats=1)
        tally = ats.Tally(found)
        told = {turn.job_id: tally.source(turn) for turn in found.turns}
        for raw, expected in TURNS:
            with self.subTest(raw["job_id"]):
                self.assertEqual(told.get(raw["job_id"]), expected)
        turns = {turn.job_id: turn for turn in found.turns}
        self.assertEqual((turns[32].stopped, turns[60].private, turns[30].harness), (True, False, "codex"))
        self.assertNotIn(90, turns)


class StateCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.state = self.root / "state"
        for folder in ("jobs", "questions", "interaction-deliveries"):
            (self.state / folder).mkdir(parents=True)
        (self.state / "owner-chat.json").write_text(json.dumps({"owner": OPEN_ID, "chat_id": OWNER_CHAT}))
        entries = {}
        for raw, _ in TURNS:
            name = f"{raw['job_id']}.json"
            self.write("jobs", name, raw, hs.epoch(raw["updated_at"]))
            entries[name] = [1, {"status": raw["status"], "updated_at": raw["updated_at"], "topic_id": raw["topic_id"],
                                 "job_id": raw["job_id"], "chat_id": raw["chat_id"]}]
        # E's first turn, long ago: in the index, never read (it changed before the window).
        entries["5.json"] = [1, {"status": "done", "updated_at": iso(at(11, 1)), "topic_id": E, "job_id": 5,
                                 "chat_id": OWNER_CHAT}]
        journal = self.state / "jobs" / ".journal"
        journal.write_text("")
        (self.state / "jobs" / ".index").write_text(json.dumps({
            "saved_at": NOW, "journal": [os.stat(journal).st_ino, 0], "indexed": ["status"], "entries": entries}))
        archive = self.state / "jobs" / "archive" / "2026-10"
        archive.mkdir(parents=True)
        (archive / ".manifest.jsonl").write_text(json.dumps({"op": "in", "name": "1.json", "fields": {
            "topic_id": J, "job_id": 1, "status": "done"}}) + "\n")
        for raw in CARDS:
            self.write("questions", f"{raw['token']}.json", raw, raw.get("answered_at") or raw["created_at"])
        for raw in STEERS:
            self.write("interaction-deliveries", f"{raw['token']}.json", raw, raw["saved_at"])

    def add_jobs(self, *raws):
        """Write job records and their index entries."""
        path = self.state / "jobs" / ".index"
        index = json.loads(path.read_text())
        for raw in raws:
            name = f"{raw['job_id']}.json"
            self.write("jobs", name, raw, hs.epoch(raw["updated_at"]))
            index["entries"][name] = [1, {"status": raw["status"], "updated_at": raw["updated_at"],
                                          "topic_id": raw["topic_id"], "job_id": raw["job_id"],
                                          "chat_id": raw["chat_id"]}]
        path.write_text(json.dumps(index))

    def write(self, folder, name, raw, mtime):
        path = self.state / folder / name
        path.write_text(json.dumps(raw, ensure_ascii=False))
        os.utime(path, (mtime, mtime))

    def scan(self, **kw):
        return ats.scan(self.state, now=NOW, **kw)


class WindowsTest(StateCase):
    def test_whole_china_days_before_today(self):
        self.assertEqual({name: (first.isoformat(), last.isoformat()) for name, (first, last) in
                          ats.windows(NOW).items()},
                         {"yesterday": ("2026-12-15", "2026-12-15"), "last7": ("2026-12-09", "2026-12-15"),
                          "prev7": ("2026-12-02", "2026-12-08")})
        just_after = dt.datetime(2026, 12, 15, 16, 0, 1, tzinfo=dt.timezone.utc).timestamp()  # 12-16 00:00:01 China
        self.assertEqual(ats.windows(just_after)["yesterday"][0].isoformat(), "2026-12-15")

    def test_yesterday(self):
        out = self.scan()
        self.assertEqual((out["date"], out["owner_chat_known"], out["notes"]), ("2026-12-16", True, []))
        day = out["windows"]["yesterday"]
        self.assertEqual((day["from"], day["to"], day["days"]), ("2026-12-15", "2026-12-15", 1))
        self.assertEqual({key: day[key] for key in ("active", "touched", "share", "strict_touched", "strict_share")},
                         {"active": 7, "touched": 4, "share": round(4 / 7, 4), "strict_touched": 2,
                          "strict_share": round(2 / 7, 4)})
        self.assertEqual(day["by_source"], {"followup": {"events": 3, "topics": 3}, "answer": {"events": 1, "topics": 1},
                                            "steer": {"events": 3, "topics": 1}, "stop": {"events": 1, "topics": 1}})
        self.assertEqual(day["launches"], {"owner": 1, "relay": 0, "lead": 4})
        self.assertEqual((day["turns"], day["human_turns"], day["human_turn_share"]), (13, 4, round(4 / 13, 4)))
        self.assertEqual(day["group"], {"active": 1, "touched": 1, "share": 1.0, "strict_touched": 0,
                                        "strict_share": 0.0})
        self.assertEqual(day["rooms"], {"owner_messages": 1, "answers": 1, "steers": 1})
        # E's follow-up: its turn before is the index's, never read (11-01).
        self.assertEqual(day["followup"], {"total": 3, "topics": 3, "top10_share": 1.0, "topics_10plus": 0, "gap": {
            "lt2m": 1, "lt15m": 0, "lt2h": 1, "lt24h": 0, "ge1d": 1, "unknown": 0}})
        self.assertEqual(day["by_harness"], {"claude": {"turns": 10, "cards": 1, "topics": 6, "touched": 3},
                                             "codex": {"turns": 3, "cards": 0, "topics": 1, "touched": 1}})

    def test_the_questions_of_a_window(self):
        questions = self.scan()["windows"]["yesterday"]["questions"]
        self.assertEqual({key: questions[key] for key in ("cards", "items", "work_cards", "room_cards",
                                                           "chose_rec_share")},
                         {"cards": 2, "items": 3, "work_cards": 1, "room_cards": 1, "chose_rec_share": 0.5})
        self.assertEqual(questions["by_kind"]["deploy"], {"items": 1, "chose_rec": 1, "not_rec": 0})
        self.assertEqual(questions["by_kind"]["unlabeled"], {"items": 2, "chose_rec": 0, "not_rec": 1})
        self.assertEqual(set(questions["by_kind"]), set(ats.QUESTION_KINDS))
        self.assertEqual({party: n for party, n in questions["answered_by"].items() if n}, {"owner": 1, "none": 1})
        self.assertEqual(questions["wait"], {"answered": 1, "p50_min": 70.0, "p90_min": 70.0, "hours": 1.2,
                                             "over_30min": 1, "over_2h": 0})
        earlier = self.scan()["windows"]["prev7"]["questions"]
        self.assertEqual((earlier["cards"], earlier["answered_by"]["lead"], earlier["wait"]["answered"]), (1, 1, 0))

    def test_the_last_seven_days_the_seven_before_and_each_day(self):
        out = self.scan()
        last, prev = out["windows"]["last7"], out["windows"]["prev7"]
        self.assertEqual((last["from"], last["to"], last["days"]), ("2026-12-09", "2026-12-15", 7))
        self.assertEqual((last["active"], last["touched"], last["strict_touched"]), (10, 7, 2))
        self.assertEqual(last["by_source"]["followup"], {"events": 6, "topics": 6})
        # M's follow-up came while its turn before still changed (12-08 23:59:59, ten minutes): no gap, unknown; so is
        # J's, its turns before archived.
        self.assertEqual(last["followup"]["gap"], {"lt2m": 1, "lt15m": 0, "lt2h": 2, "lt24h": 0, "ge1d": 1,
                                                   "unknown": 2})
        self.assertEqual(last["launches"], {"owner": 1, "relay": 0, "lead": 5})
        self.assertEqual((prev["from"], prev["to"]), ("2026-12-02", "2026-12-08"))
        self.assertEqual((prev["active"], prev["touched"], prev["strict_touched"]), (3, 2, 1))
        self.assertEqual(prev["launches"], {"owner": 0, "relay": 1, "lead": 1})
        self.assertEqual(prev["by_source"]["followup"], {"events": 1, "topics": 1})
        # N's turn before, made ahead of every window but read, gives the gap of its follow-up on 12-05.
        self.assertEqual(prev["followup"]["gap"], {"lt2m": 0, "lt15m": 0, "lt2h": 0, "lt24h": 0, "ge1d": 1,
                                                   "unknown": 0})
        self.assertEqual(out["change"], {"share": round(0.7 - round(2 / 3, 4), 4),
                                         "strict_share": round(0.2 - round(1 / 3, 4), 4)})
        self.assertEqual([row["date"] for row in out["daily"]], [f"2026-12-{day:02d}" for day in range(9, 16)])
        by_day = {row["date"]: (row["active"], row["touched"]) for row in out["daily"]}
        self.assertEqual(by_day, {"2026-12-09": (1, 1), "2026-12-10": (1, 1), "2026-12-11": (0, 0),
                                  "2026-12-12": (0, 0), "2026-12-13": (0, 0), "2026-12-14": (1, 1),
                                  "2026-12-15": (7, 4)})
        self.assertIsNone(out["daily"][2]["share"])
        self.assertEqual(out["read"]["found_by"], "index")

    def test_without_the_owner_s_chat_every_topic_is_a_group_s(self):
        (self.state / "owner-chat.json").unlink()
        out = self.scan()
        self.assertFalse(out["owner_chat_known"])
        self.assertEqual((out["windows"]["yesterday"]["active"], out["windows"]["yesterday"]["group"]["active"]), (0, 8))
        self.assertIn("没登记你的私聊会话（owner-identity.json、owner-chat.json），话题都算进了群聊", out["notes"])

    def test_the_owner_s_chats_from_old_files_and_his_other_accounts(self):
        # An old deployment: the bot's identity names the owner, owner-chat.json does not, so the identity it gives
        # has no chat; owner-chat.json's is still his. His other account's private chat is his too.
        (self.state / "bot-identity.json").write_text(json.dumps({"owner": OPEN_ID}))
        (self.state / "owner-chat.json").write_text(json.dumps({"chat_id": OWNER_CHAT}))
        (self.state / "owner-chats.json").write_text(json.dumps({"owner": OPEN_ID, "chats": {
            "ou_" + "9" * 32: OTHER_ACCOUNT_CHAT, "ou_" + "8" * 32: "not a chat/id", "ou_" + "7" * 32: 5}}))
        self.assertEqual(ats.owner_chats(self.state), frozenset({OWNER_CHAT, OTHER_ACCOUNT_CHAT}))
        self.add_jobs(job(140, work("O"), at(12, 15, 9), key=mid(140), chat=OTHER_ACCOUNT_CHAT))
        out = self.scan()
        self.assertTrue(out["owner_chat_known"])
        self.assertEqual((out["windows"]["yesterday"]["active"], out["windows"]["yesterday"]["group"]["active"]), (8, 1))

    def test_without_a_usable_index_the_files_mtime_says_and_the_note_says_so(self):
        (self.state / "jobs" / ".index").unlink()
        out = self.scan()
        self.assertEqual(out["read"]["found_by"], "mtime")
        self.assertIn("jobs/.index 用不了，按修改时间找的记录：近两周又动过的老话题可能被算成新开", out["notes"])
        self.assertEqual(out["windows"]["yesterday"]["touched"], 3)  # E's older record is not known: E began here.

    def test_what_the_time_limit_leaves_unread_is_said(self):
        def slow(raw, chats):
            time.sleep(0.5)

        with mock.patch.object(ats, "turn_of", side_effect=slow):
            out = self.scan(read_seconds=0.05)
        self.assertGreater(out["read"]["unread"], 0)
        self.assertIn(f"{out['read']['unread']} 份记录到读取时限还没读完，计数偏少", out["notes"])

    def test_in_the_health_scan_only_its_own_unread_and_failed_are_its(self):
        reads = hs.Reads(10)
        reads.unread, reads.failed, reads.error = 5, 2, "OSError"  # the health scan's own, before
        out = ats.part(self.state, NOW, reads, hs.read_json(self.state / "jobs" / ".index"))
        self.assertEqual((out["read"]["unread"], out["read"]["failed"], out["notes"]), (0, 0, []))
        self.assertEqual(out["windows"], self.scan()["windows"])

    def test_without_a_jobs_folder_it_says_so_and_nothing_else_of_jobs(self):
        shutil.rmtree(self.state / "jobs")
        out = self.scan()
        self.assertEqual(out["read"]["found_by"], "none")
        self.assertIn("没有 jobs 目录", out["notes"])
        self.assertFalse([note for note in out["notes"] if "jobs/.index" in note], out["notes"])

    def test_a_record_that_is_not_json_is_counted_not_raised(self):
        (self.state / "questions" / "bad.json").write_text("{not json")
        (self.state / "jobs" / "9.json").write_text("[]")
        index = json.loads((self.state / "jobs" / ".index").read_text())
        index["entries"]["9.json"] = [1, {"status": "done", "updated_at": iso(at(12, 15)), "topic_id": A}]
        (self.state / "jobs" / ".index").write_text(json.dumps(index))
        notes = self.scan()["notes"]
        self.assertIn("1 份任务记录读不出", notes)
        self.assertIn("1 份问题卡记录读不出", notes)


# Every key the part may hold, and the names a key may be among (kinds, parties, sources, gaps, Harnesses).
SHAPE_KEYS = {"version", "date", "owner_chat_known", "windows", "daily", "change", "read", "notes", "yesterday", "last7",
              "prev7", "from", "to", "days", "active", "touched", "share", "strict_touched", "strict_share", "by_source",
              "events", "topics", "launches", "turns", "human_turns", "human_turn_share", "group", "rooms",
              "owner_messages", "answers", "steers", "questions", "cards", "items", "work_cards", "room_cards",
              "chose_rec_share", "by_kind", "chose_rec", "not_rec", "answered_by", "wait", "answered", "p50_min",
              "p90_min", "hours", "over_30min", "over_2h", "followup", "total", "top10_share", "topics_10plus", "gap",
              "by_harness", "found_by", "unread", "failed", "seconds",
              *ats.SOURCES, *ats.LAUNCHES, *ats.QUESTION_KINDS, *ats.PARTIES, *(name for name, _ in ats.GAPS), "ge1d",
              "unknown", *roster.HARNESSES, *roster.RETIRED, "?"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class PrivacyTest(StateCase):
    def walk(self, value, path="", notes=False):
        if isinstance(value, dict):
            for key, item in value.items():
                self.assertIn(key, SHAPE_KEYS, path)
                self.walk(item, f"{path}.{key}", notes=key == "notes")
        elif isinstance(value, list):
            for item in value:
                self.walk(item, path, notes)
        elif isinstance(value, str) and not notes:
            self.assertTrue(DATE.fullmatch(value) or value in ("index", "mtime", "none"), f"{path}: {value}")

    def test_the_part_holds_counts_shares_dates_and_known_names_only(self):
        out = self.scan()
        self.walk(out)
        text = json.dumps(out, ensure_ascii=False)
        for gone in (*SECRETS, *TOPICS, OPEN_ID, OWNER_CHAT, GROUP_CHAT, "web-", "lead-", "answer-", "private-project",
                     "/home/"):
            self.assertNotIn(gone, text)
        self.assertNotRegex(text, r"(?<![A-Za-z])(?:om|oc|ou)_")  # No Feishu message, chat or user id.

    def test_what_a_record_says_its_harness_is_never_comes_out(self):
        raws = [job(150 + n, work(chr(ord("a") + n)), at(12, 15, 9), PLAIN_LEAD, harness_id=value)
                for n, value in enumerate(NOT_HARNESSES)]
        self.add_jobs(*raws)
        self.write("questions", "q8.json", card("q8", work("a"), at(12, 15, 10), (("v1", "deploy"),), {},
                                                harness="bob:hunter2"), at(12, 15, 10))
        out = self.scan()
        harnesses = out["windows"]["yesterday"]["by_harness"]
        self.assertEqual(set(harnesses), {"claude", "codex", "?"})
        self.assertEqual((harnesses["?"]["turns"], harnesses["?"]["cards"]), (len(NOT_HARNESSES), 1))
        self.walk(out)
        text = json.dumps(out, ensure_ascii=False)
        for gone in NOT_HARNESSES[:-1]:
            self.assertNotIn(gone, text)

    def test_the_health_scan_carries_it_as_the_script_prints_it(self):
        report = hs.scan(hs.Places(state_dir=self.state, data_home=None, repos=()), now=NOW)
        self.assertEqual(report["attention"]["windows"], self.scan()["windows"])
        self.assertIn("attention", report["took_ms"])

    def test_the_briefing_carries_it_in_its_health_report_with_its_notes(self):
        (self.state / "owner-chat.json").unlink()
        out = io.StringIO()
        with mock.patch.object(script.time, "time", return_value=NOW), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            script.main(["--state-dir", str(self.state), "--data-home", str(self.root)])
        report = json.loads(out.getvalue())["health"]
        self.assertEqual(report["attention"]["windows"]["yesterday"]["group"]["active"], 8)
        self.assertIn("人参与率：没登记你的私聊会话（owner-identity.json、owner-chat.json），话题都算进了群聊",
                      report["notes"])
        self.assertIn("attention", report["took_ms"])
        for gone in (*SECRETS, *TOPICS, OPEN_ID, OWNER_CHAT, GROUP_CHAT):
            self.assertNotIn(gone, out.getvalue())

    def test_attention_only_prints_one_line_and_writes_nothing(self):
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(script.time, "time", return_value=NOW), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = script.main(["--state-dir", str(self.state), "--attention-only", "--json"])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        found = json.loads(lines[0])
        self.assertEqual((found["windows"]["yesterday"]["touched"], found["windows"]["last7"]["active"]), (4, 10))
        self.assertNotIn("jobs", found)
        self.walk(found)
        for gone in (*SECRETS, *TOPICS, OWNER_CHAT):
            self.assertNotIn(gone, lines[0])
        self.assertIn("daily health scan: attention", err.getvalue())
        self.assertIn("yesterday=4/7 last7=7/10", err.getvalue())
        self.assertEqual(sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*")), before)

    def test_json_without_attention_only_is_the_briefing_on_one_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            script.main(["--state-dir", str(self.state), "--scan-only", "--json"])
        [line] = out.getvalue().splitlines()
        self.assertIn("attention", json.loads(line))


if __name__ == "__main__":
    unittest.main()
