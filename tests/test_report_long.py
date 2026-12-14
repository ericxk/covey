"""用量战报五期（app/panels/report_data.py ``V2_PERIODS``）：逐日账本第 2 版的列和回补（app/panels/report_days.py）、
六份视图和它们的日期范围、覆盖率三档、话题单行本、模型换班线、里程碑和纪录墙（app/panels/report_points.py），看点和称号
（core/report_stories.py）、按看点放行的说法和去 AI 味的禁词（core/report_copy.py），以及跟着主角看点走的回执。"""
from __future__ import annotations

import json
from unittest import mock

import test_report_points as points
from test_report_points import Base, D, DAY, H, NOW, T0, V21, V22, turn, words
from covey.app.panels import report_data, report_days, report_points, report_view, usage_report
from covey.core import report_copy, report_motifs, report_stories, turn_source
from covey.core.state import write_json

setUpModule, tearDownModule = points.setUpModule, points.tearDownModule
LONG_FIELDS = ("span_days", "actual_days", "first_date", "coverage", "stories", "story", "titles")


def day_of(back) -> str:
    """``back`` 天前（0 是 T0 那天）的日期。"""
    return report_days.date_of(T0 - back * DAY + 12 * H)


def plain(test, view):
    """``view`` 的看点和称号都是能印的大白话：没有数撑不起的说法（一口气的“没停过”按看点放行）、没有去 AI 味的禁词，
    不用“你”、不用感叹号。"""
    for story in view["stories"]:
        for text in (*story["text"].values(), *story["anon"].values()):
            test.assertEqual(report_copy.flagged(text, story["key"], {story["key"]: "1"}), "", text)
            test.assertNotRegex(text, "你|!|！", text)
    for title in view["titles"]:
        for text in (title["name"], title["text"], title["anon"]):
            test.assertEqual(report_copy.flagged(text), "", text)
            test.assertNotRegex(text, "你|!|！|之王|封神|稀有度|百分位", text)


