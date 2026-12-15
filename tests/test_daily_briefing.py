"""群日报 (docs/usage.md 群日报): core/daily_briefing.py, cards/daily_briefing.py, app/panels/daily_briefing.py.

The day's 日报 goes to the configured group once at its time; only the owner's click confirms, a second one or anyone
else's changes nothing; every candidate he did not pick (all of them when he ticks none, or nobody confirms by the deadline)
goes into the cooldown ledger, and his picks reach the configured project's lead as his own words. The 日报 and the ledger
are read by the contract the daily health scan writes them by."""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_lark import FakeCardKit
from support.world import UnifiedCase

from covey.app.card_actions import ACTIONS, BOT_ONLY
from covey.app.panels import daily_briefing as panel
from covey.cards import daily_briefing as cards
from covey.core import butler, daily_briefing as briefings, projects, turn_source
from covey.core.jobs import BridgeReplyJob
from covey.core.locks import shared_file_lock
from covey.core.state import write_json
from covey.core.topics import topic_file
from covey.feishu.messenger import CardWriteOp, CardWriteResult
from covey.feishu.transport import CardErrorCode

GROUP, DM = "oc_group_fake", "oc_dm_fake"
DATE = "2026-12-16"
SENT_AT = briefings.at_minute(DATE, 600)  # 10:00 that day.
DAY = {
    "version": 1,
    "date": DATE,
    "circuit_breaker": {"paused": False, "reasons": []},
    "yesterday": [{"kind": "bug", "title": "设置页切换后草稿丢了", "ref": "a1b2c3d"},
                  {"kind": "feature", "title": "看板能按专项筛"}],
    "previous_outcomes": {"features": [], "bugs": []},
    "today_bugs": [{"key": f"log-{i}", "title": f"硬 bug {i}", "hard": i < 3, "auto_fix": i < 3, "status": "修复中",
                    "why_not": "" if i < 3 else "证据没指到 Covey 自己的代码"} for i in range(7)],
    "today_bugs_more": 4,
    "today_features": [{"key": "fold-digest", "title": "汇总按专项折叠", "why": "三个人都说汇总太长"},
                       {"key": "dark-cards", "title": "卡片深色对比度"},
                       {"key": "web-search", "title": "网页里搜历史"}],
    "fleet_note": "三台开发机都在线",
}
PAUSED = {**DAY, "circuit_breaker": {"paused": True, "reasons": ["自动上线暂停中：回滚了两次", "09:40 自动上线回滚过一次"]},
          "today_bugs": [{**bug, "auto_fix": False, "why_not": "上线熔断中，自动修暂停"} for bug in DAY["today_bugs"]]}
# The daily health scan's own output (its ``briefing``, run on a real state directory), cut to three of its bugs
# and with its ``health`` report left out: every key it writes, as it writes them.
SCANNED = {
    "version": 1, "date": DATE, "circuit_breaker": {"paused": False, "reasons": []},
    "yesterday": [], "previous_outcomes": {"features": [], "bugs": []},
    "today_bugs": [
        {"key": "log-02b7ba9c1d", "title": "bridge.log 报错：rejected illegal job transition key=answer-# …",
         "source": "bridge.log", "count": 15, "hard": True, "evidence": "rejected illegal job transition key=answer-0b57",
         "stack": [], "auto_fix": True, "why_not": ""},
        {"key": "log-library", "title": "第三方库报错 45 次", "source": "bridge.log", "count": 45, "hard": False,
         "evidence": "[Lark]、websockets/asyncio/connection.py:322", "stack": [], "auto_fix": False,
         "why_not": "证据没指到 Covey 自己的代码"},
        {"key": "slow-first_output_ms", "title": "首个输出慢：3 轮超过 180 秒", "source": "jobs", "count": 3, "hard": False,
         "evidence": "#18096、#18627、#18649", "stack": [], "auto_fix": False, "why_not": "证据没指到 Covey 自己的代码"}],
    "today_bugs_more": 11, "today_features": [], "fleet_note": "", "cooled": [], "health": {"version": 1},
}


def texts(card) -> str:
    return json.dumps(card, ensure_ascii=False)


def find(node, tag):
    found = []
    if isinstance(node, dict):
        if node.get("tag") == tag:
            found.append(node)
        for value in node.values():
            found += find(value, tag)
    elif isinstance(node, list):
        for value in node:
            found += find(value, tag)
    return found


