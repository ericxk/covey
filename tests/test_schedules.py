"""周期任务 (COVEY_SCHEDULES, app/panels/schedules.py, core/schedules.py): 到点回来看 made to repeat. A rule said in words and its next time
(工作日 09:00 · 下一次 11-30 周一 09:00); at each time one turn of the butler (whatever session it has then), which decides who does
it: itself, a new topic, a topic on the same matter or a project's lead; the time skipped, and why, while the turn before it or one
it handed on has not ended; only the last time run after the Bridge was down; the web page's two operations and the butler's two
tools. Before T991 only a one-off 到点回来看 existed and a daily job was a revisit asked for again each time (T252); T991's first
round had the owner pick who does it (the butler or a topic), which the owner said the model should decide (11-29)."""
from __future__ import annotations

import datetime
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_butler import CHAT as MAIN_CHAT, ButlerUnifiedCase
from test_web_sync import CHAT as WEB_CHAT, WebCase

from covey.app.panels import schedules
from covey.app.web.web_settings import page_ops
from covey.core import butler, butler_tool_specs, projects, turn_source, web_sync
from covey.core import schedules as records
from covey.core.butler import mcp_config
from covey.core.jobs import upsert_job_record
from covey.core.quiet_hours import ZONE
from covey.core.topics import message_topic

CHAT, OWNER = "oc_owner", "ou_owner"
TOPIC = "a1" * 16
OTHER = "b2" * 16


def at(text) -> float:
    """``2026-11-29 11:48`` in UTC+8 as seconds."""
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=ZONE).timestamp()


def rule(every, at_="09:00", days=None, hours=None):
    return records.rule_of({"every": every, "at": at_, **({"days": days} if days is not None else {}),
                            **({"hours": hours} if hours is not None else {})})


class RuleTest(unittest.TestCase):
    def test_a_rule_is_checked_and_said_in_words(self):
        self.assertEqual(rule("workday"), {"every": "workday", "at": "09:00", "days": [], "hours": 0})
        self.assertEqual(records.rule_of({"every": "day", "at": "9:05"})["at"], "09:05")
        self.assertEqual(rule("week", days=[5, 1, 3, 3])["days"], [1, 3, 5])
        words = {("day",): "每天 09:00", ("workday",): "工作日 09:00", ("week", (1, 2, 3, 4, 5)): "工作日 09:00",
                 ("week", tuple(range(1, 8))): "每天 09:00", ("week", (6, 7)): "周末 09:00",
                 ("week", (1, 3, 5)): "每周一、三、五 09:00", ("week", (7,)): "每周日 09:00"}
        for key, said in words.items():
            self.assertEqual(records.text(rule(key[0], days=list(key[1]) if len(key) > 1 else None)), said, key)
        self.assertEqual(records.text(rule("hours", hours=2)), "每天 09:00 起每 2 小时")
        for bad in (None, {"every": "month", "at": "09:00"}, {"every": "day", "at": "24:00"}, {"every": "day", "at": "9点"},
                    {"every": "week", "at": "09:00"}, {"every": "week", "at": "09:00", "days": [0]},
                    {"every": "week", "at": "09:00", "days": [True]}, {"every": "hours", "at": "09:00", "hours": 13},
                    {"every": "hours", "at": "09:00"}):
            self.assertIsInstance(records.rule_of(bad), str, bad)

    def test_the_next_time_is_strictly_later_in_utc_plus_eight(self):
        cases = [(rule("workday"), "2026-11-29 11:48", "2026-11-30 09:00"),  # A Sunday: the next is Monday.
                 (rule("day"), "2026-11-29 08:00", "2026-11-29 09:00"),
                 (rule("day"), "2026-11-29 09:00", "2026-11-30 09:00"),
                 (rule("week", "18:30", days=[1, 3, 5]), "2026-11-27 19:00", "2026-11-30 18:30"),
                 (rule("hours", hours=2), "2026-11-29 10:30", "2026-11-29 11:00"),
                 (rule("hours", hours=2), "2026-11-29 23:30", "2026-11-30 09:00"),
                 (rule("hours", hours=2), "2026-11-29 05:00", "2026-11-29 09:00")]
        for found, now, wanted in cases:
            self.assertEqual(records.next_after(found, at(now)), at(wanted), (found, now))
        self.assertEqual(records.latest(rule("workday"), at("2026-11-29 11:48")), at("2026-11-27 09:00"))
        self.assertEqual(records.latest(rule("day"), at("2026-11-29 09:00")), at("2026-11-29 09:00"))
        self.assertEqual(records.between(rule("day"), at("2026-11-26 09:00"), at("2026-11-29 09:00")), 3)
        self.assertEqual(records.when(at("2026-11-30 09:00"), at("2026-11-29 11:48")), "明天 09:00")
        self.assertEqual(records.when(at("2026-12-01 09:00"), at("2026-11-29 11:48")), "12-01 周二 09:00")
        self.assertEqual(records.when(at("2026-11-29 18:00"), at("2026-11-29 11:48")), "今天 18:00")
        self.assertEqual(records.when(at("2026-11-28 09:00"), at("2026-11-29 11:48")), "昨天 09:00")