class LedgerTest(Base):
    """第 2 版的账本：从最早有记录的那天起整本回补一次，以后只重算近 30 天；新几列没有数时是 None，不是 0。"""

    def test_a_first_ledger_is_filled_from_the_first_day_with_the_new_columns(self):
        hands = {"commands": 5, "failed_commands": 1, "edits": 2, "files": 1, "subagents": 0}
        self.put(turn(T0 - 49 * DAY + 9 * H, T0 - 49 * DAY + 11 * H, model="claude-opus-5-5", effort="xhigh",
                      input_tokens=100, cache_read_tokens=60, output_tokens=10, hands=hands))
        self.put(turn(D + 3 * H, D + 4 * H, model="opus"))  # No tokens, no hands; 03:00–04:00 is night.
        folder = usage_report.folder(self.state)
        found = report_days.keep(folder, self.found(), NOW, log=print)
        ledger = found.ledger
        self.assertEqual((found.first, ledger["filled"], ledger["v"]), (day_of(49), day_of(49), report_days.VERSION))
        self.assertEqual(len(ledger["rows"]), 50)  # Every day from the first to today, not only the last 30.
        first = ledger["rows"][day_of(49)]
        self.assertEqual(first["tokens"], {"input": 100, "cache": 60, "output": 10})
        self.assertEqual(first["hands"], {"commands": 5, "failed": 1, "edits": 2, "files": 1, "subagents": 0})
        self.assertEqual((first["untracked"], first["hands_untracked"], first["deep"], first["night"]), (0, 0, 2.0, 0.0))
        self.assertEqual(first["models"], {"Opus": [1, 2.0]})  # claude-opus-5-5 and opus are one family.
        last = ledger["rows"][day_of(1)]
        self.assertEqual((last["tokens"], last["hands"], last["untracked"], last["hands_untracked"]), (None, None, 1, 1))
        self.assertEqual((last["models"], last["night"]), ({"Opus": [1, 1.0]}, 1.0))
        empty = ledger["rows"][day_of(30)]
        self.assertEqual((empty["hours"], empty["tokens"], empty["hands"], empty["models"]), (0, None, None, {}))
        self.assertEqual(json.loads((folder / report_days.LEDGER).read_text()), json.loads(json.dumps(ledger)))

    def test_an_older_ledger_is_filled_once_and_then_only_the_window(self):
        folder = usage_report.folder(self.state)
        write_json(folder / report_days.LEDGER, {"v": 1, "rows": {"2026-09-01": dict.fromkeys(report_days.ROW_FIELDS, 1)}})
        self.put(turn(T0 - 40 * DAY + 9 * H, T0 - 40 * DAY + 10 * H))
        self.put(turn(D + 9 * H, D + 10 * H))
        with mock.patch.object(report_days, "fresh", wraps=report_days.fresh) as fresh:
            first = report_days.keep(folder, self.found(), NOW, log=print)
            again = report_days.keep(folder, self.found(), NOW, log=print)
        self.assertEqual([call.args[2] for call in fresh.call_args_list], [day_of(40), None])
        self.assertEqual((first.ledger["filled"], again.ledger["filled"]), (day_of(40), day_of(40)))
        self.assertIn(day_of(40), again.ledger["rows"])  # Out of the 30 days now read: kept from the filled ledger.
        old = again.ledger["rows"]["2026-09-01"]  # A row of the first version: its new columns unknown, not 0.
        self.assertEqual((old["hours"], old["tokens"], old["models"], old["night"]), (1, None, None, None))
        self.assertEqual(json.loads((folder / report_days.LEDGER).read_text())["v"], report_days.VERSION)

    def test_reading_without_writing_fills_in_memory_only(self):
        folder = usage_report.folder(self.state)
        write_json(folder / report_days.LEDGER, {"v": 1, "rows": {}})
        self.put(turn(T0 - 40 * DAY + 9 * H, T0 - 40 * DAY + 10 * H))
        found = report_days.attach(folder, self.found(), NOW)
        self.assertIn(day_of(40), found.ledger["rows"])
        self.assertEqual(json.loads((folder / report_days.LEDGER).read_text()), {"v": 1, "rows": {}})


class ViewsTest(Base):
    """六份视图：v2.1、v2.2 的字段一个不少，加上真实的日期范围、实际天数和覆盖率；只认前三份的旧网页照旧能用。"""

    def test_six_views_say_their_own_range_and_days(self):
        for back in range(40, -1, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 11 * H, model="opus"))
        views = usage_report.refresh(self.state, NOW)["views"]
        self.assertEqual(set(views), {"daily", "daily_live", "weekly_7d", "rolling_30d", "rolling_90d", "all"})
        for key, view in views.items():
            self.assertEqual([name for name in (*V21, *V22) if name not in view["metrics"]], [], key)
            self.assertEqual([name for name in LONG_FIELDS if name not in view], [], key)
            self.assertEqual(view["actual_days"], view["metrics"]["days"], key)
            self.assertEqual(view["first_date"], day_of(40), key)
            self.assertIn(view["story"], report_stories.leads(view["stories"]), key)
            plain(self, view)
        self.assertEqual([views[key]["span_days"] for key in ("daily", "weekly_7d", "rolling_30d", "rolling_90d", "all")],
                         [1, 7, 30, 90, None])
        self.assertEqual(views["weekly_7d"]["label"], f"近 7 天周报 · {day_of(6)[5:].replace('-', '.')}–11.04*")
        month = views["rolling_30d"]
        self.assertEqual((month["since"], month["actual_days"]), (day_of(29), 30))
        self.assertEqual(month["label"], f"近 30 天 · {day_of(29)[5:].replace('-', '.')}–11.04*")
        self.assertEqual((len(month["series"]["matrix"]), len(month["series"]["weeks"])), (30, 5))
        self.assertEqual(month["series"]["weeks"][0]["days"], 2)  # From the last day back by 7: the first week is short.
        quarter = views["rolling_90d"]
        self.assertEqual((quarter["since"], quarter["actual_days"]), (day_of(40), 41))
        self.assertEqual(quarter["label"], "近 90 天 · 有记录的 41 天 · 09.25–11.04*")
        self.assertEqual(quarter["series"]["matrix"], [])  # Days by hours only up to 30 days.
        self.assertEqual(views["all"]["label"], "全部 · 2026.09.25 起 · 41 天*")
        self.assertNotEqual(views["all"]["story"], quarter["story"])  # Same days, another story.
        for key in ("daily", "daily_live", "weekly_7d"):
            self.assertNotIn("weeks", views[key]["series"])
            self.assertNotIn("models", views[key]["series"])

    def test_the_report_and_the_butler_tool_stay_on_two_periods(self):
        self.assertEqual(usage_report.tool_ask({"period": "rolling_30d"}).period, "")
        self.assertEqual(usage_report.asked("/report 30天").period, "")
        self.assertEqual(report_data.ASK_PERIODS, ("daily", "weekly_7d"))
        self.assertEqual(report_motifs.by_id("m01").weight("all"), report_motifs.by_id("m01").weight("weekly_7d"))
        motif, variant = report_motifs.draw("rolling_90d", report_motifs.stream(7))
        self.assertLess(variant, motif.variants)


