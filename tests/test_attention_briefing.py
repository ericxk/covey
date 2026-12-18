"""core/attention_briefing.py: 人参与率 in the daily briefing. This machine's counts and those the 多机总览 probe archived for
the other machines add up into everyone's (a machine whose file is missing, failed or not of its shape is left out and
said, never counted as 0; only the counts listed are taken from a file, the shares worked out again); the six proposals
they call for go into the briefing as features to pick, the first not cooling onto the card and none fixed without
asking; and an approved one is looked back on once seven whole days have passed after it."""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.core import attention_briefing as ab
from covey.core import attention_scan as ats
from covey.core import daily_briefing as db
from covey.core import health_scan as hs
from covey.core.scan_io import Reads

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("daily_health_scan_script", REPO / "scripts" / "daily_health_scan.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

ZONE = dt.timezone(dt.timedelta(hours=8))
NOW = dt.datetime(2026, 12, 16, 9, 45, tzinfo=ZONE).timestamp()  # yesterday 12-15, last7 12-09..15, prev7 12-02..08
TODAY = "2026-12-16"
# What a colleague's machine may write into its file that must never come out: words, ids, secrets, paths. Built at
# run time so no real-looking id sits here.
OPEN_ID = "ou_" + "0123456789abcdef" * 2
CHAT_ID = "oc_" + "fedcba9876543210" * 2
API_KEY = "sk-" + "Zq9" * 12
HOME_PATH = "/".join(("", "home", "someone", "private", "plan.md"))
PHONE = "139" + "1234" + "5678"
SECRETS = ("工资表在哪-PROMPT-7f3a", OPEN_ID, API_KEY, HOME_PATH, CHAT_ID, PHONE)


def blank() -> dict:
    """The 人参与率 part of a state directory with nothing in it, as attention_scan makes it: the shape to fill."""
    with tempfile.TemporaryDirectory() as folder:
        found = ats.part(Path(folder), NOW, Reads(5), None)
    found["notes"], found["owner_chat_known"] = [], True
    return found


BLANK = blank()


def part(yesterday=None, last7=None, prev7=None, daily=None) -> dict:
    """BLANK with the counts of each window given: ``active``, ``touched``, ``strict``; ``steer``, ``followup``,
    ``answer``, ``stop`` (events, of one topic); ``other`` and ``deploy`` ((items, chose the recommended, did not));
    ``answered``, ``over`` and ``p90`` of the waits (1 minute when cards were answered and none is given); ``lt2m`` and
    ``lt15m`` follow-ups; ``harness`` ({name: (turns, cards)}); ``group`` ((active, touched, strict)). ``daily``:
    (active, touched, strict) of each of the seven days. A source's topic counts as touched (and strict) and active,
    as attention_scan counts them, whatever ``touched`` and ``active`` say."""
    out = copy.deepcopy(BLANK)
    for name, given in (("yesterday", yesterday), ("last7", last7), ("prev7", prev7)):
        window, given = out["windows"][name], given or {}
        strict = max(given.get("strict", 0), *(min(1, given.get(source, 0)) for source in ats.STRICT))
        touched = max(given.get("touched", 0), strict, *(min(1, given.get(source, 0)) for source in ats.SOURCES))
        window.update(active=max(given.get("active", 0), touched), touched=touched, strict_touched=strict)
        for source in ats.SOURCES:
            window["by_source"][source] = {"events": given.get(source, 0), "topics": min(1, given.get(source, 0))}
        for kind in ("other", "deploy"):
            items, chose, not_rec = given.get(kind, (0, 0, 0))
            window["questions"]["by_kind"][kind] = {"items": items, "chose_rec": chose, "not_rec": not_rec}
        answered = given.get("answered", 0)
        window["questions"]["wait"].update(answered=answered, over_30min=given.get("over", 0),
                                           p90_min=given.get("p90", 1.0 if answered else None))
        window["followup"]["gap"].update(lt2m=given.get("lt2m", 0), lt15m=given.get("lt15m", 0))
        window["by_harness"] = {name: {"turns": turns, "cards": cards, "topics": 1, "touched": 0}
                                for name, (turns, cards) in given.get("harness", {}).items()}
        active, touched, strict = given.get("group", (0, 0, 0))
        window["group"].update(active=active, touched=touched, strict_touched=strict)
    for day, counts in zip(out["daily"], daily or [(0, 0, 0)] * ats.DAYS):
        day.update(active=counts[0], touched=counts[1], strict_touched=counts[2])
    return out


class Case(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        self.state = self.home / "state"
        (self.state / "jobs").mkdir(parents=True)

    def archive(self, machine_id, name, attention=None, *, kind="ssh", ok=True, error=None, date=TODAY,
                **extra):
        folder = self.home.joinpath(*ab.ARCHIVE, date)
        folder.mkdir(parents=True, exist_ok=True)
        raw = {"version": 1, "date": date, "machine_id": machine_id, "name": name, "kind": kind,
               "probed_at": "2026-12-16T03:00:00+08:00", "ok": ok, "error": error, "attention": attention, **extra}
        (folder / f"{machine_id}.json").write_text(json.dumps(raw, ensure_ascii=False))

    def fleet(self):
        return ab.read_fleet(self.home, TODAY)


class ShapeTest(Case):
    def test_the_real_part_is_what_the_summary_takes_and_it_gives_the_agreed_keys(self):
        found = ab.as_json(ab.summary(BLANK, self.fleet()))
        self.assertEqual(sorted(found), sorted(["scope", "yesterday", "last7", "prev7", "daily", "top_sources",
                                                "members", "idle_members", "group", "missing_machines", "notes"]))
        self.assertEqual(sorted(found["yesterday"]), sorted(["date", "active", "touched", "share", "strict_touched",
                                                             "strict_share"]))
        self.assertEqual(found["yesterday"]["date"], "2026-12-15")
        for key in ("last7", "prev7", "group"):
            self.assertEqual(sorted(found[key]), sorted(["active", "touched", "share", "strict_touched",
                                                         "strict_share"]))
        self.assertEqual([day["date"] for day in found["daily"]], [f"2026-12-{day:02d}" for day in range(9, 16)])
        self.assertEqual((found["scope"], found["members"], found["idle_members"]), ("local", [], ["你"]))


class LocalTest(Case):
    def test_without_an_archive_it_is_this_machine_alone_and_says_nothing(self):
        found = ab.as_json(ab.summary(part(last7={"active": 10, "touched": 3, "strict": 2},
                                           prev7={"active": 8, "touched": 4}), self.fleet()))
        self.assertEqual(found["scope"], "local")
        self.assertEqual(found["last7"], {"active": 10, "touched": 3, "share": 0.3, "strict_touched": 2,
                                          "strict_share": 0.2})
        [member] = found["members"]
        self.assertEqual((member["name"], member["share"], member["prev_share"]), ("你", 0.3, 0.5))
        self.assertEqual((found["missing_machines"], found["notes"]), ([], []))
        self.assertEqual(ab.read_fleet(None, TODAY), ab.Fleet())

    def test_an_archive_without_today_s_folder_says_so(self):
        self.archive("m-old", "同事甲", part(), date="2026-12-15")
        found = ab.as_json(ab.summary(part(), self.fleet()))
        self.assertEqual(found["scope"], "local")
        self.assertEqual(found["notes"], ["今天的多机计数还没带回来，只算了本机"])

    def test_this_machine_s_notes_are_kept_only_as_words(self):
        local = part()
        local["notes"] = ["", "  ", " 读不出 ", 3]
        self.assertEqual(ab.as_json(ab.summary(local, self.fleet()))["notes"], ["读不出"])
        local["notes"] = "abc"
        self.assertEqual(ab.as_json(ab.summary(local, self.fleet()))["notes"], [])

    def test_this_machine_s_own_notes_and_low_counts_are_said(self):
        local = part()
        local["notes"], local["read"]["unread"], local["owner_chat_known"] = ["3 份任务记录读不出"], 4, False
        notes = ab.as_json(ab.summary(local, self.fleet()))["notes"]
        self.assertEqual(notes, ["3 份任务记录读不出", "你的计数偏少：4 份记录没读完或读错",
                                 "你没登记私聊会话，话题都算进了群聊"])


class MergeTest(Case):
    def setUp(self):
        super().setUp()
        self.local = part(yesterday={"active": 10, "touched": 2, "strict": 1, "steer": 1},
                          last7={"active": 100, "touched": 20, "strict": 10, "followup": 30, "answer": 12, "steer": 5,
                                 "group": (6, 3, 1), "harness": {"agy": (50, 5)}},
                          prev7={"active": 80, "touched": 24, "strict": 12},
                          daily=[(10, 2, 1)] * ats.DAYS)
        self.archive("m-a", "同事甲", part(yesterday={"active": 20, "touched": 6, "strict": 4, "steer": 2},
                                           last7={"active": 200, "touched": 50, "strict": 30, "followup": 40,
                                                  "answer": 8, "stop": 9, "steer": 3,
                                                  "harness": {"agy": (70, 3), "acp": (5, 0)}},
                                           prev7={"active": 100, "touched": 10, "strict": 8},
                                           daily=[(20, 6, 4)] * ats.DAYS))
        self.archive("m-b", "同事乙", part())  # No task in the last seven days.
        self.archive("m-local", "我的开发机", part(last7={"active": 999, "touched": 999}), kind="local")
        self.archive("m-lab", "实验机", ok=False, error={"code": "ssh_unreachable", "text": f"ssh 失败 {HOME_PATH}"})

    def test_everyone_s_counts_add_up_and_the_shares_are_worked_out_again(self):
        found = ab.as_json(ab.summary(self.local, self.fleet()))
        self.assertEqual(found["scope"], "all")
        self.assertEqual(found["yesterday"], {"date": "2026-12-15", "active": 30, "touched": 8, "share": 0.2667,
                                              "strict_touched": 5, "strict_share": 0.1667})
        self.assertEqual(found["last7"], {"active": 300, "touched": 70, "share": 0.2333, "strict_touched": 40,
                                          "strict_share": 0.1333})
        self.assertEqual(found["prev7"]["active"], 180)
        self.assertEqual(found["daily"][0], {"date": "2026-12-09", "active": 30, "touched": 8, "share": 0.2667,
                                             "strict_touched": 5, "strict_share": 0.1667})
        self.assertEqual(found["top_sources"], [
            {"key": "followup", "label": "做完后追话", "events": 70, "topics": 2},
            {"key": "answer", "label": "回答问题卡", "events": 20, "topics": 2},
            {"key": "stop", "label": "手动停止", "events": 9, "topics": 1}])
        self.assertEqual(found["group"]["active"], 6)

    def test_each_member_most_changed_first_and_the_idle_apart(self):
        found = ab.as_json(ab.summary(self.local, self.fleet()))
        self.assertEqual([(m["name"], m["share"], m["prev_share"]) for m in found["members"]],
                         [("同事甲", 0.25, 0.1), ("你", 0.2, 0.3)])
        self.assertEqual(found["members"][0], {"name": "同事甲", "active": 200, "touched": 50, "share": 0.25,
                                               "prev_share": 0.1, "strict_share": 0.15, "yesterday_active": 20,
                                               "yesterday_touched": 6, "yesterday_share": 0.3})
        self.assertEqual(found["idle_members"], ["同事乙"])

    def test_a_machine_that_failed_is_left_out_not_counted_as_nothing_and_this_one_is_not_counted_twice(self):
        found = ab.as_json(ab.summary(self.local, self.fleet()))
        self.assertEqual(found["missing_machines"], ["实验机"])
        self.assertIn("实验机的计数没算进来：SSH 连不上", found["notes"])
        self.assertNotIn("实验机", found["idle_members"])
        self.assertNotIn("我的开发机", json.dumps(found, ensure_ascii=False))
        self.assertNotIn(SECRETS[3], json.dumps(found, ensure_ascii=False))

    def test_a_machine_whose_days_are_not_these_is_left_out(self):
        other = part(last7={"active": 5, "touched": 5})
        other["windows"]["last7"]["from"] = "2026-12-08"
        self.archive("m-late", "晚到的", other)
        found = ab.as_json(ab.summary(self.local, self.fleet()))
        self.assertIn("晚到的", found["missing_machines"])
        self.assertIn("晚到的的计数没算进来：统计的日子和本机对不上", found["notes"])
        self.assertEqual(found["last7"]["active"], 300)

    def test_all_failed_is_this_machine_alone_with_the_others_said(self):
        shutil.rmtree(self.home.joinpath(*ab.ARCHIVE, TODAY))
        self.archive("m-lab", "实验机", ok=False, error="timeout")
        found = ab.as_json(ab.summary(self.local, self.fleet()))
        self.assertEqual((found["scope"], found["missing_machines"]), ("local", ["实验机"]))
        self.assertEqual(found["last7"]["active"], 100)


class FailureTest(Case):
    def test_a_failed_probe_says_why_by_its_code_alone(self):
        errors = {
            "m-a": ({"code": "not_upgraded", "text": f"对方 {HOME_PATH} 没升级"}, "对方还没升级"),
            "m-b": ({"code": "old_release", "text": ""}, "对方版本较旧"),
            "m-c": ({"code": "bad_format"}, "数据格式对不上"),
            "m-d": ({"code": "date_mismatch"}, "日期对不上"),
            "m-e": ({"code": "timeout"}, "探测超时"),
            "m-f": ({"code": "attention_failed"}, "统计命令没跑完"),
            "m-g": ({"code": "machine_down", "text": PHONE}, "机器连不上"),
            "m-h": ("sso_expired", "本机登录过期"),
            "m-i": ({"code": "some_new_code"}, "探测没成功（some_new_code）"),
            "m-j": ("这次没探到：连不上这台开发机", "探测没成功"),  # Words of the probe's: never read.
            "m-k": ({"code": "Timeout", "text": "x"}, "探测没成功"),
            "m-l": ({"text": f"{OPEN_ID} 连不上"}, "探测没成功"),
            "m-m": ({"code": API_KEY}, "探测没成功"),
            "m-n": (None, "探测没成功"),
        }
        for machine_id, (error, _) in errors.items():
            self.archive(machine_id, f"同事{machine_id[-1]}", ok=False, error=error)
        found = ab.summary(part(), self.fleet())
        self.assertEqual(dict(found.missing), {f"同事{machine_id[-1]}": why for machine_id, (_, why) in errors.items()})
        out = json.dumps(ab.as_json(found), ensure_ascii=False)
        for gone in (HOME_PATH, PHONE, OPEN_ID, API_KEY, "这次没探到"):
            self.assertNotIn(gone, out)
        self.assertEqual(sorted(ab.FAILURES)[:3], ["attention_failed", "bad_format", "date_mismatch"])


class WhitelistTest(Case):
    def test_only_the_listed_counts_are_taken_and_nothing_else_comes_out(self):
        other = part(last7={"active": 10, "touched": 4, "harness": {"agy": (10, 1)}})
        other["windows"]["last7"]["share"] = 0.99  # Never taken: worked out again from the counts.
        other["windows"]["last7"]["by_harness"][SECRETS[2]] = {"turns": 7, "cards": 7, "topics": 1, "touched": 1}
        other["windows"]["last7"]["topic_ids"] = [SECRETS[1]]
        other["notes"] = [f"读 {SECRETS[3]} 出错"]
        other["prompt"] = SECRETS[0]
        self.archive("m-x", "同事甲", other, chat_id=SECRETS[4], phone=SECRETS[5])
        found = ab.summary(part(), self.fleet())
        out = json.dumps([ab.as_json(found), ab.proposals(found)], ensure_ascii=False)
        self.assertEqual(ab.as_json(found)["last7"]["share"], 0.4)
        self.assertEqual(found.total("last7").harness, {"agy": (10, 1), "?": (7, 7)})
        for gone in SECRETS:
            self.assertNotIn(gone, out)

    def test_a_count_of_another_shape_leaves_the_machine_out_with_why(self):
        bad = {"negative": ("active", -1), "true": ("touched", True), "text": ("strict_touched", "3"),
               "touched over active": ("touched", 999)}
        for at, (what, (key, value)) in enumerate(bad.items()):
            with self.subTest(what):
                other = part(last7={"active": 10})
                other["windows"]["last7"][key] = value
                self.archive(f"m-{at}", f"机器{at}", other)
        self.archive("m-v", "旧版", {**part(), "version": 99})
        self.archive("m-d", "日期", {**part(), "date": "2026-12-15"})
        self.archive("m-n", "没写", None)
        found = ab.summary(part(), self.fleet())
        self.assertEqual(found.scope, "local")
        self.assertEqual(sorted(name for name, _ in found.missing),
                         sorted(["机器0", "机器1", "机器2", "机器3", "旧版", "日期", "没写"]))
        self.assertTrue(all(why.startswith("计数格式不对") for _, why in found.missing))

    def test_a_file_that_is_no_record_or_twice_the_same_machine(self):
        folder = self.home.joinpath(*ab.ARCHIVE, TODAY)
        folder.mkdir(parents=True)
        (folder / "m-broken.json").write_text("{not json")
        self.archive("m-a", "同事甲", part(last7={"active": 1}))
        (folder / "m-b.json").write_text((folder / "m-a.json").read_text())  # Another file of the same machine.
        self.archive("m-c", "同事丙", part(last7={"active": 1}), kind="Web Shell")
        self.archive("m-d", "同事丁", part(last7={"active": 1}), kind="remote_desk")  # A way not known yet: still a way.
        found = ab.summary(part(), self.fleet())
        self.assertIn(("同事丙", "存档的格式或日期不对"), found.missing)
        self.assertIn(("机器 m-broken", "存档读不出或没写机器"), found.missing)
        self.assertEqual([machine.name for machine in found.others], ["同事甲", "同事丁"])
        self.assertIn("同事甲的计数存了不止一份，只算了第一份", found.notes)

    def test_a_name_that_is_no_name_is_shown_as_the_machine_s_id(self):
        names = (f"名字 {OPEN_ID}", "x" * 21, "换\n行", "", "/api/x", "a/b", "你", f"{PHONE}")
        for at, name in enumerate(names):
            self.archive(f"m-{at}", name, part(last7={"active": 1}))
        self.assertEqual([m.name for m in ab.summary(part(), self.fleet()).others],
                         [f"机器 m-{at}" for at in range(len(names))])

    def test_an_id_that_may_not_be_shown_either_is_some_machine(self):
        fine = "m-" + "a" * 35  # "机器 " and it: SHOWN_CHARS exactly.
        ids = (OPEN_ID, "cli_" + "a1b2c3d4" * 2, PHONE, "m-" + "a" * 36, fine)
        for machine_id in ids:
            self.archive(machine_id, "", part(last7={"active": 1}))
        folder = self.home.joinpath(*ab.ARCHIVE, TODAY)
        (folder / f"{API_KEY}.json").write_text("{not json")
        (folder / f"{CHAT_ID}.json").write_text(json.dumps({"machine_id": None}))
        found = ab.summary(part(), self.fleet())
        self.assertEqual(sorted(m.name for m in found.others), sorted([f"机器 {fine}", *["某台机器"] * 4]))
        self.assertEqual([name for name, _ in found.missing], ["某台机器", "某台机器"])
        self.assertTrue(all(len(m.name) <= ab.SHOWN_CHARS for m in found.others))
        out = json.dumps(ab.as_json(found), ensure_ascii=False)
        for gone in (OPEN_ID, PHONE, API_KEY, CHAT_ID, "cli_"):
            self.assertNotIn(gone, out)

    def test_a_version_that_only_equals_one_is_not_one(self):
        for at, version in enumerate((True, 1.0)):
            self.archive(f"m-top{at}", f"顶层{at}", part(), version=version)
            self.archive(f"m-in{at}", f"里层{at}", {**part(), "version": version})
        found = ab.summary(part(), self.fleet())
        self.assertEqual(found.others, ())
        self.assertEqual(sorted(found.missing), sorted([
            ("顶层0", "存档的格式或日期不对"), ("顶层1", "存档的格式或日期不对"),
            ("里层0", "计数格式不对（人参与率的版本不对）"), ("里层1", "计数格式不对（人参与率的版本不对）")]))

    def test_counts_that_cannot_all_be_true_together_leave_the_machine_out(self):
        def broken(change):
            other = part(yesterday={"active": 5, "steer": 2},
                         last7={"active": 10, "steer": 3, "answered": 12, "over": 2, "p90": 40.0,
                                "harness": {"agy": (20, 2)}})
            change(other["windows"])
            return other

        cases = {
            "yesterday over the seven days": lambda w: w["yesterday"].update(active=50),
            "yesterday's supplements over the seven days'": lambda w: w["yesterday"]["by_source"]["steer"].update(
                events=20),
            "a day over the seven days": lambda w: None,
            "P90 over 30 minutes and none waited that long": lambda w: w["last7"]["questions"]["wait"].update(
                over_30min=0, p90_min=999),
            "no P90 of answered cards": lambda w: w["last7"]["questions"]["wait"].update(p90_min=None),
            "a P90 of none answered": lambda w: w["prev7"]["questions"]["wait"].update(p90_min=3.0),
            "a source's topics over those touched": lambda w: w["last7"]["by_source"]["followup"].update(
                events=5000, topics=5000),
            "a source's topics over its events": lambda w: w["last7"]["by_source"]["steer"].update(events=0),
            "too many Harnesses": lambda w: w["last7"]["by_harness"].update(
                {f"h{at}": {"turns": 1, "cards": 0} for at in range(ab.HARNESSES)}),
            "folded past the most": lambda w: w["last7"]["by_harness"].update(
                {f"/x/{at}": {"turns": ab.MOST, "cards": 0} for at in range(2)}),
        }
        for at, (what, change) in enumerate(cases.items()):
            other = broken(change)
            if what == "a day over the seven days":
                other["daily"][3].update(active=11, touched=0, strict_touched=0)
            self.archive(f"m-{at}", f"机器{at}", other)
        self.archive("m-fine", "好的", broken(lambda w: None))
        found = ab.summary(part(yesterday={"active": 5}, last7={"active": 10}), self.fleet())
        self.assertEqual([m.name for m in found.others], ["好的"])
        self.assertEqual(len(found.missing), len(cases))
        self.assertTrue(all(why.startswith("计数格式不对") for _, why in found.missing))

    def test_more_files_than_it_reads_are_said(self):
        with mock.patch.object(ab, "MACHINES", 2):
            for at in range(3):
                self.archive(f"m-{at}", f"机器{at}", part())
            found = ab.summary(part(), self.fleet())
        self.assertEqual(len(found.others), 2)
        self.assertIn("多机计数有 3 份，只读了前 2 份", found.notes)


class ProposalTest(Case):
    def keys(self, local, *others):
        for at, other in enumerate(others):
            self.archive(f"m-{at}", f"同事{at}", other)
        return [row["key"] for row in ab.proposals(ab.summary(local, self.fleet()))]

    def test_each_rule_at_its_line_and_just_under_it(self):
        rules = {
            "attn-ask-other": ({"other": (20, 16, 4)}, {"other": (20, 15, 4)}),
            "attn-ask-other ": ({"other": (40, 16, 4)}, {"other": (40, 16, 3)}),  # 20 that say, not 19.
            "attn-ask-wait": ({"answered": 10, "over": 1}, {"answered": 9, "over": 1}),
            "attn-ask-wait ": ({"answered": 20, "over": 1, "p90": 30.1}, {"answered": 20, "over": 1, "p90": 30.0}),
            "attn-followup-fast": ({"lt2m": 10, "lt15m": 20}, {"lt2m": 10, "lt15m": 19}),
            "attn-harness-agy": ({"harness": {"agy": (200, 26), "claude": (800, 40)}},
                                 {"harness": {"agy": (199, 26), "claude": (800, 40)}}),
            "attn-harness-agy ": ({"harness": {"agy": (1000, 39), "claude": (1000, 21)}},  # 1.3 times exactly.
                                  {"harness": {"agy": (1000, 38), "claude": (1000, 22)}}),
            "attn-ask-deploy": ({"deploy": (20, 18, 2)}, {"deploy": (20, 17, 3)}),
            "attn-ask-deploy ": ({"deploy": (30, 18, 2)}, {"deploy": (30, 18, 1)}),
        }
        for key, (hit, under) in rules.items():
            with self.subTest(key):
                self.assertEqual(self.keys(part(last7=hit)), [key.strip()])
                self.assertEqual(self.keys(part(last7=under)), [])

    def test_few_that_say_whether_the_recommended_was_picked_is_no_share(self):
        self.assertEqual(self.keys(part(last7={"other": (20, 1, 0), "deploy": (20, 1, 0)})), [])
        self.assertEqual(self.keys(part(last7={"other": (40, 19, 0)})), [])

    def test_a_harness_line_with_all_cards_on_one_of_them(self):
        self.assertEqual(self.keys(part(last7={"harness": {"agy": (200, 1), "claude": (10000, 0)}})),
                         ["attn-harness-agy"])
        self.assertEqual(self.keys(part(last7={"harness": {"agy": (5000, 0), "claude": (5000, 0)}})), [])

    def test_a_spike_of_supplements_against_the_seven_days(self):
        self.assertEqual(self.keys(part(yesterday={"steer": 5}, last7={"steer": 14})), ["attn-steer-spike"])
        self.assertEqual(self.keys(part(yesterday={"steer": 4}, last7={"steer": 4})), [])  # Too few to tell.
        self.assertEqual(self.keys(part(yesterday={"steer": 5}, last7={"steer": 18})), [])  # Under twice the mean.

    def test_product_rules_are_everyone_s_and_the_reason_says_how_many_are_over(self):
        mine = part(last7={"active": 5, "other": (12, 12, 0)})
        theirs = part(last7={"active": 5, "other": (25, 25, 0)})
        rows = ab.proposals(ab.summary(mine, ab.Fleet()))
        self.assertEqual(rows, [])
        self.assertEqual(self.keys(mine, theirs), ["attn-ask-other"])
        [row] = ab.proposals(ab.summary(mine, self.fleet()))
        self.assertEqual(row["why"], "近 7 天全员标成“其他”的问题 37 道，看得出选没选推荐的 37 道里 100% 选了推荐项；"
                                     "2 人里 1 人各自也过线")
        self.assertEqual((row["scope"], row["value"], row["window"]), ("all", 37, {"from": "2026-12-09",
                                                                                   "to": "2026-12-15"}))

    def test_one_slow_machine_is_enough_to_ask_about_waiting(self):
        mine = part(last7={"active": 5, "answered": 50, "over": 0, "p90": 5.0})
        theirs = part(last7={"active": 5, "answered": 12, "over": 1, "p90": 41.5})
        self.assertEqual(ab.proposals(ab.summary(mine, ab.Fleet())), [])
        self.assertEqual(self.keys(mine, theirs), ["attn-ask-wait"])
        why = ab.proposals(ab.summary(mine, self.fleet()))[0]["why"]
        self.assertIn("同事0那边等待 P90 41.5 分钟", why)

    def test_when_this_machine_is_the_slowest_it_is_said_so_and_those_answering_are_counted(self):
        mine = part(last7={"active": 5, "answered": 12, "over": 2, "p90": 45.4})
        rooms_only = part(last7={"answered": 10, "over": 0, "p90": 3.0})  # Cards of its rooms alone, no task.
        self.archive("m-a", "同事甲", rooms_only)
        [row] = ab.proposals(ab.summary(mine, self.fleet()))
        self.assertIn("你这边等待 P90 45.4 分钟", row["why"])
        self.assertTrue(row["why"].endswith("；2 人里 1 人各自也过线"))
        [row] = ab.proposals(ab.summary(mine, ab.Fleet()))
        self.assertIn("（17%）；等待 P90 45.4 分钟", row["why"])

    def test_the_deploy_setting_is_this_machine_s_alone(self):
        theirs = part(last7={"active": 5, "deploy": (100, 100, 0)})
        self.assertEqual(self.keys(part(last7={"active": 5}), theirs), [])
        rows = ab.proposals(ab.summary(part(last7={"active": 5, "deploy": (20, 20, 0)}), self.fleet()))
        self.assertEqual([(row["key"], row["scope"], row["value"]) for row in rows], [("attn-ask-deploy", "local", 20)])
        self.assertIn("只看你自己的", rows[0]["why"])

    def test_all_six_in_order_each_a_feature_the_card_takes(self):
        local = part(yesterday={"steer": 9},
                     last7={"active": 50, "other": (30, 30, 0), "answered": 20, "over": 5, "p90": 40.0, "lt2m": 40,
                            "steer": 14,
                            "harness": {"agy": (300, 60), "claude": (900, 30)}, "deploy": (25, 25, 0)})
        rows = ab.proposals(ab.summary(local, ab.Fleet()))
        self.assertEqual([row["key"] for row in rows], ["attn-ask-other", "attn-ask-wait", "attn-followup-fast",
                                                        "attn-steer-spike", "attn-harness-agy", "attn-ask-deploy"])
        for row in rows:
            self.assertTrue(hs.KEY.fullmatch(row["key"]))
            self.assertLessEqual(len(row["title"]), hs.TITLE_CHARS)
            self.assertLessEqual(len(row["why"]), hs.NOTE_CHARS)
            self.assertEqual(sorted(row), ["key", "metric", "scope", "title", "value", "why", "window"])


class BriefingTest(Case):
    def setUp(self):
        super().setUp()
        self.report = hs.scan(hs.Places(state_dir=self.state), now=NOW)
        self.report["attention"] = part(yesterday={"steer": 9},
                                        last7={"active": 50, "other": (30, 30, 0), "lt2m": 40, "steer": 14})

    def test_the_first_goes_onto_the_card_the_rest_to_pick_from_none_fixed_without_asking(self):
        out = hs.briefing(self.report, now=NOW)
        self.assertEqual([row["key"] for row in out["today_features"]], ["attn-ask-other"])
        self.assertEqual([row["key"] for row in out["attention_candidates"]],
                         ["attn-followup-fast", "attn-steer-spike"])
        self.assertFalse(any(row["key"].startswith("attn-") for row in out["today_bugs"]))
        self.assertEqual(out["attention"]["scope"], "local")
        parsed = db.parse(json.loads(json.dumps(out, ensure_ascii=False)))  # As the Bridge reads the day's file.
        self.assertEqual([(f.key, f.title) for f in parsed.features], [("attn-ask-other", ab.TITLES[ab.ASK_OTHER])])
        self.assertEqual(parsed.fixing, ())

    def test_a_proposal_cooling_is_not_made_again_and_the_next_goes_first(self):
        ledger = hs.Ledger(items=(hs.Cooled(key="attn-ask-other", title=ab.TITLES[ab.ASK_OTHER], status="skipped",
                                            updated_at=NOW - 86400, expires_at=NOW + 13 * 86400,
                                            briefing_id="2026-12-15"),))
        out = hs.briefing(self.report, ledger, now=NOW)
        self.assertEqual([row["key"] for row in out["today_features"]], ["attn-followup-fast"])
        self.assertEqual([row["key"] for row in out["attention_candidates"]], ["attn-steer-spike"])
        self.assertIn({"key": "attn-ask-other", "title": ab.TITLES[ab.ASK_OTHER], "status": "skipped",
                       "until": hs.local_iso(NOW + 13 * 86400)}, out["cooled"])
        expired = hs.Ledger(items=(hs.Cooled(key="attn-ask-other", title="x", status="skipped",
                                             updated_at=NOW - 15 * 86400, expires_at=NOW - 86400,
                                             briefing_id="2026-12-01"),))
        self.assertEqual(hs.briefing(self.report, expired, now=NOW)["today_features"][0]["key"], "attn-ask-other")

    def test_without_the_ledger_none_goes_onto_the_card(self):
        out = hs.briefing(self.report, hs.Ledger(loaded=False, notes=("cooldown.json 读不出",)), now=NOW)
        self.assertEqual(out["today_features"], [])
        self.assertEqual([row["key"] for row in out["attention_candidates"]],
                         ["attn-ask-other", "attn-followup-fast", "attn-steer-spike"])
        self.assertIn("冷却记录读不出，今天的提案都留在候选里，没放上日报", out["attention"]["notes"])

    def test_nothing_to_propose_leaves_the_features_to_the_drafting_step(self):
        self.report["attention"] = part()
        out = hs.briefing(self.report, now=NOW)
        self.assertEqual((out["today_features"], out["attention_candidates"]), ([], []))

    def test_a_report_without_the_part_or_with_one_of_another_shape(self):
        del self.report["attention"]
        out = hs.briefing(self.report, now=NOW)
        self.assertNotIn("attention", out)
        self.report["attention"] = {"version": 99}
        out = hs.briefing(self.report, now=NOW)
        self.assertNotIn("attention", out)
        self.assertIn("人参与率的计数格式不对（人参与率的版本不对），日报没带这一段，也没出提案", out["health"]["notes"])

    def test_the_other_machines_are_in_everyone_s(self):
        self.archive("m-x", "同事甲", part(last7={"active": 50, "touched": 10}))
        out = hs.briefing(self.report, now=NOW, fleet=self.fleet())
        self.assertEqual((out["attention"]["scope"], out["attention"]["last7"]["active"]), ("all", 100))


class ReviewTest(Case):
    def approved(self, key, day, status="approved"):
        at = dt.datetime.fromisoformat(f"{day}T10:05:00+08:00").timestamp()
        return hs.Cooled(key=key, title=ab.TITLES.get(key, key), status=status, updated_at=at,
                         expires_at=at + 14 * 86400, briefing_id=day)

    def proposed(self, day, key, value, scope="local"):
        folder = self.state / hs.BRIEFINGS
        folder.mkdir(exist_ok=True)
        (folder / f"{day}.json").write_text(json.dumps({"date": day, "today_features": [
            {"key": key, "title": "t", "why": "", "scope": scope, "metric": "m", "value": value,
             "window": {"from": "2026-11-30", "to": "2026-12-06"}}]}))

    def outcomes(self, *items, previous=None, local=None):
        ledger = hs.Ledger(items=items)
        report = hs.scan(hs.Places(state_dir=self.state), now=NOW)
        report["attention"] = local or part(last7={"active": 10, "other": (8, 4, 4)})
        out = hs.briefing(report, ledger, previous, NOW, past=hs.approval_briefings(self.state, ledger, NOW))
        return {row["key"]: row for row in out["previous_outcomes"]}

    def test_seven_whole_days_after_it_was_approved_before_and_after_are_compared(self):
        self.proposed("2026-12-07", "attn-ask-other", 68)
        row = self.outcomes(self.approved("attn-ask-other", "2026-12-07"))["attn-ask-other"]
        self.assertEqual((row["kind"], row["status"]), ("feature", "approved"))
        self.assertEqual(row["review"], {"metric": "标成其他的问题（道）", "approved_on": "2026-12-07", "days": 9,
                                         "before": 68, "before_window": {"from": "2026-11-30", "to": "2026-12-06"},
                                         "after": 8, "after_window": {"from": "2026-12-09", "to": "2026-12-15"},
                                         "note": ""})

    def test_until_then_it_waits_and_says_how_many_days(self):
        self.proposed("2026-12-15", "attn-ask-other", 68)
        previous = {"today_features": [{"key": "attn-ask-other", "title": ab.TITLES[ab.ASK_OTHER]}]}
        rows = self.outcomes(self.approved("attn-ask-other", "2026-12-15"), previous=previous)
        self.assertEqual(len(rows), 1)
        review = rows["attn-ask-other"]["review"]
        self.assertEqual((review["before"], review["after"], review["note"]), (68, None, "开工第 1 天，满 7 个整天后再比"))
        self.proposed("2026-12-09", "attn-ask-other", 68)
        review = self.outcomes(self.approved("attn-ask-other", "2026-12-09"))["attn-ask-other"]["review"]
        self.assertEqual((review["after"], review["note"]), (None, "开工第 7 天，满 7 个整天后再比"))
        self.proposed("2026-12-08", "attn-ask-other", 68)  # The 8th day: 12-09 to 12-15 all came after it.
        review = self.outcomes(self.approved("attn-ask-other", "2026-12-08"))["attn-ask-other"]["review"]
        self.assertEqual((review["after"], review["note"]), (8, ""))

    def test_only_approved_ones_of_its_own_within_two_weeks(self):
        self.proposed("2026-12-07", "attn-ask-other", 68)
        self.proposed("2026-12-01", "attn-followup-fast", 50)
        rows = self.outcomes(self.approved("attn-ask-other", "2026-12-07", status="skipped"),
                             self.approved("attn-followup-fast", "2026-12-01"),
                             self.approved("log-x", "2026-12-07"))
        self.assertEqual(rows, {})
        self.assertEqual(hs.approval_briefings(self.state, hs.Ledger(items=(
            self.approved("attn-followup-fast", "2026-12-02"),)), NOW), {})  # 14 days: looked back on, no briefing.

    def test_without_the_day_s_number_or_of_another_scope_it_says_so(self):
        review = self.outcomes(self.approved("attn-ask-other", "2026-12-07"))["attn-ask-other"]["review"]
        self.assertEqual((review["before"], review["note"]), (None, "开工那天的日报里没找到当时的数"))
        self.proposed("2026-12-07", "attn-ask-other", 68, scope="all")
        review = self.outcomes(self.approved("attn-ask-other", "2026-12-07"))["attn-ask-other"]["review"]
        self.assertEqual((review["before"], review["after"], review["note"]), (68, None, "当时按全员算、今天只有本机"))

    def test_a_proposal_of_another_s_or_a_rule_to_come_is_left_alone(self):
        keys = ("attn-custom-agent-proposal", "attn-future-rule", "attn-harness-", "attn-harness-?", "attn-harness-A/B")
        for key in keys:
            self.proposed("2026-12-07", key, 5)
        rows = self.outcomes(*(self.approved(key, "2026-12-07") for key in keys))
        self.assertEqual(rows, {})
        found = ab.summary(part(), ab.Fleet())
        self.assertEqual([ab.measure(key, found) for key in keys], [None] * len(keys))
        self.assertEqual([ab.known(key) for key in (*keys, "attn-harness-agy", "attn-ask-other")],
                         [False] * len(keys) + [True, True])

    def test_a_number_that_is_none_is_no_number_and_a_harness_not_run_says_so(self):
        for at, value in enumerate((float("nan"), float("inf"), None, True, "3")):
            with self.subTest(value):
                self.proposed("2026-12-07", "attn-ask-other", value)
                review = self.outcomes(self.approved("attn-ask-other", "2026-12-07"))["attn-ask-other"]["review"]
                self.assertEqual((review["before"], review["note"]), (None, "开工那天的日报里没找到当时的数"))
        self.proposed("2026-12-07", "attn-harness-agy", 9.5)
        review = self.outcomes(self.approved("attn-harness-agy", "2026-12-07"))["attn-harness-agy"]["review"]
        self.assertEqual((review["before"], review["after"], review["note"]),
                         (9.5, None, "近 7 天没跑这个 Harness，没法对比"))
        self.assertNotIn("NaN", json.dumps(self.outcomes(self.approved("attn-ask-other", "2026-12-07"))))

    def test_the_deploy_setting_is_compared_on_this_machine_whatever_the_scope(self):
        self.proposed("2026-12-07", "attn-ask-deploy", 30, scope="local")
        self.archive("m-x", "同事甲", part(last7={"active": 1, "deploy": (40, 40, 0)}))
        ledger = hs.Ledger(items=(self.approved("attn-ask-deploy", "2026-12-07"),))
        report = hs.scan(hs.Places(state_dir=self.state), now=NOW)
        report["attention"] = part(last7={"active": 1, "deploy": (6, 6, 0)})
        out = hs.briefing(report, ledger, None, NOW, fleet=self.fleet(),
                          past=hs.approval_briefings(self.state, ledger, NOW))
        [row] = out["previous_outcomes"]
        self.assertEqual((row["review"]["before"], row["review"]["after"]), (30, 6))


class ScriptTest(Case):
    def test_the_briefing_reads_the_archive_under_the_data_home_and_the_day_it_was_approved(self):
        self.archive("m-x", "同事甲", part(last7={"active": 5, "touched": 1}))
        out = io.StringIO()
        with mock.patch.object(script.time, "time", return_value=NOW), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(script.main(["--state-dir", str(self.state), "--data-home", str(self.home), "--json"]), 0)
        found = json.loads(out.getvalue())
        self.assertEqual((found["attention"]["scope"], found["attention"]["members"][0]["name"]), ("all", "同事甲"))
        self.assertEqual(found["attention_candidates"], [])


if __name__ == "__main__":
    unittest.main()