class Case(unittest.TestCase):
    """The schedules of chat CHAT over a temporary state directory; the butler's app and its line are mocks."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {records.SWITCH: "1", projects.ENV: "1"}))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, origin={"title": "订单库迁移"}, harness_id="claude")
        self.logs = []
        self.root = butler.butler_topic_id(CHAT)
        self.enqueued = []
        base = SimpleNamespace(profile="prof", state_dir=self.state)

        def enqueue(ctx, text, chat, message, **kwargs):
            self.enqueued.append((ctx.topic_id, text, chat, message, kwargs))
            return SimpleNamespace(message_id=message)

        def app(name):
            return SimpleNamespace(
                spec=SimpleNamespace(name=name), harness=SimpleNamespace(context=base),
                submission=SimpleNamespace(
                    precheck=lambda *a, **k: "",
                    event_context=lambda context, event: SimpleNamespace(
                        topic_id=message_topic(self.state, event["chat_id"], event["message_id"]),
                        history_path=self.state / "history.jsonl"),
                    enqueue_chat_job=enqueue))
        self.apps = {"claude": app("claude"), "codex": app("codex")}
        self.app_for = mock.Mock(return_value=self.apps["claude"])
        self.keep = mock.Mock(return_value="claude")
        self.send_text = mock.Mock(return_value="om_line")
        runtime = SimpleNamespace(log=self.logs.append, owner_open_id=OWNER, shutdown=SimpleNamespace(wait=lambda s: True))
        self.feature = schedules.Schedules(runtime, SimpleNamespace(apps=self.apps, default="claude"),
                                           SimpleNamespace(send_text=self.send_text), SimpleNamespace(safe_key=lambda key: key),
                                           SimpleNamespace(app_for=self.app_for, keep_topic=self.keep))
        self.ctx = SimpleNamespace(state_dir=self.state)

    def made(self, every="workday", now=None, **payload):
        said = schedules.save(self.state, CHAT, {"title": "晨会前看 CI", "prompt": "看 main 的 CI，红了找出是哪个提交",
                                                 "rule": {"every": every, "at": "09:00", **payload}},
                              by="web", now=now or at("2026-11-29 11:48"))
        [record] = records.records(self.state, CHAT)
        return said, record

    def tick(self, now):
        self.feature.tick(self.ctx, now=at(now) if isinstance(now, str) else now)

    def record(self, record):
        return records.read(self.state, record["id"])

    def handed(self, key, topic=TOPIC, status="running", message="om_line"):
        """A turn the butler handed on from the schedule's line ``message`` (a relay, its origin that line)."""
        source = turn_source.make(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": message})
        upsert_job_record(self.state, key, status=status, topic_id=topic, chat_id=CHAT, message_id=key, turn_source=source)


class SetTest(Case):
    def test_set_changed_turned_off_and_on_and_removed(self):
        said, record = self.made()
        self.assertEqual(said, "已创建：工作日 09:00，下次执行 明天 09:00")
        self.assertEqual((record["next_at"], record["created_by"], "target" in record), (at("2026-11-30 09:00"), "web", False))
        now = at("2026-11-29 12:00")
        self.assertEqual(schedules.save(self.state, CHAT, {"id": record["id"], "enabled": False}, by="web", now=now), "已停用")
        self.assertIsNone(self.record(record)["next_at"])
        self.assertEqual(schedules.save(self.state, CHAT, {"id": record["id"], "enabled": True}, by="web", now=now),
                         "已启用，下一次 明天 09:00")
        said = schedules.save(self.state, CHAT, {"id": record["id"], "rule": {"every": "week", "at": "18:30", "days": [3]}},
                              by="web", now=now)
        self.assertEqual(said, "已保存：每周三 18:30，下一次 12-02 周三 18:30")
        self.assertEqual(schedules.remove(self.state, CHAT, record["id"]), "已删除周期任务「晨会前看 CI」")
        self.assertEqual(schedules.remove(self.state, CHAT, record["id"]), "这个周期任务已经没有了")
        with self.assertRaisesRegex(ValueError, "找不到"):
            schedules.save(self.state, CHAT, {"id": record["id"], "enabled": True}, by="web")

    def test_who_does_it_is_not_asked_and_an_older_pages_target_is_taken_and_not_kept(self):
        base = {"title": "x", "prompt": "y", "rule": {"every": "day", "at": "09:00"}}
        schedules.save(self.state, CHAT, {**base, "target": TOPIC}, by="web")  # A page before the second round sends it.
        [record] = records.records(self.state, CHAT)
        self.assertNotIn("target", record)

    def test_what_may_not_be_set_is_refused_and_nothing_is_written(self):
        base = {"title": "x", "prompt": "y", "rule": {"every": "day", "at": "09:00"}}
        for change, why in (({"title": " "}, "标题"), ({"prompt": "y" * 2001}, "2000"), ({"rule": {"every": "day"}}, "HH:MM"),
                            ({"extra": 1}, "不支持")):
            with self.assertRaisesRegex(ValueError, why):
                schedules.save(self.state, CHAT, {**base, **change}, by="web")
        with self.assertRaisesRegex(ValueError, "新建需填写要做的事"):
            schedules.save(self.state, CHAT, {k: v for k, v in base.items() if k != "prompt"}, by="web")
        with mock.patch.object(butler, "enabled", return_value=False):
            with self.assertRaisesRegex(ValueError, "管家未开启"):
                schedules.save(self.state, CHAT, base, by="web")
        with mock.patch.object(records, "COUNT", 0):
            with self.assertRaisesRegex(ValueError, "最多"):
                schedules.save(self.state, CHAT, base, by="web")
        self.assertEqual(records.records(self.state), [])


class FireTest(Case):
    def test_at_its_time_a_line_at_the_top_level_and_a_turn_of_the_butler_that_decides_who_does_it(self):
        _, record = self.made()
        self.tick("2026-11-30 08:59")
        self.send_text.assert_not_called()
        self.tick("2026-11-30 09:00")
        (profile, chat, line, key), _ = self.send_text.call_args
        self.assertEqual((profile, chat), ("prof", CHAT))
        self.assertEqual(line, "⏰ 周期任务「晨会前看 CI」到点了（工作日 09:00）：看 main 的 CI，红了找出是哪个提交")
        self.assertEqual(key, f"schedule-{record['id']}-{int(at('2026-11-30 09:00'))}")
        [(topic, shown, chat, message, kwargs)] = self.enqueued
        self.assertEqual((topic, shown, chat, message, kwargs["sender_id"]), (self.root, line, CHAT, "om_line", OWNER))
        prompt = kwargs["prompt_content"]
        self.assertIn("[Bridge 周期任务]", prompt)
        self.assertIn("看 main 的 CI，红了找出是哪个提交", prompt)
        self.assertIn("之前的对话可能看不到", prompt)
        for way in ("自己答", "topic_start", "topic_send", "project_send"):  # The butler decides: the four ways are named.
            self.assertIn(way, prompt)
        self.assertNotIn("指定过交给", prompt)
        source = kwargs["source"]
        self.assertEqual((source["kind"], source["asserted_by"], source["level"]), (turn_source.SCHEDULE, "owner", "agent"))
        behavior = turn_source.behavior({"turn_source": source})
        self.assertEqual((behavior.owner_words, behavior.answers_questions, behavior.joinable, behavior.own_delivery),
                         (False, False, False, True))
        self.assertEqual(turn_source.refusal({"turn_source": source}), "")
        saved = self.record(record)
        self.assertEqual((saved["next_at"], saved["current"]["message"], saved["runs"][0]["state"], saved["runs"][0]["message"]),
                         (at("2026-12-01 09:00"), "om_line", records.FIRED, "om_line"))
        self.assertFalse(saved["runs"][0]["late"])
        self.tick("2026-11-30 09:01")
        self.assertEqual(self.send_text.call_count, 1)  # Once a time.

    def test_the_butler_of_the_chat_when_the_time_comes_whatever_session_or_harness_it_has_then(self):
        """管家换会话、换 Harness: the record names no session, job or Harness; the butler's app and topic.json are read when
        the time comes (Butler.app_for, keep_topic), so the turn goes to the butler as it is then."""
        _, record = self.made()
        self.assertFalse({"target", "session", "harness"} & set(record))
        self.tick("2026-11-30 09:00")
        self.keep.return_value = "codex"  # The butler went on with a new session on another Harness.
        upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.send_text.return_value = "om_line2"
        self.tick("2026-12-01 09:00")
        self.assertEqual([entry[3] for entry in self.enqueued], ["om_line", "om_line2"])
        self.assertEqual(self.enqueued[1][0], self.root)
        self.assertEqual(self.keep.call_count, 2)
        self.assertEqual(message_topic(self.state, CHAT, "om_line2"), self.root)

    def test_a_time_whose_turn_before_has_not_ended_is_skipped_and_says_why(self):
        _, record = self.made()
        self.tick("2026-11-30 09:00")
        upsert_job_record(self.state, "om_line", status="running", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.tick("2026-12-01 09:00")
        self.assertEqual(self.send_text.call_count, 1)
        saved = self.record(record)
        self.assertEqual((saved["runs"][0]["state"], saved["next_at"]), (records.SKIPPED, at("2026-12-02 09:00")))
        self.assertEqual(saved["runs"][0]["why"], "上一次（昨天 09:00）还没跑完，这一次跳过")
        upsert_job_record(self.state, "om_line", status="waiting_user")
        self.tick("2026-12-02 09:00")
        self.assertIn("在等你", self.record(record)["runs"][0]["why"])
        upsert_job_record(self.state, "om_line", status="running")  # Answered: it ran on and ended.
        upsert_job_record(self.state, "om_line", status="done")
        self.send_text.return_value = "om_line3"
        self.tick("2026-12-03 09:00")
        self.assertEqual(self.send_text.call_count, 2)
        view = schedules.item(self.state, self.record(record), at("2026-12-03 09:01"))  # No job record yet: queued.
        self.assertEqual([run["state"] for run in view["runs"]], ["queued", "skipped", "skipped", "done"])

    def test_a_turn_the_butler_handed_on_still_open_skips_the_time_too_and_the_page_says_where(self):
        _, record = self.made()
        self.tick("2026-11-30 09:00")
        upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.handed("om_handed")  # The butler gave it to T12, which still works on it.
        shown = schedules.item(self.state, self.record(record), at("2026-11-30 09:30"))
        self.assertEqual((shown["running"], shown["runs"][0]["state"], shown["runs"][0]["why"]), (True, "running", "交给 T12 在做"))
        self.tick("2026-12-01 09:00")
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.record(record)["runs"][0]["why"], "上一次（昨天 09:00）交给 T12 的那一轮还没跑完，这一次跳过")
        upsert_job_record(self.state, "om_handed", status="done")
        self.send_text.return_value = "om_line2"
        self.tick("2026-12-02 09:00")
        self.assertEqual(self.send_text.call_count, 2)
        self.handed("om_other", message="om_elsewhere")  # Handed on from another message: not this schedule's.
        upsert_job_record(self.state, "om_line2", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line2")
        self.assertEqual(schedules.unfinished(self.state, self.record(record), at("2026-12-02 10:00")), "")

    def test_one_set_before_naming_a_topic_goes_to_the_butler_with_that_topic_as_a_hint(self):
        """Compatibility: a schedule of T991's first round with ``target`` a topic (and a topic's ``held``) is not lost."""
        _, record = self.made()
        records.change(self.state, record["id"], lambda data: {**data, "target": {"kind": "topic", "topic_id": TOPIC},
                                                               "held": {"at": 1.0, "why": "话题在忙"}})
        self.tick("2026-11-30 09:00")
        [(topic, _, _, _, kwargs)] = self.enqueued
        self.assertEqual(topic, self.root)
        self.assertIn("设这个周期任务时指定过交给 T12「订单库迁移」", kwargs["prompt_content"])
        self.assertNotIn("held", self.record(record))
        self.assertEqual(schedules.item(self.state, self.record(record), time.time())["target"]["key"], "butler")
        with mock.patch.object(schedules, "ordinary", return_value=False):  # That topic is a project's now: no hint.
            self.assertEqual(schedules.pinned(self.state, self.record(record)), "")

    def test_after_the_bridge_was_down_only_the_last_time_is_run_and_the_turn_is_told(self):
        _, record = self.made(every="day", now=at("2026-11-26 08:00"))
        self.tick("2026-11-29 11:48")  # Down since the 26th: the 26th, 27th and 28th were missed; the 29th 09:00 is run.
        self.assertEqual(self.send_text.call_count, 1)
        saved = self.record(record)
        run = saved["runs"][0]
        self.assertEqual((run["at"], run["late"], run["missed"]), (at("2026-11-29 09:00"), True, 3))
        self.assertEqual(saved["next_at"], at("2026-11-30 09:00"))
        prompt = self.enqueued[0][4]["prompt_content"]
        self.assertIn("本该 今天 09:00 跑，Covey 那时停着，这是补的一次；之前还错过 3 次，没有补。", prompt)

    def test_a_line_not_sent_fails_the_run_and_is_never_sent_again(self):
        _, record = self.made()
        self.send_text.return_value = ""
        with mock.patch("covey.feishu.transport.last_failure", return_value=SimpleNamespace(ambiguous=False)):
            self.tick("2026-11-30 09:00")
        saved = self.record(record)
        self.assertEqual((saved["runs"][0]["state"], saved["runs"][0]["why"], saved["current"]), (records.FAILED, "提醒消息没发出去", {}))
        self.tick("2026-11-30 09:10")
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.enqueued, [])

    def test_with_the_butler_off_the_time_is_skipped(self):
        _, record = self.made()
        with mock.patch.object(butler, "enabled", return_value=False):
            self.tick("2026-11-30 09:00")
            self.assertEqual(schedules.view(self.state, CHAT, time.time()), {"on": False})
        self.assertIn("管家没开", self.record(record)["runs"][0]["why"])
        self.send_text.assert_not_called()

    def test_the_switch_off_reads_nothing(self):
        self.made()
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            self.assertEqual(self.feature.threads(), ())
            self.tick("2026-11-30 09:00")
            self.assertEqual(schedules.view(self.state, CHAT, time.time()), {"on": False})
            with self.assertRaisesRegex(ValueError, "未开启"):
                schedules.save(self.state, CHAT, {"id": "00000000", "enabled": False}, by="web")
        self.send_text.assert_not_called()


class ButlerToolTest(Case):
    def env(self):
        return SimpleNamespace(state_dir=self.state, chat=lambda: CHAT)

    def call(self, name, **args):
        return schedules.TOOLS[name](self.env(), SimpleNamespace(args=args))

    def test_the_butler_sets_lists_changes_and_removes_one(self):
        answer = self.call("schedule_set", title="周报", prompt="交给 T12：汇总本周订单库迁移的进展发给我", every="week",
                           at="17:00", days=[5], target="T12")  # An older session's target: not kept.
        self.assertTrue(answer["ok"], answer)
        self.assertIn("每周五 17:00", answer["text"])
        self.assertIn("到点交给你判断怎么做", answer["text"])
        [record] = records.records(self.state, CHAT)
        self.assertEqual((record["created_by"], "target" in record), ("butler", False))
        listed = self.call("schedules_list")["text"]
        self.assertIn(f"{record['id']} · 周报 · 每周五 17:00 · 下一次 ", listed)
        self.assertNotIn("交给 管家", listed)
        self.assertTrue(self.call("schedule_set", id=record["id"], at="16:30")["ok"])
        self.assertEqual(records.read(self.state, record["id"])["rule"]["at"], "16:30")
        self.assertFalse(self.call("schedule_set", id=record["id"], every="week", days=[])["ok"])
        self.assertIn("已删除", self.call("schedule_set", id=record["id"], remove=True)["text"])
        self.assertEqual(self.call("schedules_list")["text"], "还没有周期任务。")

    def test_listed_to_the_butler_unless_the_switch_is_off_and_handed_on_to_its_server(self):
        names = [tool["name"] for tool in butler_tool_specs.listed({})]
        self.assertIn("schedule_set", names)
        self.assertNotIn("schedule_set", [tool["name"] for tool in butler_tool_specs.listed({records.SWITCH: "0"})])
        self.assertNotIn("schedule_set", [tool["name"] for tool in butler_tool_specs.listed({butler_tool_specs.LEAD_ENV: "p1"})])
        tool = next(tool for tool in butler_tool_specs.listed({}) if tool["name"] == "schedule_set")
        self.assertIn("到点那一轮看不到现在的对话", tool["description"])
        self.assertIn("再决定自己答或派活", tool["description"])
        self.assertNotIn("target", tool["input_schema"]["properties"])
        self.assertIn("schedule_set", butler_tool_specs.SECONDARY)
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            env = mcp_config(Path("/absolute/release"), self.state, "k", "python3")["mcpServers"]["bridge"]["env"]
        self.assertEqual(env[records.SWITCH], "0")


class PageTest(WebCase):
    """The ``schedules`` item and the two operations of the page (data contract v48)."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {records.SWITCH: "1"}))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"

    def pushed(self):
        return [each for batch in self.web.upserts for each in batch["items"] if each["key"] == "schedules"]

    def save(self, payload, op="o1"):
        return self.sync.ops.run({"kind": "schedule_save", "op_id": op, "payload": payload})

    def test_set_from_the_page_pushed_then_turned_off_and_removed(self):
        self.assertIn("schedule_save", web_sync.KINDS)
        self.assertIn("schedules", web_sync.SETTINGS_KEYS)
        self.assertIn("schedule_remove", page_ops())
        self.assertEqual(self.sync.push_schedules(WEB_CHAT, full=True), 0)  # None ever: nothing pushed, the page draws it empty.
        state, message = self.save({"title": "晨会前看 CI", "prompt": "看 CI", "rule": {"every": "workday", "at": "09:00"}})
        self.assertEqual(state, "done")
        self.assertTrue(message.startswith("已创建：工作日 09:00，下次执行 "), message)
        self.assertEqual(self.save({"title": "旧页面", "prompt": "看 CI", "target": "butler",  # A page before the second round.
                                    "rule": {"every": "day", "at": "10:00"}}, "o0")[0], "done")
        self.assertEqual(self.sync.push_schedules(WEB_CHAT), 1)
        items = self.pushed()[-1]["data"]["items"]
        item = next(each for each in items if each["title"] == "晨会前看 CI")
        self.assertEqual((item["rule_text"], item["target"], item["enabled"], item["runs"]),
                         ("工作日 09:00", {"key": "butler", "label": "管家", "gone": False}, True, []))
        self.assertEqual(self.pushed()[-1]["data"]["limits"]["prompt"], 2000)
        self.assertEqual(self.save({"id": item["id"], "enabled": False}, "o2"), ("done", "已停用"))
        for each, op in zip(items, ("o3", "o4")):
            self.assertEqual(self.sync.ops.run({"kind": "schedule_remove", "op_id": op, "payload": {"id": each["id"]}})[0], "done")
        self.assertEqual(self.sync.push_schedules(WEB_CHAT), 1)
        self.assertEqual(self.pushed()[-1]["data"]["items"], [])
        self.assertNotIn("targets", self.pushed()[-1]["data"])

    def test_the_owners_alone_without_topic_or_project_and_listed_only_with_the_switch_and_the_butler_on(self):
        self.runtime.owner_open_id = "ou_someone_else"
        self.assertEqual(self.save({"id": "00000000", "enabled": False}), ("failed", "只有机器人的使用者能改周期任务"))
        self.runtime.owner_open_id = "ou_owner"
        self.assertEqual(self.sync.ops.run({"kind": "schedule_save", "op_id": "o", "topic_key": "t1", "payload": {}})[0], "failed")
        self.assertEqual(self.sync.ops.run({"kind": "schedule_remove", "op_id": "o4", "payload": {"id": "zz"}})[0], "failed")
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            self.assertNotIn("schedule_save", page_ops())
            self.assertEqual(self.sync.push_schedules(WEB_CHAT, full=True), 0)  # Never pushed: nothing to take back.
        with mock.patch.object(butler, "enabled", return_value=False):
            self.assertNotIn("schedule_save", page_ops())  # Each turn is the butler's to route.

    def test_quiet_schedule_round_trips_through_web_op_and_push(self):
        state, _ = self.save({
            "title": "网页静默巡检",
            "prompt": "巡检服务状态",
            "rule": {"every": "day", "at": "04:00"},
            "quiet": True,
        }, "oq1")
        self.assertEqual(state, "done")
        self.assertEqual(self.sync.push_schedules(WEB_CHAT), 1)
        items = self.pushed()[-1]["data"]["items"]
        item = next(each for each in items if each["title"] == "网页静默巡检")
        self.assertIs(item["quiet"], True)
        state2, _ = self.save({"id": item["id"], "quiet": False}, "oq2")
        self.assertEqual(state2, "done")
        self.assertEqual(self.sync.push_schedules(WEB_CHAT), 1)
        item2 = next(each for each in self.pushed()[-1]["data"]["items"] if each["id"] == item["id"])
        self.assertIs(item2["quiet"], False)


class BridgeTest(ButlerUnifiedCase):
    """The Bridge as it runs: its ``schedules`` part sends the line and queues the butler's turn on it."""

    def test_the_butlers_turn_is_queued_on_the_line_with_its_source(self):
        self.enterContext(mock.patch.dict(os.environ, {records.SWITCH: "1"}))
        state = self.ctx.state_dir
        self.app.runtime.owner_open_id = "owner"
        self.app.runtime.access.remember_owner_chat(MAIN_CHAT)
        self.app.messenger.send_text = mock.Mock(return_value="om_line")
        schedules.save(state, MAIN_CHAT, {"title": "看 CI", "prompt": "看 main 的 CI",
                                          "rule": {"every": "day", "at": "09:00"}}, by="web", now=at("2026-11-29 08:00"))
        [record] = records.records(state, MAIN_CHAT)
        self.assertIn(self.app.schedules.name, [name for name, _ in self.app.schedules.threads()])
        self.app.schedules.tick(self.ctx, now=at("2026-11-29 09:00"))
        self.assertEqual(self.app.messenger.send_text.call_args.args[2], "⏰ 周期任务「看 CI」到点了（每天 09:00）：看 main 的 CI")
        turn = self.job_of("om_line")
        self.assertIsNotNone(turn)
        self.assertEqual((turn.topic_id, turn_source.kind(turn)), (butler.butler_topic_id(MAIN_CHAT), turn_source.SCHEDULE))
        self.assertEqual(records.read(state, record["id"])["runs"][0]["message"], "om_line")


class QuietScheduleTest(Case):
    """Quiet mode (``quiet=True``): no Feishu trigger line/card and silent completion unless checkpoint marks
    ``notify_user=True``, or the turn fails or waits on a question card."""

    def _make_delivery(self, job, turn, *, send_text=None, relay=None, questions=None):
        from support import make_context
        from covey.app.turns.turn_delivery import TurnDelivery

        cards = mock.Mock()
        cards.render_stream_final = lambda j, text, **kwargs: "✅ " + text
        cards.exceeds_stream_card_limit = lambda text: False
        cards.body_cut.return_value = False
        cards.streaming = True
        send_text = send_text if send_text is not None else mock.Mock(return_value="om_sent")
        relay = relay if relay is not None else mock.Mock()
        questions = questions if questions is not None else mock.Mock()
        questions.deliver_checkpoint_questions.return_value = True
        ctx = make_context(
            self.state,
            profile="prof",
            state_dir=self.state,
            topic_id=job.topic_id,
            reply_to_message_id=job.message_id,
            history_path=self.state / "history.jsonl",
        )
        runtime = SimpleNamespace(
            log=self.logs.append,
            owner_open_id=OWNER,
            access=SimpleNamespace(is_owner=lambda oid: oid == OWNER),
        )
        delivery = TurnDelivery(
            job, ctx, turn, prefix="p", cards=cards, runtime=runtime,
            artifacts=mock.Mock(), questions=questions, steering=mock.Mock(),
            record_job_state=mock.Mock(), send_text=send_text, relay=relay,
        )
        return delivery, send_text, relay, questions

    def _quiet_job(self, message_id, *, job_id=11, checkpoint_data=None, retry_of=""):
        from support import make_job
        from covey.core.state import write_json

        cp_path = self.state / "checkpoints" / f"{message_id}-{job_id}.json"
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(cp_path, checkpoint_data or {"phase": "完成巡检", "requires_user": False})
        job = make_job(
            job_id=job_id,
            chat_id=CHAT,
            topic_id=self.root,
            message_id=message_id,
            checkpoint_path=str(cp_path),
        )
        job.turn_source = turn_source.make(
            turn_source.SCHEDULE,
            asserted_by=turn_source.PARTY_OWNER,
            origin={"chat": CHAT, "topic": self.root},
        )
        if retry_of:
            job.retry_of = retry_of
        return job

    @staticmethod
    def _turn(status="done", *, verified=True, outcome_status="completed", text="巡检一切正常。"):
        return SimpleNamespace(
            status=status,
            status_message="" if status == "done" else "执行出错",
            final_text=text,
            verified_delivery=SimpleNamespace(text=text, fingerprint="fp1") if verified else None,
            verified_outcome=SimpleNamespace(
                status=outcome_status, notice=lambda: "", error_code="" if outcome_status == "completed" else "err"
            ) if verified else None,
            outcome=None if status == "done" else SimpleNamespace(error_code="root_failed", policy_event=None),
            allow_resume=True,
        )

    def test_quiet_defaults_false_validates_type_and_round_trips_in_save_view_and_tools(self):
        _, legacy = self.made()
        self.assertFalse(legacy.get("quiet", False))
        self.assertFalse(schedules.item(self.state, legacy, at("2026-11-29 12:00"))["quiet"])
        # Legacy record on disk lacking the ``quiet`` key still defaults to False.
        records.change(self.state, legacy["id"], lambda data: {k: v for k, v in data.items() if k != "quiet"})
        self.assertFalse(schedules.item(self.state, self.record(legacy), at("2026-11-29 12:00"))["quiet"])

        with self.assertRaisesRegex(ValueError, "静默"):
            schedules.save(
                self.state, CHAT,
                {"title": "坏值", "prompt": "p", "rule": {"every": "day", "at": "09:00"}, "quiet": "yes"},
                by="web",
            )

        said = schedules.save(
            self.state, CHAT,
            {"title": "夜间巡检", "prompt": "巡检 GPU 集群", "rule": {"every": "day", "at": "03:00"}, "quiet": True},
            by="web", now=at("2026-11-29 12:00"),
        )
        self.assertIn("已创建", said)
        quiet_rec = next(r for r in records.records(self.state, CHAT) if r["title"] == "夜间巡检")
        self.assertTrue(quiet_rec["quiet"])
        self.assertTrue(schedules.item(self.state, quiet_rec, at("2026-11-29 12:00"))["quiet"])

        env = SimpleNamespace(state_dir=self.state, chat=lambda: CHAT)
        listed = schedules.TOOLS["schedules_list"](env, SimpleNamespace(args={}))["text"]
        self.assertIn("静默", listed)
        toggled = schedules.TOOLS["schedule_set"](env, SimpleNamespace(args={"id": quiet_rec["id"], "quiet": False}))
        self.assertTrue(toggled["ok"], toggled)
        self.assertFalse(records.read(self.state, quiet_rec["id"])["quiet"])
        bad_tool = schedules.TOOLS["schedule_set"](env, SimpleNamespace(args={"id": quiet_rec["id"], "quiet": "yes"}))
        self.assertFalse(bad_tool["ok"])

    def test_quiet_schedule_fires_without_feishu_reminder_and_is_cardless(self):
        from covey.core import placement

        schedules.save(
            self.state, CHAT,
            {"title": "静默巡检", "prompt": "检查队列堆积", "rule": {"every": "day", "at": "09:00"}, "quiet": True},
            by="web", now=at("2026-11-29 08:00"),
        )
        [record] = records.records(self.state, CHAT)
        self.tick("2026-11-29 09:00")
        # Quiet trigger must NOT send any Feishu top-level reminder line.
        self.send_text.assert_not_called()
        [(topic, shown, chat, message, kwargs)] = self.enqueued
        self.assertEqual((topic, chat), (self.root, CHAT))
        self.assertTrue(records.is_quiet_message(message), message)
        self.assertIn("静默", kwargs["prompt_content"])
        self.assertIn("notify_user", kwargs["prompt_content"])
        self.assertIn("静默巡检", shown)
        saved = self.record(record)
        self.assertEqual((saved["current"]["message"], saved["runs"][0]["state"]), (message, records.FIRED))
        # Placement treats quiet schedule turns as quiet + cardless (never pops initial or >90s process card) and unmarked.
        job_stub = {"topic_id": self.root, "chat_id": CHAT, "message_id": message, "turn_source": kwargs["source"]}
        self.assertTrue(placement.quiet(self.state, job_stub))
        self.assertTrue(placement.cardless(self.state, job_stub))
        self.assertFalse(placement.marked(self.state, job_stub))

    def test_quiet_delivery_silent_unless_notify_user_or_failure_or_question(self):
        from covey.app.turns import question_bounce
        from covey.core import checkpoint_write
        from covey.core.jobs import job_key
        from support.records import write_job

        msg = records.quiet_message_id("abcd1234", at("2026-11-29 09:00"))
        # 1) Normal completion without notify_user -> silent (no Feishu send, no relay, history written).
        job_silent = self._quiet_job(msg, job_id=11, checkpoint_data={"phase": "完成", "requires_user": False})
        delivery, send_text, relay, _ = self._make_delivery(job_silent, self._turn("done"))
        with mock.patch.object(type(delivery), "texts", return_value=("巡检正常。", "巡检正常。", False)), \
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery.deliver(None)
        self.assertTrue(delivery.silent and delivery.quiet_revisit)
        send_text.assert_not_called()
        relay.assert_not_called()
        self.assertIn("巡检正常。", (self.state / "history.jsonl").read_text(encoding="utf-8"))
        # Quiet schedule turns must NOT be skipped by question_bounce.silent_wake, so dangling plain-text questions
        # without a question card are bounced back instead of disappearing silently.
        self.assertFalse(question_bounce.silent_wake(
            SimpleNamespace(state_dir=self.state), job_silent, {"phase": "完成"}, is_lead=False
        ))

        # 2) Explicit notify_user=True in checkpoint -> delivers to Feishu normally.
        job_notify = self._quiet_job(
            msg, job_id=12, checkpoint_data={"phase": "发现异常", "notify_user": True, "requires_user": False}
        )
        delivery2, send_text2, _, _ = self._make_delivery(job_notify, self._turn("done", text="发现 2 个失败节点"))
        with mock.patch.object(type(delivery2), "texts", return_value=("发现 2 个失败节点", "发现 2 个失败节点", False)), \
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery2.deliver(None)
        self.assertFalse(delivery2.silent)
        self.assertFalse(delivery2.quiet_revisit)
        send_text2.assert_called()
        self.assertEqual(send_text2.call_args.args[0].reply_to_message_id, "")
        self.assertFalse(question_bounce.silent_wake(
            SimpleNamespace(state_dir=self.state), job_notify, {"notify_user": True}, is_lead=False
        ))

        # 3) Failure (status="failed", no verified reply) -> NOT silent, sends top-level failure notice.
        job_fail = self._quiet_job(msg, job_id=13, checkpoint_data={"phase": "出错", "requires_user": False})
        delivery3, send_text3, _, _ = self._make_delivery(
            job_fail, self._turn("failed", verified=False, text="连接超时")
        )
        with mock.patch.object(type(delivery3), "texts", return_value=("连接超时", "连接超时", False)), \
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery3.deliver(None)
        self.assertFalse(delivery3.silent)
        send_text3.assert_called()

        # 4) Waiting on question card (status="waiting_user") -> NOT silent, delivers question card.
        job_ask = self._quiet_job(
            msg, job_id=14,
            checkpoint_data={"phase": "待拍板", "requires_user": True, "question": "是否重启？"},
        )
        job_ask.checkpoint_question_deferred = True
        job_ask.paused_question_delivery = None
        delivery4, send_text4, _, questions4 = self._make_delivery(
            job_ask, self._turn("waiting_user", text="需要确认是否重启")
        )
        with mock.patch.object(type(delivery4), "texts", return_value=("需要确认是否重启", "需要确认是否重启", False)), \
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery4.deliver(None)
        self.assertFalse(delivery4.silent)
        questions4.deliver_checkpoint_questions.assert_called_once()
        send_text4.assert_called()

        # 5) Auto-retry lineage: automatic retry pointing to quiet schedule job stays silent without notify_user.
        orig_key = job_key(msg, 15)
        write_job(self.state, orig_key, message_id=msg, job_id=15, topic_id=self.root, chat_id=CHAT,
                  status="failed", turn_source=job_silent.turn_source)
        retry_job = self._quiet_job("auto-retry-15-1", job_id=16, retry_of=orig_key,
                                    checkpoint_data={"phase": "重试完成", "requires_user": False})
        retry_job.auto_retry = 1
        self.assertTrue(records.is_quiet_job(self.state, retry_job))
        self.assertTrue(schedules.silent(SimpleNamespace(
            job=retry_job, turn=self._turn("done"), ctx=SimpleNamespace(state_dir=self.state), runtime=mock.Mock()
        )))

        # 6) checkpoint_write accepts bool notify_user and rejects non-bool.
        ok_res = checkpoint_write.merged({}, {"notify_user": True}, "2026-12-23T06:00:00Z")
        self.assertEqual((ok_res.errors, ok_res.notes, ok_res.data["notify_user"]), ((), (), True))
        bad_res = checkpoint_write.merged({}, {"notify_user": "yes"}, "2026-12-23T06:00:00Z")
        self.assertTrue(bad_res.errors)

    def test_quiet_plain_text_question_is_bounced_by_question_bounce(self):
        import uuid
        from support import make_context
        from covey.app.turns import question_bounce
        from covey.core import question_gate
        from covey.core.result import ExecutionOutcome, VerifiedRootReply

        msg = records.quiet_message_id("abcd1234", at("2026-11-29 09:00"))
        job = self._quiet_job(msg, job_id=31, checkpoint_data={"phase": "巡检发现异常", "requires_user": False})
        ctx = make_context(
            self.state, profile="prof", state_dir=self.state, topic_id=self.root,
            reply_to_message_id="", history_path=self.state / "history.jsonl",
        )
        runs = SimpleNamespace(
            runtime=SimpleNamespace(log=self.logs.append),
            lead_turn=lambda c, j: False,
            slim=lambda c, j: True,
            questions=SimpleNamespace(has_open_native_questions=lambda c, jid: False),
        )
        ask_text = "发现两个坏节点，有两个方案：方案 A 现在重启；方案 B 等明天再重启。请你拍板选哪个方案，定了我再动手。"
        done_outcome = ExecutionOutcome(
            status="completed",
            identity_confirmed=True,
            cleanup_confirmed=True,
            protection_confirmed=True,
            resume_allowed=True,
        )
        ask_res = SimpleNamespace(
            is_error=False,
            text=ask_text,
            session_id="sess-1",
            public_reply=VerifiedRootReply(
                backend="claude", run_id=str(uuid.uuid4()), session_id="sess-1", boundary=("u1",), message_ids=("a1",), text=ask_text
            ),
            outcome=done_outcome,
        )
        bounce = question_bounce.due(runs, ctx, job, "sess-1", ask_res)
        self.assertIsNotNone(bounce)
        self.assertIn(question_gate.PLAIN_ASK, bounce.reasons)

        ok_text = "巡检一切正常，无需处理。"
        ok_res = SimpleNamespace(
            is_error=False,
            text=ok_text,
            session_id="sess-1",
            public_reply=VerifiedRootReply(
                backend="claude", run_id=str(uuid.uuid4()), session_id="sess-1", boundary=("u2",), message_ids=("a2",), text=ok_text
            ),
            outcome=done_outcome,
        )
        self.assertIsNone(question_bounce.due(runs, ctx, job, "sess-1", ok_res))

    def test_quiet_manual_retry_delivers_while_auto_retry_stays_silent(self):
        from covey.core import placement
        from covey.core.jobs import job_key
        from support.records import write_job

        msg = records.quiet_message_id("abcd1234", at("2026-11-29 09:00"))
        orig_key = job_key(msg, 40)
        source = turn_source.make(
            turn_source.SCHEDULE, asserted_by=turn_source.PARTY_OWNER, origin={"chat": CHAT, "topic": self.root}
        )
        write_job(self.state, orig_key, message_id=msg, job_id=40, topic_id=self.root, chat_id=CHAT,
                  status="failed", turn_source=source)

        # Manual owner click ("检查并继续"): reaction_message inherits synthetic id, all auto_* counts are 0.
        manual_job = self._quiet_job("om_manual_click_41", job_id=41, retry_of=orig_key,
                                     checkpoint_data={"phase": "重试成功", "requires_user": False})
        manual_job.reaction_message = msg
        self.assertTrue(placement.quiet(self.state, manual_job))
        self.assertTrue(placement.cardless(self.state, manual_job))
        self.assertTrue(placement.aside(self.state, manual_job))
        delivery, send_text, _, _ = self._make_delivery(manual_job, self._turn("done", text="手动重试已完成，节点恢复正常。"))
        self.assertFalse(schedules.silent(delivery))
        with mock.patch.object(type(delivery), "texts", return_value=("手动重试已完成，节点恢复正常。", "手动重试已完成，节点恢复正常。", False)), \
                mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"):
            delivery.deliver(None)
        self.assertFalse(delivery.silent)
        send_text.assert_called()
        self.assertEqual(send_text.call_args.args[0].reply_to_message_id, "")

        # Each automatic retry counter keeps the retry silent unless notify_user=True.
        for idx, field_name in enumerate(records.AUTO_RETRY_FIELDS, start=42):
            with self.subTest(auto_field=field_name):
                auto_job = self._quiet_job(f"auto-retry-40-{idx}", job_id=idx, retry_of=orig_key,
                                           checkpoint_data={"phase": "自动续跑完成", "requires_user": False})
                auto_job.reaction_message = msg
                setattr(auto_job, field_name, 1)
                self.assertTrue(schedules.silent(SimpleNamespace(
                    job=auto_job, turn=self._turn("done"), ctx=SimpleNamespace(state_dir=self.state), runtime=mock.Mock()
                )))

    def test_quiet_schedule_enqueue_failure_sends_feishu_notice(self):
        schedules.save(
            self.state, CHAT,
            {"title": "静默入队失败巡检", "prompt": "检查队列", "rule": {"every": "day", "at": "09:00"}, "quiet": True},
            by="web", now=at("2026-11-29 08:00"),
        )
        [record] = records.records(self.state, CHAT)
        self.apps["claude"].submission.enqueue_chat_job = lambda *a, **k: None
        self.tick("2026-11-29 09:00")
        saved = self.record(record)
        self.assertEqual(saved["runs"][0]["state"], records.FAILED)
        self.assertEqual(saved["runs"][0]["why"], "管家没有接下这一轮")
        self.send_text.assert_called_once()
        _profile, chat, text, dedup_key = self.send_text.call_args.args
        self.assertEqual(chat, CHAT)
        self.assertIn("静默入队失败巡检", text)
        self.assertIn("管家没有接下这一轮", text)
        self.assertLessEqual(len(dedup_key), 50)

    def test_cardless_skips_quiet_job_lookup_for_ordinary_topic_retry_chain(self):
        from covey.core import jobs, placement

        ordinary_job = {
            "topic_id": TOPIC,
            "chat_id": CHAT,
            "message_id": "auto-retry-99-6",
            "retry_of": "prev-job-key-5",
        }
        with mock.patch.object(jobs, "find_job_record", side_effect=AssertionError("should not read job records")) as spy:
            self.assertFalse(placement.cardless(self.state, ordinary_job))
            self.assertFalse(placement.quiet(self.state, ordinary_job))
            spy.assert_not_called()


class QuietStorageModeTest(unittest.TestCase):
    """Quiet schedules and checkpoint ``notify_user`` work identically in file mode and SQLite DB mode."""

    def test_quiet_schedule_and_checkpoint_round_trip_in_file_and_db_modes(self):
        from support import make_job
        from support.records import write_job
        from support.state_db import db_home, file_home
        from covey.core import checkpoint_write, placement
        from covey.core.jobs import checkpoint_file, job_key

        for mode_name, factory in (("file", file_home), ("db", db_home)):
            with self.subTest(mode=mode_name):
                home = factory(self)
                state = home.state
                with mock.patch.dict(os.environ, {records.SWITCH: "1"}), \
                        mock.patch.object(butler, "enabled", return_value=True):
                    schedules.save(
                        state, CHAT,
                        {"title": "双模式静默", "prompt": "巡检", "rule": {"every": "day", "at": "09:00"}, "quiet": True},
                        by="web", now=at("2026-11-29 08:00"),
                    )
                    [rec] = records.records(state, CHAT)
                    self.assertTrue(rec["quiet"])
                    self.assertTrue(schedules.item(state, rec, at("2026-11-29 08:05"))["quiet"])
                    schedules.save(state, CHAT, {"id": rec["id"], "quiet": False}, by="web", now=at("2026-11-29 08:10"))
                    self.assertFalse(records.read(state, rec["id"])["quiet"])

                    root = butler.butler_topic_id(CHAT)
                    msg = records.quiet_message_id(rec["id"], at("2026-11-29 09:00"))
                    source = turn_source.make(
                        turn_source.SCHEDULE, asserted_by=turn_source.PARTY_OWNER, origin={"chat": CHAT, "topic": root}
                    )
                    orig_key = job_key(msg, 21)
                    write_job(state, orig_key, message_id=msg, job_id=21, topic_id=root, chat_id=CHAT,
                              status="failed", turn_source=source)
                    cp_path = checkpoint_file(state, job_key("auto-retry-21-1", 22))
                    checkpoint_write.write(cp_path, {"phase": "正常", "requires_user": False})
                    retry_job = make_job(job_id=22, chat_id=CHAT, topic_id=root, message_id="auto-retry-21-1",
                                         checkpoint_path=str(cp_path))
                    retry_job.retry_of = orig_key
                    retry_job.auto_retry = 1
                    retry_job.turn_source = source
                    self.assertTrue(placement.quiet(state, retry_job))
                    self.assertTrue(placement.cardless(state, retry_job))
                    done_turn = SimpleNamespace(
                        status="done",
                        verified_delivery=SimpleNamespace(text="正常", fingerprint="f"),
                        verified_outcome=SimpleNamespace(status="completed"),
                    )
                    delivery = SimpleNamespace(job=retry_job, turn=done_turn, ctx=SimpleNamespace(state_dir=state),
                                               runtime=mock.Mock())
                    self.assertTrue(schedules.silent(delivery))
                    checkpoint_write.write(cp_path, {"phase": "异常", "notify_user": True, "requires_user": False})
                    self.assertFalse(schedules.silent(delivery))


if __name__ == "__main__":
    unittest.main()