class CoverageTest(Base):
    """后来才开始记的数：九成以上照用，五成到九成只当辅证（带自哪天起），不到五成藏起来。"""

    def test_full_aux_and_off(self):
        for back in range(29, -1, -1):
            tokens = {"input_tokens": 100, "cache_read_tokens": 50, "output_tokens": 10} if back < 20 else {}
            hands = {"hands": {"commands": 30, "failed_commands": 0, "edits": 1, "files": 1, "subagents": 0}} if back < 5 else {}
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 10 * H, model="opus", **tokens, **hands))
        view = self.points("rolling_30d")
        coverage = view["coverage"]
        # 20 of 30 rounds have tokens; from 11 days before the first of them on, nine in ten have.
        self.assertEqual(coverage["tokens"], {"share": round(20 / 30, 4), "since": day_of(21), "level": "aux"})
        self.assertEqual(coverage["hands"]["level"], "off")
        self.assertTrue({"hands", "fiercest"} <= set(view["hidden"]))
        self.assertEqual(coverage["models_by_hours"], {"share": 1.0, "since": None, "level": "full"})
        # No lead ever sent work: the whole period is as it always was, not missing.
        self.assertEqual(coverage["delegation"]["level"], "full")
        story = next(each for each in report_stories.stories(view, "rolling_30d") if each["key"] == "tokens")
        self.assertEqual((story["role"], story["since"]), ("aux", day_of(21)))
        self.assertNotIn("tokens", report_stories.leads(report_stories.stories(view, "rolling_30d")))

    def test_a_short_period_never_turns_aux_out_of_nothing(self):
        for back in range(6, -1, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 10 * H, model="opus", input_tokens=10,
                          output_tokens=1))
        coverage = self.points("weekly_7d")["coverage"]
        self.assertEqual({key for key, entry in coverage.items() if entry["level"] == "aux"}, set())


