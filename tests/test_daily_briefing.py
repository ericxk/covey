"""群日报 (docs/usage.md 群日报): core/daily_briefing.py, cards/daily_briefing.py, app/panels/daily_briefing.py.

The day's 日报 goes to the configured group once at its time; only the owner's click confirms, a second one or anyone
else's changes nothing; every candidate he did not pick (all of them when he ticks none, or nobody confirms by the deadline)
goes into the cooldown ledger, and his picks reach the configured project's lead as his own words."""
from __future__ import annotations

import contextlib
import io
import json
import os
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
from covey.core.state import write_json
from covey.core.topics import topic_file

GROUP, DM = "oc_group_fake", "oc_dm_fake"
DATE = "2026-12-16"
SENT_AT = briefings.at_minute(DATE, 600)  # 10:00 that day.
DAY = {
    "date": DATE,
    "circuit_breaker": {"tripped": True, "reason": "连续 3 次自动修失败"},
    "yesterday": [{"kind": "bug", "title": "设置页切换后草稿丢了", "ref": "a1b2c3d"},
                  {"kind": "feature", "title": "看板能按专项筛"}],
    "today_bugs": [{"slug": f"bug-{i}", "title": f"硬 bug {i}", "status": "修复中"} for i in range(7)],
    "today_features": [{"slug": "fold-digest", "title": "汇总按专项折叠", "why": "三个人都说汇总太长"},
                       {"slug": "dark-cards", "title": "卡片深色对比度"},
                       {"slug": "web-search", "title": "网页里搜历史"}],
    "fleet_note": "三台开发机都在线",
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
        self.assertEqual(briefings.config(self.state), briefings.Config(GROUP, "p1", 14, 5, 3, 600))

    def test_a_config_out_of_shape_is_refused_with_what_is_wrong(self):
        for fields, said in (({"send_at": "25:00"}, "send_at"), ({"max_features_per_day": 4}, "max_features_per_day"),
                             ({"cooldown_days": "14"}, "cooldown_days"), ({"chat_id": ""}, "chat_id")):
            with self.subTest(fields=fields):
                self.write_config(**fields)
                with self.assertRaisesRegex(briefings.Unusable, said):
                    briefings.config(self.state)

    def test_a_briefing_is_parsed_once_and_dumped_back_the_same(self):
        parsed = briefings.parse(DAY)
        self.assertTrue(parsed.tripped)
        self.assertEqual([feature.slug for feature in parsed.features], ["fold-digest", "dark-cards", "web-search"])
        self.assertEqual(briefings.parse(briefings.dump(parsed)), parsed)
        self.assertTrue(briefings.parse({**DAY, "circuit_breaker": True}).tripped)  # The short form.

    def test_a_briefing_out_of_shape_is_refused(self):
        bad = ({**DAY, "date": "12-16"}, {**DAY, "circuit_breaker": "yes"},
               {**DAY, "yesterday": [{"kind": "chore", "title": "x"}]},
               {**DAY, "today_features": [{"slug": "a b", "title": "x"}]},
               {**DAY, "today_features": [{"slug": "a", "title": "x"}, {"slug": "a", "title": "y"}]},
               {**DAY, "today_bugs": [{"slug": "b", "title": ""}]})
        for data in bad:
            with self.subTest(data=data), self.assertRaises(briefings.Unusable):
                briefings.parse(data)

    def test_the_ledger_is_written_whole_and_what_expired_no_longer_cools(self):
        feature = briefings.Feature("fold-digest", "汇总按专项折叠")
        briefings.cool_down(self.state, [(feature, briefings.SKIPPED)], briefing_id=DATE, now=SENT_AT, days=14)
        saved = json.loads(briefings.cooldown_path(self.state).read_text())
        self.assertEqual(saved, {"version": 1, "items": {"fold-digest": {
            "title": "汇总按专项折叠", "status": "skipped", "updated_at": SENT_AT, "expires_at": SENT_AT + 14 * 86400,
            "briefing_id": DATE}}})
        self.assertIn("fold-digest", briefings.cooling(self.state, SENT_AT + 13 * 86400))
        self.assertEqual(briefings.cooling(self.state, SENT_AT + 14 * 86400 + 1), {})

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
        offer = briefings.offer(parsed, config, {"fold-digest": {}})
        self.assertEqual(([feature.slug for feature in offer.features], offer.cooling, offer.beyond), (["dark-cards"], 1, 1))


class CardTest(unittest.TestCase):
    """cards/daily_briefing.py: three parts under a blue title bar; the form while open, the outcome after."""

    def view(self, **fields):
        parsed = briefings.parse(DAY)
        base = dict(briefing=parsed, offer=briefings.Offer(parsed.features, 0, 0), status=briefings.OPEN, owner="ou_fake_owner",
                    deadline=briefings.at_minute("2026-12-17", 600))
        return cards.View(**{**base, **fields})

    def test_an_open_card_has_the_three_parts_the_check_boxes_and_one_button(self):
        card = cards.briefing_card(self.view(), DATE)
        self.assertEqual(card["schema"], "2.0")
        self.assertEqual(card["header"]["template"], "blue")
        self.assertIn("12 月 16 日 周三", card["header"]["title"]["content"])
        self.assertTrue(card["config"]["update_multi"])
        self.assertIs(card["config"]["enable_forward"], False)
        body = texts(card)
        for part in ("昨天上线了什么", "今天在修的硬 bug", "今天待选的 feature", "三台开发机都在线", "<at id=ou_fake_owner></at>"):
            self.assertIn(part, body)
        self.assertEqual([checker["name"] for checker in find(card, "checker")], ["pick_0", "pick_1", "pick_2"])
        self.assertEqual([checker["checked"] for checker in find(card, "checker")], [False] * 3)
        buttons = find(card, "button")
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0]["text"]["content"], cards.LABEL)
        self.assertEqual(buttons[0]["form_action_type"], "submit")
        self.assertEqual(buttons[0]["behaviors"], [{"type": "callback", "value": {"kind": cards.KIND, "briefing": DATE}}])
        self.assertIn("另有 2 个没列出", body)  # 7 bugs, 5 a day.

    def test_the_breaker_is_said_at_the_top_and_on_the_title_bar(self):
        card = cards.briefing_card(self.view(), DATE)
        first = card["body"]["elements"][0]
        self.assertIn("自动修已暂停", first["content"])
        self.assertEqual(first["icon"]["color"], "red")
        self.assertIn({"tag": "text_tag", "text": {"tag": "plain_text", "content": "自动修已暂停"}, "color": "red"},
                      card["header"]["text_tag_list"])
        calm = cards.briefing_card(self.view(briefing=briefings.parse({**DAY, "circuit_breaker": False})), DATE)
        self.assertNotIn("自动修已暂停", texts(calm))

    def test_no_candidate_is_said_without_a_form(self):
        parsed = briefings.parse({**DAY, "today_features": []})
        card = cards.briefing_card(self.view(briefing=parsed, offer=briefings.Offer((), 2, 0), status=briefings.NOTHING), DATE)
        self.assertEqual(find(card, "form"), [])
        self.assertIn("今天没有待选的 feature", texts(card))
        self.assertIn("另有 2 个候选", texts(card))

    def test_a_confirmed_card_says_each_pick_who_when_and_what_reached_the_lead(self):
        card = cards.briefing_card(self.view(status=briefings.CONFIRMED, picked=("dark-cards",), decided_at=SENT_AT + 600,
                                             wake="queued", project="Covey 体验"), DATE)
        body = texts(card)
        self.assertEqual(find(card, "form"), [])
        self.assertIn("已确认 · 开工 1 项 · 跳过 2 项", card["header"]["subtitle"]["content"])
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

    def click(self, picks=(), *, operator="owner", event_id="ev1", message_id="om_brief_1", now=SENT_AT + 600, form=None):
        event = {"event_id": event_id, "operator_id": operator, "chat_id": GROUP, "message_id": message_id,
                 "action_value": {"kind": cards.KIND, "briefing": DATE},
                 "form_value": form if form is not None else {f"pick_{i}": i in picks for i in range(3)}}
        clock = mock.Mock(wraps=time)
        clock.time.return_value = now
        with mock.patch.object(panel, "time", clock):
            self.app.handle_card_action_event(event, self.ctx)
        return [line for line in self.logs if "card action" in line][-1].split("outcome=")[1].split()[0]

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
        self.assertIn("<at id=owner></at>", texts(self.created[0]))

    def test_no_config_no_briefing_or_one_out_of_shape_sends_nothing(self):
        (briefings.folder(self.state) / "config.json").unlink()
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        write_json(briefings.folder(self.state) / "config.json", {"chat_id": GROUP, "project_id": self.pid})
        briefings.briefing_path(self.state, DATE).unlink()
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        write_json(briefings.briefing_path(self.state, DATE), {**DAY, "today_features": "x"})
        self.feature.tick(self.ctx, now=SENT_AT + 30)
        self.assertEqual(self.created, [])
        self.assertFalse(briefings.card_path(self.state, DATE).exists())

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

    def test_candidates_in_their_cooldown_are_not_offered(self):
        briefings.cool_down(self.state, [(briefings.Feature("fold-digest", "汇总按专项折叠"), briefings.SKIPPED)],
                            briefing_id="2026-12-10", now=SENT_AT - 86400, days=14)
        record = self.sent()
        self.assertEqual(record["features"], ["dark-cards", "web-search"])
        self.assertIn("另有 1 个候选 14 天内跳过或开工过", texts(self.created[0]))

    # -- confirmed -----------------------------------------------------------------------------------------------------

    def test_anyone_but_the_owner_changes_nothing_and_is_told_once(self):
        self.sent()
        with mock.patch.object(self.app.runtime.access, "active", return_value=True):
            outcomes = {self.click((0,), operator="ou_someone_else", event_id=f"ev{i}") for i in range(2)}
        self.assertEqual(self.app.messenger.send_message.call_count, 1)
        said = self.app.messenger.send_message.call_args
        self.assertEqual((said.args[1], said.args[2], said.kwargs["reply_to_message_id"]), (GROUP, panel.OTHERS, "om_brief_1"))
        self.assertEqual(self.record_now()["status"], briefings.OPEN)
        self.assertEqual(self.ledger(), {})
        self.assertEqual((self.puts(), self.queued), ([], []))
        self.assertEqual(outcomes, {"owner_only"})

    def test_nothing_ticked_skips_all_and_wakes_nobody(self):
        self.sent()
        self.click(())
        record = self.record_now()
        self.assertEqual((record["status"], record["picked"], record["decided_by"]), (briefings.CONFIRMED, [], "owner"))
        self.assertEqual({slug: item["status"] for slug, item in self.ledger().items()},
                         {"fold-digest": "skipped", "dark-cards": "skipped", "web-search": "skipped"})
        self.assertEqual({item["expires_at"] for item in self.ledger().values()}, {SENT_AT + 600 + 14 * 86400})
        self.assertEqual(self.queued, [])
        card = self.puts()[-1].card
        self.assertEqual(find(card, "form"), [])
        self.assertIn("全部跳过，没有唤醒负责人", texts(card))

    def test_the_picks_go_to_the_lead_as_the_owners_words_and_the_card_says_so(self):
        self.sent()
        self.assertEqual(self.click((0, 2)), "daily_briefing_confirmed")
        self.assertEqual({slug: item["status"] for slug, item in self.ledger().items()},
                         {"fold-digest": "picked", "dark-cards": "skipped", "web-search": "picked"})
        self.assertEqual(len(self.queued), 1)
        turn = self.queued[0]
        self.assertEqual((turn.topic, turn.chat, turn.message), (self.lead, DM, "briefing-" + self.app.voice.safe_key(DATE)))
        self.assertEqual(turn.content, "群日报勾选开工：汇总按专项折叠、网页里搜历史")
        self.assertIn("1. 汇总按专项折叠（slug fold-digest）：三个人都说汇总太长", turn.prompt_content)
        self.assertIn("没勾的 1 项 14 天内不再推荐：卡片深色对比度", turn.prompt_content)
        self.assertIn("自动修已暂停：连续 3 次自动修失败", turn.prompt_content)
        self.assertEqual((turn.source["kind"], turn.source["via"]), (turn_source.OWNER, "card"))
        self.assertEqual((turn.handoff["kind"], turn.handoff["source_message_id"]), ("daily_briefing", "om_brief_1"))
        record = self.record_now()
        self.assertEqual((record["picked"], record["wake"], record["project"]), (["fold-digest", "web-search"], "queued",
                                                                                 "Covey 体验"))
        puts = self.puts()
        self.assertEqual([call.data["sequence"] for call in puts], [1])
        self.assertIn("已交给专项「Covey 体验」的负责人，它新开了一轮", texts(puts[-1].card))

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
        self.assertEqual(self.click((1, 2), event_id="ev1"), "duplicate")
        self.assertEqual(self.click((1, 2), event_id="ev2", now=SENT_AT + 900), "daily_briefing_done")
        self.assertEqual(self.ledger(), ledger)
        self.assertEqual(self.record_now()["picked"], ["fold-digest"])
        self.assertEqual(len(self.queued), 1)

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
        self.assertEqual(self.queued, [])
        self.feature.tick(self.ctx, now=SENT_AT + 600 + panel.WAKE_AFTER + 5)
        self.assertEqual(len(self.queued), 1)
        self.feature.tick(self.ctx, now=SENT_AT + 600 + panel.WAKE_AFTER * 3)
        self.assertEqual(len(self.queued), 1)

    # -- the command line ----------------------------------------------------------------------------------------------

    def test_preview_prints_the_whole_card_and_sends_or_writes_nothing(self):
        before = sorted(str(path) for path in briefings.folder(self.state).rglob("*"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = panel.main(["preview", "--state-dir", str(self.state), "--date", DATE])
        self.assertEqual(code, 0)
        card = json.loads(out.getvalue())
        self.assertEqual((card["schema"], card["header"]["template"]), ("2.0", "blue"))
        self.assertEqual(len(find(card, "checker")), 3)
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


if __name__ == "__main__":
    unittest.main()