class FilesTest(unittest.TestCase):
    """core/daily_briefing.py: the config, the 日报 and the cooldown ledger, each checked once at its edge."""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def write_config(self, **fields):
        write_json(briefings.folder(self.state) / "config.json", {"chat_id": GROUP, "project_id": "p1", **fields})

    def test_no_config_is_off_and_a_config_takes_its_defaults(self):
        self.assertIsNone(briefings.config(self.state))
        self.write_config()
        self.assertEqual(briefings.config(self.state), briefings.Config(GROUP, "p1", 14, 2, 3, 600))

    def test_a_config_out_of_shape_is_refused_with_what_is_wrong(self):
        for fields, said in (({"send_at": "25:00"}, "send_at"), ({"max_features_per_day": 4}, "max_features_per_day"),
                             ({"cooldown_days": "14"}, "cooldown_days"), ({"chat_id": ""}, "chat_id")):
            with self.subTest(fields=fields):
                self.write_config(**fields)
                with self.assertRaisesRegex(briefings.Unusable, said):
                    briefings.config(self.state)

    def test_a_briefing_is_parsed_once_and_dumped_back_the_same(self):
        parsed = briefings.parse(DAY)
        self.assertFalse(parsed.paused)
        self.assertEqual([feature.key for feature in parsed.features], ["fold-digest", "dark-cards", "web-search"])
        self.assertEqual([bug.key for bug in parsed.fixing], ["log-0", "log-1", "log-2"])
        self.assertEqual(parsed.bugs_more, 4)
        self.assertEqual(briefings.parse(briefings.dump(parsed)), parsed)
        paused = briefings.parse(PAUSED)
        self.assertEqual((paused.paused, paused.reasons[0], paused.fixing), (True, "自动上线暂停中：回滚了两次", ()))

    def test_a_briefing_out_of_shape_is_refused(self):
        bad = {"date": {**DAY, "date": "12-16"},
               "version": {**DAY, "version": 2},
               "breaker missing": {key: value for key, value in DAY.items() if key != "circuit_breaker"},
               "breaker a bool": {**DAY, "circuit_breaker": True},
               "breaker spelt otherwise": {**DAY, "circuit_breaker": {"tripped": True, "reason": "x"}},
               "breaker with a key more": {**DAY, "circuit_breaker": {"paused": True, "reasons": [], "reason": "x"}},
               "paused not a bool": {**DAY, "circuit_breaker": {"paused": "yes", "reasons": []}},
               "reasons not a list": {**DAY, "circuit_breaker": {"paused": True, "reasons": "x"}},
               "shipped kind": {**DAY, "yesterday": [{"kind": "chore", "title": "x"}]},
               "feature by slug": {**DAY, "today_features": [{"slug": "a", "title": "x"}]},
               "feature key": {**DAY, "today_features": [{"key": "a b", "title": "x"}]},
               "feature key twice": {**DAY, "today_features": [{"key": "a", "title": "x"}, {"key": "a", "title": "y"}]},
               "bug without auto_fix": {**DAY, "today_bugs": [{"key": "b", "title": "x"}]},
               "bug title": {**DAY, "today_bugs": [{"key": "b", "title": "", "auto_fix": True}]},
               "more": {**DAY, "today_bugs_more": -1}}
        for name, data in bad.items():
            with self.subTest(name), self.assertRaises(briefings.Unusable):
                briefings.parse(data)

    def test_the_scans_own_output_is_read_as_it_is_written(self):
        parsed = briefings.parse(SCANNED)
        self.assertEqual([bug.key for bug in parsed.bugs], ["log-02b7ba9c1d", "log-library", "slow-first_output_ms"])
        self.assertEqual([bug.key for bug in parsed.fixing], ["log-02b7ba9c1d"])
        self.assertEqual((parsed.bugs_more, parsed.features, parsed.yesterday), (11, (), ()))

    def test_yesterday_as_the_scans_earlier_outcomes_is_refused_by_name(self):
        earlier = {**SCANNED, "yesterday": {"features": [], "bugs": []}}
        with self.assertRaisesRegex(briefings.Unusable, "yesterday 要是昨天上线的列表"):
            briefings.parse(earlier)

    def test_the_ledger_is_written_whole_in_the_scans_words_and_what_expired_no_longer_cools(self):
        feature = briefings.Feature("fold-digest", "汇总按专项折叠")
        briefings.cool_down(self.state, [(feature, briefings.APPROVED)], briefing_id=DATE, now=SENT_AT + 300, days=14)
        saved = json.loads(briefings.cooldown_path(self.state).read_text())
        self.assertEqual(saved, {"version": 1, "items": {"fold-digest": {
            "title": "汇总按专项折叠", "status": "approved", "updated_at": "2026-12-16T10:05:00+08:00",
            "expires_at": "2026-12-30T10:05:00+08:00", "briefing_id": DATE}}})
        until = datetime.datetime.fromisoformat(saved["items"]["fold-digest"]["expires_at"]).timestamp()
        self.assertEqual(until, SENT_AT + 300 + 14 * 86400)
        self.assertIn("fold-digest", briefings.cooling(self.state, SENT_AT + 13 * 86400).keys)
        self.assertEqual(briefings.cooling(self.state, SENT_AT + 14 * 86400 + 301), briefings.Cooled())

    def test_the_ledger_reads_iso_times_numbers_and_titles_of_the_same_thing(self):
        write_json(briefings.cooldown_path(self.state), {"version": 1, "items": {
            "feat-a": {"title": "Fold the digest (v2)", "status": "skipped", "expires_at": "2026-12-20T02:00:00Z"},
            "feat-b": {"title": "x", "status": "approved", "expires_at": SENT_AT + 86400},
            "feat-c": {"title": "y", "status": "approved", "expires_at": "2026-12-20T10:00:00"},
            "feat-gone": {"title": "z", "status": "skipped", "expires_at": "2026-12-01T10:00:00+08:00"},
            "feat-odd": {"title": "w", "status": "picked", "expires_at": SENT_AT + 86400},
            "feat-no-time": {"title": "v", "status": "skipped"}}})
        cooled = briefings.cooling(self.state, SENT_AT)
        self.assertEqual(cooled.keys, {"feat-a", "feat-b", "feat-c"})
        self.assertEqual(cooled.unread, 2)
        self.assertTrue(cooled.holds(briefings.Feature("other-key", "fold the DIGEST v3!")))  # Its title's letters.
        self.assertFalse(cooled.holds(briefings.Feature("other-key", "fold the digest log")))
        self.assertEqual(briefings.fingerprint("第三方库报错 45 次"), briefings.fingerprint("第三方库报错 52 次"))
        self.assertEqual(briefings.fingerprint("2026-12-16 #3"), "")  # No letter: matches nothing.

    def test_a_ledger_of_another_shape_is_not_written_over(self):
        path = briefings.cooldown_path(self.state)
        path.parent.mkdir(parents=True)
        path.write_text('{"version": 2, "items": {}}')
        with self.assertRaises(briefings.Unusable):
            briefings.cool_down(self.state, [(briefings.Feature("a", "x"), briefings.SKIPPED)], briefing_id=DATE,
                                now=SENT_AT, days=14)
        self.assertEqual(path.read_text(), '{"version": 2, "items": {}}')
        path.write_text("{torn")
        with self.assertRaises(briefings.Unusable):
            briefings.cooling(self.state, SENT_AT)

    def test_the_card_offers_what_does_not_cool_up_to_the_days_limit(self):
        parsed = briefings.parse(DAY)
        config = briefings.Config(GROUP, "p1", max_features_per_day=1)
        offer = briefings.offer(parsed, config, briefings.Cooled(frozenset({"fold-digest"})))
        self.assertEqual(([feature.key for feature in offer.features], offer.cooling, offer.beyond), (["dark-cards"], 1, 1))
        by_title = briefings.Cooled(prints=frozenset({briefings.fingerprint("网页里搜历史")}))
        self.assertEqual([feature.key for feature in briefings.offer(parsed, briefings.Config(GROUP, "p1"), by_title).features],
                         ["fold-digest", "dark-cards"])