class BookTest(Base):
    """话题单行本：跨了两天以上的普通话题里投入最多的那个，只有数和日期；主战场看全部跑过的话题。"""

    def test_the_topic_over_most_days_without_its_title(self):
        self.topic("a" * 16)
        self.topic("b" * 16)
        for back in (3, 2, 1):
            for n in range(4):
                self.put(turn(T0 - back * DAY + (9 + n) * H, T0 - back * DAY + (10 + n) * H, topic_id="a" * 16,
                              chat_id="oc_fake", title="机密话题标题"))
        self.put(turn(D + 14 * H, D + 23 * H, topic_id="b" * 16, chat_id="oc_fake"))  # More hours, one day.
        view = self.points("weekly_7d")
        self.assertEqual(view["metrics"]["book"], {"rounds": 12, "days": 3, "hours": 12.0, "since": day_of(3),
                                                   "until": day_of(1)})
        self.assertNotIn("book", view["hidden"])
        story = next(each for each in report_stories.stories(view, "weekly_7d") if each["key"] == "book")
        self.assertEqual(story["text"], {"title": "一个话题追了 3 天", "sub": f"{day_of(3)[5:].replace('-', '.')} 到 "
                                                                          f"{day_of(1)[5:].replace('-', '.')}，一共 12 轮"})
        text = json.dumps(view, ensure_ascii=False)
        for canary in ("a" * 16, "机密话题标题", "oc_fake"):
            self.assertNotIn(canary, text)
        daily = self.points()
        self.assertIsNone(daily["metrics"]["book"])
        self.assertIn("book", daily["hidden"])

    def test_a_topic_quiet_for_weeks_still_has_its_place(self):
        self.topic("a" * 16, project=("proj001", "老专项"))
        self.put(turn(T0 - 20 * DAY + 9 * H, T0 - 20 * DAY + 19 * H, topic_id="a" * 16, chat_id="oc_fake"))
        self.put(turn(D + 9 * H, D + 10 * H))
        field = self.points("rolling_30d")["metrics"]["battlefield"]
        self.assertEqual(field["rows"][0]["name"], "老专项")

    def test_a_quiet_topic_is_not_read_again(self):
        self.topic("a" * 16, project=("proj001", "一"))
        first = report_data.place_of(self.state, "a" * 16, "oc_fake")
        # Another size: two writes in the same clock tick keep the stamp (mtime_ns, size) only if the size is the same too.
        self.topic("a" * 16, project=("proj002", "第二个专项"))
        self.assertEqual(report_data.place_of(self.state, "a" * 16, "oc_fake", recheck=False), first)
        self.assertNotEqual(report_data.place_of(self.state, "a" * 16, "oc_fake"), first)


class ModelLineTest(Base):
    """近 30 天起的模型换班线：逐日、逐周的新开轮数，谁当了几天第一，交替换班和首见日期。"""

    def test_who_led_each_day_and_the_two_swaps(self):
        for back in range(29, -1, -1):
            lead, other = ("gpt-6-astra", "claude-opus-5-5") if back == 10 else ("claude-opus-5-5", "gpt-6-astra")
            at = T0 - back * DAY + 9 * H
            for n, model in enumerate((lead, lead, lead, other)):
                self.put(turn(at + n * 600, at + n * 600 + 300, model=model))
        view = self.points("rolling_30d")
        lines, shifts = view["series"]["models"], view["metrics"]["model_shifts"]
        self.assertEqual(lines["names"], ["Opus", "GPT-6 Astra"])
        self.assertEqual((len(lines["days"]), len(lines["weeks"])), (30, 5))
        self.assertEqual(lines["days"][19], {"date": day_of(10), "rounds": {"Opus": 1, "GPT-6 Astra": 3}, "other": 0,
                                             "lead": "GPT-6 Astra"})
        self.assertEqual(shifts["lead_days"], {"Opus": 29, "GPT-6 Astra": 1})
        self.assertEqual([(each["date"], each["from"], each["to"]) for each in shifts["swaps"]],
                         [(day_of(10), "Opus", "GPT-6 Astra"), (day_of(9), "GPT-6 Astra", "Opus")])
        self.assertEqual((shifts["alternation"]["since"], shifts["alternation"]["until"]), (day_of(10), day_of(9)))
        self.assertEqual(shifts["current"], {"name": "Opus", "since": day_of(9), "days": 10})
        self.assertEqual([(each["name"], each["date"]) for each in shifts["first_seen"]],
                         [("Opus", day_of(29)), ("GPT-6 Astra", day_of(29))])
        story = next(each for each in report_stories.stories(view, "rolling_30d") if each["key"] == "model_shifts")
        self.assertEqual(story["text"]["title"], "GPT-6 Astra 和 Opus 2 天里换了两回第一")
        self.assertIn("shift_clerk", [each["key"] for each in report_stories.titles(view, "rolling_30d")])
        self.assertIn("model_shifts", self.points("weekly_7d")["hidden"])  # Seven days are too few for a line.

    def test_a_day_without_models_is_unknown_not_none_run(self):
        figures = {"series": {"days": [{"date": "2026-10-01"}, {"date": "2026-10-02"}]}}
        ledger = {"rows": {"2026-10-01": {"models": None},
                           "2026-10-02": {"models": {"Opus": [3, 1.0], "GPT-6 Astra": [1, 0.5]}}}}
        lines, shifts, hidden = report_points.model_lines("rolling_30d", figures, ledger)
        self.assertEqual(lines["days"][0], {"date": "2026-10-01", "rounds": None, "other": None, "lead": None})
        self.assertEqual(lines["days"][1]["lead"], "Opus")
        self.assertEqual(hidden, [])


class MilestoneTest(Base):
    """里程碑（整数关口第一次跨过的那天）和全部这一档的首日、纪录墙。"""

    def put_days(self):
        for back in range(11, -1, -1):
            at = T0 - back * DAY + 9 * H
            for n in range(10):
                self.put(turn(at + n * 360, at + (n + 1) * 360))
        self.put(turn(T0 - 5 * DAY + 13 * H, T0 - 5 * DAY + 16 * H))  # One day with three hours more.

    def test_the_first_crossing_and_what_is_left(self):
        self.put_days()
        view = self.points("rolling_30d")
        self.assertEqual(view["metrics"]["milestones"], [{"key": "created", "value": 100, "date": day_of(2)}])
        self.assertEqual(view["metrics"]["next_milestones"], [{"key": "created", "value": 1000, "left": 879},
                                                              {"key": "hours", "value": 100, "left": 85.0}])
        story = next(each for each in report_stories.stories(view, "rolling_30d") if each["key"] == "milestone")
        self.assertEqual(story["text"], {"title": f"{day_of(2)[5:].replace('-', '.')}，跨过第 100 轮",
                                         "sub": "离 1,000 还差 879 轮"})
        week = self.points("weekly_7d")  # The crossing is in these 7 days too, but not a story for a week.
        self.assertEqual(week["metrics"]["milestones"], view["metrics"]["milestones"])
        self.assertNotIn("milestone", [each["key"] for each in report_stories.stories(week, "weekly_7d")])

    def test_all_has_its_first_day_and_its_record_wall(self):
        self.put_days()
        found = report_days.keep(usage_report.folder(self.state), self.found(), NOW, log=print)
        view = self.points("all", found=found)
        self.assertEqual(view["metrics"]["first_day"], {"date": day_of(11), "created": 10, "hours": 1.0, "models": []})
        wall = {each["key"]: each for each in view["metrics"]["record_wall"]}
        self.assertEqual((wall["hours"]["value"], wall["hours"]["date"]), (4.0, day_of(5)))
        self.assertEqual(wall["week_hours"], {"key": "week_hours", "value": 10.0, "since": day_of(6), "until": day_of(0),
                                              "date": day_of(0)})
        self.assertTrue({"created", "nonstop", "pass_streak"} <= set(wall))
        found_stories = report_stories.stories(view, "all")
        self.assertEqual(report_stories.leads(found_stories)[0], "career")
        career = found_stories[0]
        self.assertEqual(career["text"]["title"], "第 12 天，121 轮")
        for period in ("rolling_30d", "rolling_90d"):
            self.assertTrue({"first_day", "record_wall"} <= set(self.points(period, found=found)["hidden"]), period)