class CardTest(unittest.TestCase):
    """cards/daily_briefing.py: three parts under a panel's white title bar; the form while open, the outcome after."""

    def view(self, day=DAY, **fields):
        parsed = briefings.parse(day)
        base = dict(briefing=parsed, offer=briefings.Offer(parsed.features, 0, 0), status=briefings.OPEN, owner="ou_fake_owner",
                    deadline=briefings.at_minute("2026-12-17", 600))
        return cards.View(**{**base, **fields})

    def test_an_open_card_has_the_three_parts_the_check_boxes_and_one_wide_button(self):
        card = cards.briefing_card(self.view(), DATE)
        head = card["header"]
        self.assertEqual((card["schema"], head["template"], head["icon"]["color"]), ("2.0", "default", "blue"))
        self.assertEqual((head["title"]["content"], head["subtitle"]["content"]), ("Covey 日报 · 12-16 周三", "12-17 10:00 截止"))
        self.assertEqual(head["text_tag_list"], [{"tag": "text_tag", "text": {"tag": "plain_text", "content": "等你确认"},
                                                  "color": "orange"}])
        self.assertEqual((card["config"]["width_mode"], card["config"]["update_multi"], card["config"]["enable_forward"]),
                         ("default", True, False))
        body = texts(card)
        for part in ("昨天上线了什么", "今天在修的硬 bug", "今天待选的 feature", "三台开发机都在线", "<at id=ou_fake_owner></at>",
                     "只有你能确认；不勾或到点没确认都按全部跳过（14 天内不再推荐）"):
            self.assertIn(part, body)
        self.assertEqual([checker["name"] for checker in find(card, "checker")], ["pick_0", "pick_1", "pick_2"])
        self.assertEqual([checker["checked"] for checker in find(card, "checker")], [False] * 3)
        buttons = find(card, "button")
        self.assertEqual(len(buttons), 1)
        self.assertEqual((buttons[0]["text"]["content"], buttons[0]["form_action_type"], buttons[0]["width"]),
                         (cards.LABEL, "submit", "fill"))
        self.assertEqual(buttons[0]["behaviors"], [{"type": "callback", "value": {"kind": cards.KIND, "briefing": DATE}}])

    def test_only_the_bugs_fixed_without_asking_are_listed_as_hard_bugs(self):
        body = texts(cards.briefing_card(self.view(), DATE))
        self.assertIn("硬 bug 0", body)
        self.assertIn("硬 bug 1", body)
        self.assertNotIn("硬 bug 2", body)  # The third to fix: over the two a day the card lists.
        self.assertNotIn("硬 bug 3", body)  # Not fixed without asking.
        self.assertIn("另有 1 个在修的没列出（每天最多列 2 个）；巡检另记了 8 个问题，不自动修，没列出。", body)
        scanned = texts(cards.briefing_card(self.view(SCANNED, offer=briefings.Offer((), 0, 0), status=briefings.NOTHING), DATE))
        self.assertIn("rejected illegal job transition", scanned)
        self.assertNotIn("第三方库报错", scanned)
        self.assertIn("巡检另记了 13 个问题", scanned)

    def test_the_breaker_is_on_the_title_bar_and_its_reasons_in_the_bugs_part(self):
        card = cards.briefing_card(self.view(PAUSED), DATE)
        self.assertEqual([(item["text"]["content"], item["color"]) for item in card["header"]["text_tag_list"]],
                         [("自动修已暂停", "red"), ("等你确认", "orange")])
        warned = [element for element in card["body"]["elements"] if element.get("icon", {}).get("token") == "warning_outlined"]
        self.assertEqual(len(warned), 1)
        self.assertEqual(warned[0]["content"], "**今天不自动修 bug**：自动上线暂停中：回滚了两次；09:40 自动上线回滚过一次")
        body = texts(card["body"])
        self.assertNotIn("自动修已暂停", body)  # Said once, on the title bar.
        self.assertNotIn("今天没有在修的硬 bug", body)
        calm = cards.briefing_card(self.view(), DATE)
        self.assertNotIn("自动修已暂停", texts(calm))
        self.assertNotIn("warning_outlined", texts(calm))

    def test_what_went_live_is_listed_ten_at_most(self):
        shipped = [{"kind": "bug", "title": f"修了第 {i} 个"} for i in range(13)]
        body = texts(cards.briefing_card(self.view({**DAY, "yesterday": shipped}), DATE))
        self.assertIn("修了第 9 个", body)
        self.assertNotIn("修了第 10 个", body)
        self.assertIn("另有 3 条上线记录未列出。", body)

    def test_an_owner_that_is_no_feishu_open_id_is_not_at(self):
        body = texts(cards.briefing_card(self.view(owner="local_owner"), DATE))
        self.assertNotIn("<at", body)
        self.assertIn("只有用户本人能确认", body)

    def test_no_candidate_is_said_without_a_form(self):
        parsed = briefings.parse({**DAY, "today_features": []})
        card = cards.briefing_card(self.view(briefing=parsed, offer=briefings.Offer((), 2, 0), status=briefings.NOTHING), DATE)
        self.assertEqual(find(card, "form"), [])
        self.assertNotIn("text_tag_list", card["header"])
        self.assertIn("今天没有待选的 feature", texts(card))
        self.assertIn("另有 2 个候选", texts(card))

    def test_a_confirmed_card_says_each_pick_who_when_and_what_reached_the_lead(self):
        card = cards.briefing_card(self.view(status=briefings.CONFIRMED, picked=("dark-cards",), decided_at=SENT_AT + 600,
                                             wake="queued", project="Covey 体验"), DATE)
        body = texts(card)
        self.assertEqual(find(card, "form"), [])
        self.assertEqual(card["header"]["subtitle"]["content"], "开工 1 项 · 跳过 2 项")
        self.assertIn("<text_tag color='green'>开工</text_tag> 卡片深色对比度", body)
        self.assertIn("<text_tag color='neutral'>跳过</text_tag>", body)
        self.assertIn("<at id=ou_fake_owner></at>", body)
        self.assertIn("12-16 10:10 确认", body)
        self.assertIn("已交给专项「Covey 体验」的负责人", body)

    def test_an_expired_card_says_all_were_skipped(self):
        card = cards.briefing_card(self.view(status=briefings.EXPIRED, decided_at=briefings.at_minute("2026-12-17", 600)),
                                   DATE)
        self.assertEqual(find(card, "form"), [])
        self.assertIn("没人确认", card["header"]["subtitle"]["content"])
        self.assertIn("按全部跳过处理", texts(card))

    def test_the_line_under_a_card_not_drawn_again_says_what_was_decided(self):
        confirmed = self.view(status=briefings.CONFIRMED, picked=("dark-cards",), decided_at=SENT_AT + 600, wake="queued",
                              project="Covey 体验")
        self.assertEqual(cards.outcome_text(confirmed, "卡片已超过 14 天无法更新"),
                         "2026-12-16 的日报卡没能更新（卡片已超过 14 天无法更新），以这条为准：12-16 10:10 已确认，开工 卡片深色对比度；"
                         "跳过 汇总按专项折叠、网页里搜历史。已交给专项「Covey 体验」的负责人，它新开了一轮。")
        expired = self.view(status=briefings.EXPIRED, decided_at=briefings.at_minute("2026-12-17", 600))
        self.assertIn("到 12-17 10:00 没人确认，3 项全部跳过，14 天内不再推荐。", cards.outcome_text(expired, "x"))

    def test_the_button_is_the_bridges_and_starts_a_turn(self):
        self.assertIn(cards.KIND, ACTIONS)
        self.assertIn(cards.KIND, BOT_ONLY)
        self.assertEqual(ACTIONS[cards.KIND].handler, "")