class StoriesTest(Base):
    """看点排好序：少见的在前，工时只兜底；换一张轮到下一个看点，换一句不换；称号最多两个、家族不重复。"""

    def busy_day(self):
        self.put(turn(D + 1 * H, D + 23 * H))  # 22 hours without a stop.
        self.put(turn(D + 2 * H, D + 3 * H))
        self.put(turn(D + 2 * H, D + 3 * H))  # Three at once at 02:00.

    def test_the_lead_is_the_rarest_and_hours_only_when_nothing_else(self):
        self.put(turn(D + 9 * H, D + 10 * H))
        view = report_view.build(self.state, "daily", NOW, self.found())
        self.assertEqual((report_stories.leads(view["stories"]), view["story"]), (["hours"], "hours"))
        self.assertEqual(usage_report.caption(view), "日报 · 2026.11.03：昨天 AI 跑了 1 小时")
        self.busy_day()
        view = report_view.build(self.state, "daily", NOW, self.found())
        found = {each["key"]: each for each in view["stories"]}
        self.assertEqual(found["nonstop"]["text"], {"title": "01:00 到 23:00，没停过", "sub": "连着转了 22 小时"})
        self.assertEqual(report_stories.leads(view["stories"])[0], "nonstop")
        self.assertNotIn("hours", report_stories.leads(view["stories"]))
        self.assertEqual(usage_report.caption(view), "日报 · 2026.11.03：01:00 到 23:00，没停过")
        plain(self, view)

    def test_a_new_card_moves_to_the_next_story_and_a_new_caption_keeps_it(self):
        self.busy_day()
        first = report_view.build(self.state, "daily", NOW, self.found())
        leads = report_stories.leads(first["stories"])
        self.assertGreater(len(leads), 1)
        self.assertEqual(first["story"], leads[0])
        card = report_view.build(self.state, "daily", NOW, self.found(), reroll="card")
        self.assertEqual(card["story"], leads[1])
        caption = report_view.build(self.state, "daily", NOW, self.found(), reroll="caption")
        self.assertEqual(caption["story"], leads[1])
        self.assertEqual(report_view.build(self.state, "daily", NOW, self.found())["story"], leads[1])
        draws = json.loads((report_view.folder(self.state) / report_view.PICKS).read_text())["draws"]
        self.assertEqual([each["story"] for each in draws], [leads[0], leads[1], leads[1]])

    def test_draws_of_before_have_no_story(self):
        old = {"period": "daily", "date_key": "2026-11-03", "nonce": 0, "motif": "m01", "variant": 0, "at": 1,
               "poster": None, "caption": None}
        self.assertEqual(report_view.draws_of({"draws": [old]}), [{**old, "story": None}])
        self.assertEqual(report_view.draws_of({"draws": [{**old, "story": 3}]}), [])

    def fake(self, coverage=None, **metrics):
        """一期里称号要看的数，都过门槛；``metrics`` 改哪几样，``coverage`` 哪几组不够照用。"""
        m = {"days": 7, "delegation": {"lead_share": 0.8}, "minutes_per_input": 60.0, "owner_inputs": 40,
             "parallel_avg": 5.0, "nonstop": {"hours": 30.0}, "agree": {"picked": 9, "counted": 10},
             "reply": {"within5_share": 0.7}, "deep_think_share": 0.95, "book": {"days": 8, "rounds": 60},
             "battlefield": {"by": "repo", "rows": [{"name": "covey", "code": "仓库 A", "share": 0.7}], "count": 16},
             "model_shifts": None, "milestones": [], **metrics}
        levels = {key: {"level": "full"} for key in ("delegation", "leverage", "agree", "reply", "battlefield",
                                                       "deep_think_share")}
        levels.update({key: {"level": level} for key, level in (coverage or {}).items()})
        return {"metrics": m, "hidden": [], "coverage": levels, "span_days": 7, "until": "2026-11-04"}

    def test_two_titles_at_most_by_how_far_past_the_floor(self):
        found = report_stories.titles(self.fake(), "weekly_7d")
        # 话少活多 is 2.0 past its floor; 甩手掌柜 (1.6) is of the same family; 一心多用 and 一口气 tie at 1.25, by key.
        self.assertEqual([(each["name"], each["text"]) for each in found],
                         [("话少活多", "一句话换来 60 分钟的活"), ("一心多用", "平均 5 个同时在跑")])
        found = report_stories.titles(self.fake(coverage={"leverage": "aux"}), "weekly_7d")
        self.assertEqual([each["key"] for each in found], ["hands_off", "many_at_once"])  # Aux numbers name no one.
        lone = self.fake(minutes_per_input=10.0, delegation={"lead_share": 0.1}, parallel_avg=2.0, nonstop={"hours": 3.0},
                         agree={"picked": 1, "counted": 10}, reply={"within5_share": 0.1}, deep_think_share=0.2,
                         book={"days": 2, "rounds": 60},
                         battlefield={"by": "repo", "rows": [{"name": "covey", "code": "仓库 A", "share": 0.7}],
                                      "count": 2})
        found = report_stories.titles(lone, "weekly_7d")
        self.assertEqual([(each["name"], each["text"], each["anon"]) for each in found],
                         [("钉子户", "70% 的工时都在 covey", "70% 的工时都在仓库 A")])
        for name in [each[1] for each in report_stories.title_checks(report_stories.seen_of(self.fake(), "all", ""),
                                                                     self.fake()["coverage"])]:
            self.assertEqual(report_copy.flagged(name), "", name)

    def test_a_hidden_name_gives_the_code(self):
        self.topic("a" * 16, [("secret-repo", "write", "cli")])
        for n in range(4):
            self.put(turn(D + n * 5 * H, D + (n + 1) * 5 * H, topic_id="a" * 16, chat_id="oc_fake"))
        view = report_view.build(self.state, "weekly_7d", NOW, self.found(), hide_name=True)
        text = json.dumps({"stories": view["stories"], "titles": view["titles"]}, ensure_ascii=False)
        self.assertNotIn("secret-repo", text)
        self.assertIn("仓库 A", text)
        shown = report_view.build(self.state, "weekly_7d", NOW, self.found())
        field = next(each for each in shown["stories"] if each["key"] == "battlefield")
        self.assertIn("secret-repo", field["text"]["title"])
        self.assertIn("仓库 A", field["anon"]["title"])


class CopyTest(Base):
    """按看点放行的说法、去 AI 味的禁词、标了看点的文案和长周期的写法。"""

    def test_no_stop_is_said_only_for_its_story(self):
        line = {"title": "从 00:00 转到现在，没停过", "sub": "20.8 小时，还在转", "story": "nonstop"}
        self.assertEqual(report_copy.overclaims(line, {"nonstop": "20.8"}), "")
        self.assertEqual(report_copy.overclaims(line, {"nonstop": None}), "没停过")  # Hidden this period.
        self.assertEqual(report_copy.overclaims({**line, "story": "sleep"}, {"sleep": "1", "nonstop": "20.8"}), "没停过")
        self.assertEqual(report_copy.overclaims({"title": "它没停过，我睡了", "story": "nonstop"}, {"nonstop": "1"}), "睡")
        for said in ("这周 AI 狂飙 100 小时", "效率拉满", "超过 90% 的用户", "下周休假也不怕", "AI 编程之王"):
            self.assertTrue(report_copy.flagged(said), said)
        text, why = report_copy.quip_checked("这 7 天 AI 跑了 100 小时，稳稳拉满", {"hours": "100", "days": "7"})
        self.assertEqual(why, "overclaim:拉满")

    def test_a_line_marked_for_a_story_waits_for_it(self):
        bank = {"poster_templates": [
            {"id": "p1", "period": "7d", "when": [], "title": "这 {days} 天", "sub": "一句", "story": "leverage"},
            {"id": "p2", "period": "7d", "when": [], "title": "这 {days} 天", "sub": "两句"},
            {"id": "p3", "period": "30d", "when": [], "title": "近 30 天", "sub": "三句"}]}
        facts, filled = report_copy.facts_words(points_sample(), "weekly_7d")
        with mock.patch.object(report_copy, "bank", return_value=bank):
            self.assertEqual([each["id"] for each in report_copy.usable("poster_templates", "weekly_7d", facts, filled)],
                             ["p2"])
            self.assertEqual([each["id"] for each in report_copy.usable("poster_templates", "weekly_7d", facts, filled,
                                                                       "leverage")], ["p1", "p2"])
            self.assertEqual([each["id"] for each in report_copy.usable("poster_templates", "rolling_30d", facts, filled)],
                             ["p3"])

    def test_long_periods_write_dates_and_their_names(self):
        for back in range(40, -1, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 11 * H))
        self.put(words(D + 10 * H, "om_1"))
        view = self.points("rolling_30d")
        _, filled = report_copy.facts_words(view, "rolling_30d")
        self.assertRegex(filled["best_day"], r"^\d\d\.\d\d$")
        self.assertEqual(filled["created"], f"{view['metrics']['created']:,}")
        self.assertEqual(report_copy.period_name("rolling_90d", 59), "近 90 天（有记录的 59 天）")
        self.assertEqual(report_copy.period_name("rolling_90d", 90), "近 90 天")
        self.assertEqual(report_copy.period_name("all", 59), "全部 59 天")
        self.assertEqual(report_copy.big(114_110_000_000), "1,141.1 亿")