class BriefingFlowTest(UnifiedCase):
    """app/panels/daily_briefing.py at a Bridge: sent at its time, confirmed by the owner alone, handed to the lead."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1", butler.ENV: "1"}))
        self.record = projects.new_record(chat_id=DM, name="Covey 体验", goal="把体验打磨好")
        projects.create(self.state, self.record)
        self.pid, self.lead = self.record["id"], self.record["lead_topic_id"]
        write_json(topic_file(self.state, self.lead), {
            "topic_id": self.lead, "chat_id": DM, "harness_id": "claude", "workdir": str(self.ctx.workdir),
            "workspace_name": self.ctx.workspace_name, "binding_revision": 1, "project": {"id": self.pid, "role": projects.LEAD}})
        write_json(briefings.folder(self.state) / "config.json", {"chat_id": GROUP, "project_id": self.pid})
        write_json(briefings.briefing_path(self.state, DATE), DAY)
        self.created = []
        self.send_ok = True

        def fake_api(profile, method, path, data, **kw):
            if method == "POST":
                self.created.append(json.loads(data["data"]))
                return {"code": 0, "data": {"card_id": f"cid_brief_{len(self.created)}"}}
            return {"code": 0}

        def fake_send(profile, chat, card_id, key, **kw):
            return (f"om_brief_{len(self.created)}", False) if self.send_ok else (None, False)

        self.lark = FakeCardKit(side_effect=fake_api, sent_effect=fake_send).start(self)
        self.feature = self.app.daily_briefing
        self.queued = []
        claude = self.app.apps["claude"]

        def fake_enqueue(ctx, content, chat_id, message_id, **kw):
            self.queued.append(SimpleNamespace(topic=ctx.topic_id, chat=chat_id, content=content, message=message_id, **kw))
            from covey.core.jobs import upsert_job_record
            upsert_job_record(ctx.state_dir, message_id, job_id=301, topic_id=ctx.topic_id, chat_id=chat_id, status="queued")
            return SimpleNamespace(job_id=301, message_id=message_id)

        self.enterContext(mock.patch.object(claude.submission, "enqueue_chat_job", side_effect=fake_enqueue))

    def puts(self):
        return [call for call in self.lark.calls if call.method == "PUT"]

    def record_now(self):
        return json.loads(briefings.card_path(self.state, DATE).read_text())

    def ledger(self):
        path = briefings.cooldown_path(self.state)
        return json.loads(path.read_text())["items"] if path.exists() else {}

    def sent(self):
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        return self.record_now()

    @staticmethod
    def at(now):
        """The panel's clock stopped at ``now``."""
        clock = mock.Mock(wraps=time)
        clock.time.return_value = now
        return mock.patch.object(panel, "time", clock)

    def tick(self, now):
        with self.at(now):
            self.feature.tick(self.ctx, now=now)

    def click(self, picks=(), *, operator="owner", event_id="ev1", message_id="om_brief_1", now=SENT_AT + 600, form=None):
        event = {"event_id": event_id, "operator_id": operator, "chat_id": GROUP, "message_id": message_id,
                 "action_value": {"kind": cards.KIND, "briefing": DATE},
                 "form_value": form if form is not None else {f"pick_{i}": i in picks for i in range(3)}}
        with self.at(now):
            self.app.handle_card_action_event(event, self.ctx)
        return [line for line in self.logs if "card action" in line][-1].split("outcome=")[1].split()[0]

    def failing_puts(self, code=None, raw="", why=""):
        """``deliver_card`` as the panel calls it, every CardKit PUT failing (``code``, ``raw``, ``why``) and the rest as
        it is: the PUTs it was asked for, listed."""
        real, asked = panel.deliver_card, []

        def deliver(messenger, op, profile, **kwargs):
            if op is not CardWriteOp.PUT:
                return real(messenger, op, profile, **kwargs)
            asked.append(kwargs)
            return CardWriteResult(ok=False, op=op, outcome="uncertain", code=code, raw_code=raw, reason=why)

        self.enterContext(mock.patch.object(panel, "deliver_card", side_effect=deliver))
        return asked

    # -- sent ----------------------------------------------------------------------------------------------------------

    def test_nothing_goes_out_before_its_time_and_once_after_it(self):
        self.feature.tick(self.ctx, now=SENT_AT - 60)
        self.assertEqual(self.created, [])
        record = self.sent()
        self.feature.tick(self.ctx, now=SENT_AT + 90)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.lark.send.call_args.args[1], GROUP)
        self.assertEqual((record["status"], record["message_id"], record["card_id"], record["sequence"]),
                         (briefings.OPEN, "om_brief_1", "cid_brief_1", 0))
        self.assertEqual(record["deadline"], briefings.at_minute("2026-12-17", 600))
        head = self.created[0]["header"]
        self.assertEqual((head["template"], head["text_tag_list"][-1]["text"]["content"]), ("default", "等你确认"))
        self.assertNotIn("<at", texts(self.created[0]))  # The test Bridge's owner is no Feishu open_id.

    def test_a_day_with_no_candidate_goes_out_saying_so_with_nothing_to_wait_for(self):
        write_json(briefings.briefing_path(self.state, DATE), {**DAY, "today_features": []})
        record = self.sent()
        card = self.created[0]
        self.assertEqual(card["header"]["subtitle"]["content"], "今天没有待选的 feature")
        self.assertNotIn("text_tag_list", card["header"])
        self.assertEqual(card["config"]["summary"]["content"], "Covey 日报 · 今天没有待选的 feature")
        self.assertEqual(find(card, "form"), [])
        self.assertEqual(record["status"], briefings.NOTHING)

    def test_a_day_whose_candidates_all_cool_goes_out_with_nothing_to_wait_for(self):
        briefings.cool_down(self.state, [(feature, briefings.SKIPPED) for feature in briefings.parse(DAY).features],
                            briefing_id="2026-12-10", now=SENT_AT - 86400, days=14)
        record = self.sent()
        self.assertEqual(self.created[0]["config"]["summary"]["content"], "Covey 日报 · 今天没有待选的 feature")
        self.assertNotIn("orange", texts(self.created[0]["header"]))
        self.assertIn("另有 3 个候选 14 天内跳过或开工过", texts(self.created[0]))
        self.assertEqual(record["status"], briefings.NOTHING)

    def test_no_config_no_briefing_or_one_out_of_shape_sends_nothing(self):
        (briefings.folder(self.state) / "config.json").unlink()
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        write_json(briefings.folder(self.state) / "config.json", {"chat_id": GROUP, "project_id": self.pid})
        briefings.briefing_path(self.state, DATE).unlink()
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        write_json(briefings.briefing_path(self.state, DATE), {**DAY, "circuit_breaker": {"tripped": True}})
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        self.assertEqual(self.created, [])
        self.assertFalse(briefings.card_path(self.state, DATE).exists())
        self.assertTrue(any("circuit_breaker" in line for line in self.logs))

    def test_a_card_surely_not_sent_is_tried_again_and_one_that_may_have_gone_never(self):
        self.send_ok = False
        with mock.patch("covey.app.panels.daily_briefing.deliver_card",
                        return_value=SimpleNamespace(ok=False, outcome="not_sent", card_id="")):
            self.feature.tick(self.ctx, now=SENT_AT + 30)
            self.assertEqual(self.record_now()["status"], briefings.NOT_SENT)
            self.feature.tick(self.ctx, now=SENT_AT + 60)  # Before RETRY: waits.
            self.assertEqual(self.record_now()["tries"], 1)
        self.send_ok = True
        self.feature.tick(self.ctx, now=SENT_AT + 30 + panel.RETRY)
        self.assertEqual((self.record_now()["status"], self.record_now()["tries"]), (briefings.OPEN, 2))
        briefings.card_path(self.state, DATE).unlink()
        with mock.patch("covey.app.panels.daily_briefing.deliver_card",
                        return_value=SimpleNamespace(ok=False, outcome="uncertain", card_id="")) as deliver:
            self.feature.tick(self.ctx, now=SENT_AT + 30)
            self.feature.tick(self.ctx, now=SENT_AT + 30 + panel.RETRY * 3)
        self.assertEqual(deliver.call_count, 1)
        self.assertEqual(self.record_now()["status"], briefings.UNCERTAIN)

    def test_candidates_in_their_cooldown_by_key_or_by_title_are_not_offered(self):
        briefings.cool_down(self.state, [(briefings.Feature("fold-digest", "汇总按专项折叠"), briefings.SKIPPED),
                                         (briefings.Feature("feat-old-key", "网页里搜历史（2）"), briefings.APPROVED)],
                            briefing_id="2026-12-10", now=SENT_AT - 86400, days=14)
        record = self.sent()
        self.assertEqual(record["features"], ["dark-cards"])
        self.assertIn("另有 2 个候选 14 天内跳过或开工过", texts(self.created[0]))

    # -- confirmed -----------------------------------------------------------------------------------------------------

    def test_anyone_but_the_owner_changes_nothing_and_is_told_nothing(self):
        self.sent()
        with mock.patch.object(self.app.runtime.access, "active", return_value=True):
            outcomes = {self.click((0,), operator="ou_someone_else", event_id=f"ev{i}") for i in range(2)}
        self.assertEqual(outcomes, {"owner_only"})
        self.app.messenger.send_message.assert_not_called()
        self.assertEqual(self.record_now()["status"], briefings.OPEN)
        self.assertEqual(self.ledger(), {})
        self.assertEqual((self.puts(), self.queued), ([], []))

    def test_nothing_ticked_skips_all_and_wakes_nobody(self):
        self.sent()
        self.click(())
        record = self.record_now()
        self.assertEqual((record["status"], record["picked"], record["decided_by"]), (briefings.CONFIRMED, [], "owner"))
        self.assertEqual({key: item["status"] for key, item in self.ledger().items()},
                         {"fold-digest": "skipped", "dark-cards": "skipped", "web-search": "skipped"})
        self.assertEqual({item["expires_at"] for item in self.ledger().values()}, {"2026-12-30T10:10:00+08:00"})
        self.assertEqual(self.queued, [])
        card = self.puts()[-1].card
        self.assertEqual(find(card, "form"), [])
        self.assertIn("全部跳过，没有唤醒负责人", texts(card))
        self.assertEqual(record["shown"], record["rev"])

    def test_the_picks_go_to_the_lead_as_the_owners_words_and_the_card_says_so(self):
        self.sent()
        self.assertEqual(self.click((0, 2)), "daily_briefing_confirmed")
        self.assertEqual({key: item["status"] for key, item in self.ledger().items()},
                         {"fold-digest": "approved", "dark-cards": "skipped", "web-search": "approved"})
        self.assertEqual(len(self.queued), 1)
        turn = self.queued[0]
        self.assertEqual((turn.topic, turn.chat, turn.message), (self.lead, DM, "briefing-" + self.app.voice.safe_key(DATE)))
        self.assertEqual(turn.content, "群日报勾选开工：汇总按专项折叠、网页里搜历史")
        self.assertIn("1. 汇总按专项折叠（key fold-digest）：三个人都说汇总太长", turn.prompt_content)
        self.assertIn("没勾的 1 项 14 天内不再推荐：卡片深色对比度", turn.prompt_content)
        self.assertNotIn("熔断", turn.prompt_content)
        self.assertEqual((turn.source["kind"], turn.source["via"]), (turn_source.OWNER, "card"))
        self.assertEqual((turn.handoff["kind"], turn.handoff["source_message_id"]), ("daily_briefing", "om_brief_1"))
        record = self.record_now()
        self.assertEqual((record["picked"], record["wake"], record["project"]), (["fold-digest", "web-search"], "queued",
                                                                                 "Covey 体验"))
        puts = self.puts()
        self.assertEqual([call.data["sequence"] for call in puts], [1])
        self.assertIn("已交给专项「Covey 体验」的负责人，它新开了一轮", texts(puts[-1].card))
        self.assertEqual((record["sequence"], record["rev"], record["shown"]), (1, 2, 2))

    def test_the_lead_is_told_of_the_breaker(self):
        record = panel.new_record(briefings.Config(GROUP, self.pid), briefings.parse(PAUSED),
                                  briefings.offer(briefings.parse(PAUSED), briefings.Config(GROUP, self.pid), briefings.Cooled()),
                                  "owner", SENT_AT)
        prompt, _ = panel.handed_words(record, briefings.parse(PAUSED).features[:1])
        self.assertIn("今天巡检熔断了，自动修已暂停：自动上线暂停中：回滚了两次；09:40 自动上线回滚过一次。", prompt)

    def test_a_running_lead_gets_the_picks_as_a_supplement(self):
        self.sent()
        claude = self.app.apps["claude"]
        job = BridgeReplyJob(job_id=9, user_text="old", chat_id=DM, message_id="om_live", timeout=0, topic_id=self.lead)
        job.execution_started = True
        self.app.runtime.jobs.register(job)
        with mock.patch.object(claude.steering, "deliver_steer", return_value={"status": "delivered"}) as deliver:
            self.click((1,))
        self.assertEqual(deliver.call_count, 1)
        self.assertIn("卡片深色对比度", deliver.call_args.args[2])
        self.assertEqual(deliver.call_args.kwargs["shown"], "群日报勾选开工：卡片深色对比度")
        self.assertEqual(self.record_now()["wake"], "steered")

    def test_a_second_click_or_the_same_event_again_changes_nothing(self):
        self.sent()
        self.click((0,), event_id="ev1")
        ledger = self.ledger()
        self.assertEqual(self.click((1, 2), event_id="ev1"), "daily_briefing_done")
        self.assertEqual(self.click((1, 2), event_id="ev2", now=SENT_AT + 900), "daily_briefing_done")
        self.assertEqual(self.ledger(), ledger)
        self.assertEqual(self.record_now()["picked"], ["fold-digest"])
        self.assertEqual(len(self.queued), 1)

    def test_an_event_replayed_after_a_click_that_wrote_nothing_still_counts(self):
        self.sent()
        path = briefings.cooldown_path(self.state)
        path.write_text("{torn")
        self.assertEqual(self.click((0,), event_id="ev1"), "daily_briefing_unwritable")
        path.unlink()
        self.assertEqual(self.click((0,), event_id="ev1"), "daily_briefing_confirmed")  # The same event, delivered again.
        self.assertEqual(self.record_now()["picked"], ["fold-digest"])

    def test_a_click_on_a_card_that_is_not_the_days_is_stale(self):
        self.sent()
        self.assertEqual(self.click((0,), message_id="om_other"), "daily_briefing_stale")
        self.assertEqual(self.record_now()["status"], briefings.OPEN)
        self.assertEqual(self.queued, [])

    def test_a_ledger_that_cannot_be_written_leaves_the_card_open(self):
        self.sent()
        path = briefings.cooldown_path(self.state)
        path.write_text("{torn")
        self.assertEqual(self.click((0,)), "daily_briefing_unwritable")
        self.assertEqual(self.record_now()["status"], briefings.OPEN)
        self.assertEqual(path.read_text(), "{torn")
        self.assertIn("冷却记录写不进去", self.app.messenger.send_message.call_args.args[2])

    def test_a_missing_project_is_said_on_the_card(self):
        write_json(briefings.folder(self.state) / "config.json", {"chat_id": GROUP, "project_id": "p_gone_fake"})
        self.sent()
        self.click((0,))
        self.assertEqual(self.record_now()["wake"], cards.NO_PROJECT)
        self.assertIn("日报配置里的专项找不到", texts(self.puts()[-1].card))

    # -- drawn again ---------------------------------------------------------------------------------------------------

    def test_the_card_is_drawn_again_without_its_records_lock_held(self):
        self.sent()
        path = briefings.card_path(self.state, DATE)
        real, waited = panel.deliver_card, []

        def deliver(messenger, op, profile, **kwargs):
            if op is CardWriteOp.PUT:  # Another thread takes the record's lock while CardKit is being written.
                took = threading.Event()

                def take():
                    with shared_file_lock(path):
                        took.set()
                other = threading.Thread(target=take)
                other.start()
                waited.append(took.wait(5))
                other.join(5)
            return real(messenger, op, profile, **kwargs)

        with mock.patch.object(panel, "deliver_card", side_effect=deliver):
            self.click(())
        self.assertEqual(waited, [True])
        self.assertEqual(self.record_now()["sequence"], 1)

    def test_a_redraw_cardkit_did_not_take_is_tried_again_then_said_under_the_card(self):
        self.sent()
        asked = self.failing_puts(raw="99991400", why="请求超时")
        decided = SENT_AT + 600
        self.click((), now=decided)
        record = self.record_now()
        self.assertEqual((record["redraw_tries"], record["shown"] < record["rev"]), (1, True))
        self.tick(decided + 5)  # Before REDRAW_AFTER: waits.
        self.assertEqual(len(asked), 1)
        self.tick(decided + panel.REDRAW_AFTER + 5)
        self.tick(decided + panel.REDRAW_AFTER * 2 + 10)
        self.assertEqual([call["sequence"] for call in asked], [1, 2, 3])  # Each try a sequence of its own.
        record = self.record_now()
        self.assertEqual((record["shown"], record["noted"]), (record["rev"], record["rev"]))
        said = self.app.messenger.send_message.call_args
        self.assertEqual((said.args[1], said.kwargs["reply_to_message_id"]), (GROUP, "om_brief_1"))
        self.assertIn("日报卡没能更新（请求超时），以这条为准", said.args[2])
        self.assertIn("全部跳过", said.args[2])
        self.tick(decided + panel.REDRAW_AFTER * 10)
        self.assertEqual((len(asked), self.app.messenger.send_message.call_count), (3, 1))

    def test_a_card_past_cardkits_days_is_not_tried_again(self):
        self.sent()
        asked = self.failing_puts(CardErrorCode.CARD_EXPIRED, "230031", "卡片已超过 14 天无法更新")
        self.click((1,))
        record = self.record_now()
        self.assertEqual(len(asked), 1)
        self.assertEqual((record["shown"], record["noted"]), (record["rev"], record["rev"]))
        said = self.app.messenger.send_message.call_args.args[2]
        self.assertIn("卡片已超过 14 天无法更新", said)
        self.assertIn("开工 卡片深色对比度", said)
        self.tick(SENT_AT + 600 + panel.REDRAW_AFTER * 3)
        self.assertEqual(len(asked), 1)

    # -- expired, handed again ------------------------------------------------------------------------------------------

    def test_an_unanswered_card_is_all_skipped_at_its_deadline_and_a_late_click_changes_nothing(self):
        self.sent()
        deadline = briefings.at_minute("2026-12-17", 600)
        self.feature.tick(self.ctx, now=deadline - 60)
        self.assertEqual(self.record_now()["status"], briefings.OPEN)
        self.feature.tick(self.ctx, now=deadline + 5)
        record = self.record_now()
        self.assertEqual((record["status"], record["decided_by"]), (briefings.EXPIRED, "deadline"))
        self.assertEqual({item["status"] for item in self.ledger().values()}, {"skipped"})
        self.assertIn("按全部跳过处理", texts(self.puts()[-1].card))
        self.assertEqual(self.click((0,), now=deadline + 60), "daily_briefing_done")
        self.assertEqual(self.queued, [])
        self.assertEqual(self.record_now()["status"], briefings.EXPIRED)

    def test_picks_never_handed_before_a_restart_are_handed_by_the_thread(self):
        self.sent()
        with mock.patch.object(panel.DailyBriefing, "hand"):
            self.click((0,))
        self.assertEqual(self.queued, [])
        self.feature.tick(self.ctx, now=SENT_AT + 600 + panel.WAKE_AFTER - 5)
        self.assertEqual((self.queued, self.puts()), ([], []))  # Not drawn before it is handed either.
        self.feature.tick(self.ctx, now=SENT_AT + 600 + panel.WAKE_AFTER + 5)
        self.assertEqual(len(self.queued), 1)
        self.feature.tick(self.ctx, now=SENT_AT + 600 + panel.WAKE_AFTER * 3)
        self.assertEqual(len(self.queued), 1)
        self.assertEqual(len(self.puts()), 1)

    # -- the command line ----------------------------------------------------------------------------------------------

    def test_preview_prints_the_whole_card_and_sends_or_writes_nothing(self):
        write_json(self.state / "owner-identity.json", {
            "schema_version": 1, "owner_id": "ou_fake_owner", "primary_space": DM,
            "channel_actors": {"feishu": ["ou_fake_owner"]}})
        before = sorted(str(path) for path in briefings.folder(self.state).rglob("*"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = panel.main(["preview", "--state-dir", str(self.state), "--date", DATE])
        self.assertEqual(code, 0)
        card = json.loads(out.getvalue())
        self.assertEqual((card["schema"], card["header"]["template"]), ("2.0", "default"))
        self.assertEqual(len(find(card, "checker")), 3)
        self.assertIn("<at id=ou_fake_owner></at>", texts(card))
        self.assertEqual(sorted(str(path) for path in briefings.folder(self.state).rglob("*")), before)
        self.assertEqual(self.lark.calls, [])

    def test_send_asks_the_bridge_which_sends_at_its_next_look(self):
        with mock.patch.object(panel.time, "sleep", side_effect=lambda _: self.feature.tick(self.ctx, now=SENT_AT - 3600)):
            code, words = panel.ask_send(self.state, DATE, wait=5, now=SENT_AT - 3600)
        self.assertEqual(code, 0, words)
        self.assertIn("om_brief_1", words)
        self.assertFalse((briefings.folder(self.state) / panel.REQUEST).exists())
        code, words = panel.ask_send(self.state, DATE, wait=1)
        self.assertEqual(code, 1)
        self.assertIn("已经发过了", words)

    def test_send_refuses_a_bad_date_or_a_briefing_of_another_day_without_asking(self):
        request = briefings.folder(self.state) / panel.REQUEST
        with mock.patch.object(panel.time, "sleep") as slept:
            code, words = panel.ask_send(self.state, "2026-12-6", wait=5)
            self.assertEqual((code, "YYYY-MM-DD" in words), (2, True))
            write_json(briefings.briefing_path(self.state, "2026-12-17"), DAY)
            code, words = panel.ask_send(self.state, "2026-12-17", wait=5)
        self.assertEqual(code, 2)
        self.assertIn("date 是 2026-12-16", words)
        self.assertFalse(request.exists())
        slept.assert_not_called()


if __name__ == "__main__":
    unittest.main()