def points_sample():
    """CopyTest 用的一期 v2.1 的数（没过 report_points ``extend``：新几样当作藏起来）。"""
    return {"since": "2026-10-29", "until": "2026-11-04", "hidden": [], "series": {"hourly": [1.0] * 24},
            "metrics": {"hours": 50.0, "workdays": 6.3, "peak": 3, "peak_at": "周三 14:32", "night_hours": 0.0,
                        "night_days": 0, "weekend_hours": 0.0, "created": 40, "done": 38, "stopped": 1, "settled": 39,
                        "pass_rate": 0.97, "questions": 2, "ask_every": 20.0, "tools": [{"name": "Codex", "share": 1.0}],
                        "top_tool": {"name": "Codex", "share": 1.0}, "streak": 7, "days": 7, "active_days": 7,
                        "best_day": {"date": "2026-11-01", "weekday": "周日", "hours": 10.0}, "hot_hour": 14}}


class LeadSentTest(Base):
    """负责人派的活和亲口的话：句子里只有数；刚用两天的写“这 2 天”，不说成 7 天。"""

    def test_delegation_and_leverage_say_numbers_only(self):
        lead = turn_source.stamp(turn_source.LEAD, origin={"topic": "1" * 16})
        for n in range(6):
            self.put(turn(D + (8 + 2 * n) * H, D + (10 + 2 * n) * H, topic_id=f"{n:016d}", turn_source=lead))
        for n in range(4):
            self.put(words(D + (8 + n) * H, f"om_{n}"))
        view = report_view.build(self.state, "weekly_7d", NOW, self.found())
        found = {each["key"]: each for each in view["stories"]}
        self.assertEqual(found["delegation"]["text"]["title"], "100% 的工时花在负责人派的活上")
        # Two days of records: “这 2 天”, not seven.
        self.assertEqual(found["leverage"]["text"], {"title": "这 2 天说了 4 句话", "sub": "平均一句换来 180 分钟的活"})
        self.assertEqual(found["nonstop"]["text"]["title"], "11.03 08:00 到 20:00，没停过")
        self.assertNotIn("rhythm", found)  # 最猛的一天 wants a whole week.
        plain(self, view)
