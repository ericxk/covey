"""夜间自动推进 (core/night_auto_advance.py, app/panels/night_auto_advance.py): off unless the owner turns it on in web settings; only
a card whose every question the asking turn marked ``night_auto`` and that is safe to pick for goes on, in the quiet hours, with
its recommended options, as the Bridge's answer (never the owner's word, decision or approval)."""
from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import answers
from covey.app.answers import AUTO, AnswerBy, answer_message, continuation_source, submitted_answer
from covey.app.panels.night_auto_advance import NightAutoAdvance
from covey.app.web import web_pairing
from covey.cards import settings_rows
from covey.cards.question_cards import question_card, question_element, settled_line, settled_summary, settled_title
from covey.core import butler_settings, checkpoint, night_auto_advance as night, quiet_hours, turn_source
from covey.core.state import write_json
from test_questions import QuestionFixture, text_of
from test_web_settings import SettingsCase

ZONE = quiet_hours.ZONE
NIGHT = datetime.datetime(2026, 12, 11, 2, 0, tzinfo=ZONE).timestamp()  # Inside 22:00-09:00.
DAY = datetime.datetime(2026, 12, 11, 14, 0, tzinfo=ZONE).timestamp()
END = datetime.datetime(2026, 12, 11, 9, 0, tzinfo=ZONE).timestamp()
ON = butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=10)


def allowed(**extra):
    """One question the asking turn allowed to go on, its first option marked 推荐."""
    return {"id": "fmt", "header": "格式", "question": "导出用哪种格式？", "night_auto": True,
            "options": [{"label": "CSV（推荐）", "description": "表格软件直接打开"}, {"label": "JSON"}], **extra}


def record(*questions, **extra):
    return {"token": "b" * 16, "topic_id": "t" * 16, "chat_id": "oc_chat", "job_id": 7, "status": "pending",
            "blocking": True, "created_at": NIGHT, "questions": list(questions or [allowed()]), **extra}


class RulesTest(unittest.TestCase):
    def test_only_questions_marked_by_the_asking_turn_and_safe_to_pick_for_may_go_on(self):
        self.assertEqual(night.refusal(record()), "")
        refused = {
            "not marked": {k: v for k, v in allowed().items() if k != "night_auto"},
            "marked false": allowed(night_auto=False),
            "deploy by kind": allowed(kind="deploy"),
            "owner_asked": allowed(kind="owner_asked"),
            "blocked": allowed(kind="blocked"),
            # Its words raise it whatever it declares: the allow list never lowers what the words say.
            "push to remote words": allowed(question="要不要 git push 到 main？"),
            "delete words": allowed(question="清理旧目录用哪种方式？"),
            "approval option": allowed(options=[{"label": "同意（推荐）", "grants_approval": True}, {"label": "不同意"}]),
            "approval payload": allowed(approval={"kind": "deploy"}),
            "secret": allowed(isSecret=True),
            "free text": allowed(options=[]),
            "no recommended": allowed(options=[{"label": "CSV"}, {"label": "JSON"}]),
            "two recommended": allowed(options=[{"label": "CSV（推荐）"}, {"label": "JSON（推荐）"}]),
        }
        for name, question in refused.items():
            with self.subTest(name):
                self.assertTrue(night.refusal(record(question)))
        # One question of the card not allowed holds the whole card.
        self.assertTrue(night.refusal(record(allowed(), {**allowed(), "id": "b", "night_auto": False})))

    def test_the_picks_are_the_recommended_options_as_a_click_sends_them(self):
        several = allowed(id="cols", multiple=True, options=[{"label": "名字（推荐）"}, {"label": "邮箱"},
                                                              {"label": "电话", "recommended": True}])
        found = night.picks(record(allowed(), several))
        self.assertEqual(found, {"option_0": "0", "option_1": ["0", "2"]})
        given = answers.form_answers(record(allowed(), several)["questions"], found)
        self.assertEqual(given, {"fmt": {"answers": ["CSV（推荐）"]}, "cols": {"answers": ["名字（推荐）", "电话"]}})

    def test_a_card_is_stamped_only_in_the_quiet_hours_with_the_setting_on_and_time_left(self):
        stamped = night.stamp(record(), ON, NIGHT)
        self.assertEqual(stamped, {"auto_advance": {"at": NIGHT + 600, "wait": 600, "until": END}})
        self.assertEqual(night.stamp(record(), butler_settings.Settings(quiet_hours="22:00-09:00"), NIGHT), {})  # Never set.
        self.assertEqual(night.stamp(record(), butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=0), NIGHT), {})
        self.assertEqual(night.stamp(record(), ON, DAY), {})
        self.assertEqual(night.stamp(record(), ON, END - 300), {})  # Its wait would run past the quiet hours.
        self.assertEqual(night.stamp(record(), butler_settings.Settings(quiet_hours="off", night_auto_advance=10), NIGHT), {})
        self.assertEqual(night.stamp(record(allowed(kind="spend")), ON, NIGHT), {})

    def test_a_card_shown_late_gets_its_whole_wait_from_then_or_loses_its_stamp(self):
        stamped = {**record(), **night.stamp(record(), ON, NIGHT)}
        self.assertIs(night.on_show(stamped, NIGHT + 30), stamped)  # Shown at once: the card already says its time.
        later = night.on_show(stamped, NIGHT + 1800)
        self.assertEqual(later["auto_advance"]["at"], NIGHT + 2400)
        self.assertNotIn("auto_advance", night.on_show(stamped, END - 120))
        self.assertEqual(night.on_show(record(), NIGHT), record())  # Never stamped: nothing to move.

    def test_the_verdict_waits_answers_or_drops(self):
        shown = {**record(question_message_id="om_q"), **night.stamp(record(), ON, NIGHT)}
        self.assertEqual(night.verdict(shown, ON, NIGHT + 60), night.WAIT)
        self.assertEqual(night.verdict(shown, ON, NIGHT + 600), night.DUE)
        self.assertEqual(night.verdict({**shown, "question_message_id": ""}, ON, NIGHT + 600), night.WAIT)  # Not sent yet.
        self.assertEqual(night.verdict({**shown, "display_pending": True}, ON, NIGHT + 600), night.WAIT)
        for settings in (butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=0),
                         butler_settings.Settings(quiet_hours="off", night_auto_advance=10)):
            with self.subTest(settings):
                self.assertNotIn(night.verdict(shown, settings, NIGHT + 600), (night.DUE, night.WAIT))
        self.assertNotIn(night.verdict(shown, ON, END + 1), (night.DUE, night.WAIT))

    def test_the_open_card_says_when_and_the_answered_one_how(self):
        shown = {**record(), **night.stamp(record(), ON, NIGHT)}
        self.assertEqual(night.hint(shown), "夜间自动推进：02:10 前没人回，就按推荐项继续")
        self.assertEqual(night.hint(record()), "")
        self.assertIn("用户 10 分钟没回", night.note(shown))
        self.assertIn("夜里 10 分钟没人回", night.settled_words(shown))


class SettingsFileTest(unittest.TestCase):
    def test_off_by_default_and_never_written_until_the_owner_sets_it(self):
        self.assertIsNone(butler_settings.Settings().night_auto_advance)
        self.assertNotIn("night_auto_advance", butler_settings.to_json(butler_settings.Settings()))
        self.assertEqual(butler_settings.to_json(butler_settings.Settings(night_auto_advance=0))["night_auto_advance"], 0)
        self.assertEqual(butler_settings.from_json({"night_auto_advance": 20}).night_auto_advance, 20)
        self.assertEqual(butler_settings.from_json({"night_auto_advance": "off"}).night_auto_advance, 0)
        self.assertIsNone(butler_settings.from_json({}).night_auto_advance)
        self.assertIsNone(butler_settings.from_json({"night_auto_advance": "soon"}).night_auto_advance)
        for raw, want in (("10", 10), (False, 0), ("0", 0), (999, None), (-1, None), ("1.5", None), (True, None)):
            with self.subTest(raw):
                self.assertEqual(butler_settings.parse_night_auto_advance(raw), want)

    def test_the_quiet_hours_read_from_settings_already_read(self):
        self.assertEqual(quiet_hours.window(settings=ON), (22 * 60, 9 * 60))
        self.assertEqual(quiet_hours.ends(NIGHT, settings=ON), END)
        self.assertFalse(quiet_hours.quiet(DAY, settings=ON))


class PromptTest(unittest.TestCase):
    def test_the_rule_is_given_only_while_the_setting_is_on(self):
        self.assertNotIn(checkpoint.NIGHT_AUTO_RULE, checkpoint.checkpoint_rules())
        self.assertIn(checkpoint.NIGHT_AUTO_RULE, checkpoint.checkpoint_rules(night_auto=True))
        self.assertIn('"night_auto":true', checkpoint.NIGHT_AUTO_RULE)

    def test_a_topics_turn_is_told_once_the_owner_turned_it_on(self):
        from covey.app.turns.runs import Runs

        runs, job = Runs.__new__(Runs), SimpleNamespace(topic_id="ab" * 16, chat_id="oc")
        with tempfile.TemporaryDirectory() as tmp, mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)):
            ctx = SimpleNamespace(options={}, topic_id="ab" * 16, state_dir=Path(tmp))
            self.assertNotIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job))
            write_json(Path(tmp) / butler_settings.FILE, {"night_auto_advance": 10})
            self.assertIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job))
            self.assertIn(checkpoint.NIGHT_AUTO_RULE, Runs.checkpoint_rules(runs, ctx, job, resumed=True))


class AnswerTest(QuestionFixture, unittest.TestCase):
    def save(self, **extra):
        saved = {**self.record, "questions": [allowed()], "created_at": NIGHT, **night.stamp(record(), ON, NIGHT),
                 "question_message_id": "om_q", **extra}
        self.path.write_text(json.dumps(saved, ensure_ascii=False))
        return saved

    def bridge(self):
        return AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO)

    def test_the_bridge_answers_with_the_recommended_options_never_as_the_owner(self):
        self.save()
        fields = {**night.picks(self.save()), night.FIELD: True}
        with mock.patch("covey.app.project.project_context.memstore.add_decision") as decided:
            self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-x", by=self.bridge())
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "answered")
        self.assertEqual(saved["response_kind"], night.KIND)
        self.assertEqual(saved["answers"], {"fmt": {"answers": ["CSV（推荐）"]}})
        self.assertEqual(saved["answer_by"], {"party": "bridge", "channel": "auto"})
        self.assertNotIn("chose_recommended", saved)
        self.assertIn("夜间自动推进", saved["supplement"])
        decided.assert_not_called()  # Never noted as the owner's decision.
        source = continuation_source(saved)
        self.assertEqual((source["kind"], source["asserted_by"], source["level"]),
                         (turn_source.ANSWER_FOR, turn_source.PARTY_BRIDGE, turn_source.LEVEL_AGENT))
        shown, text, _ = answer_message(saved, saved["answers"], "", [])
        self.assertTrue(shown.startswith(answers.ANSWER_START))  # The answer's parsers read it as any answer.
        self.assertIn("不算同意或授权", text)
        self.assertTrue(answers.answer_title(saved, saved["answers"]).startswith("夜间自动推进："))

    def test_only_the_bridge_may_submit_it_and_only_on_a_card_it_may_answer(self):
        self.save()
        fields = {"option_0": "0", night.FIELD: True}
        owner = AnswerBy(party=turn_source.PARTY_OWNER, channel="card", open_id="ou_user")
        with self.assertRaises(ValueError):
            self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-x", by=owner)
        self.save(questions=[allowed(night_auto=False)])
        with self.assertRaises(ValueError):
            self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-y", by=self.bridge())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["status"], "pending")

    def test_submitted_answer_ignores_other_fields_of_the_bridges_form(self):
        saved = self.save()
        given, response = submitted_answer(saved, {night.FIELD: True, "option_0": "1", "answer_0": "随便"})
        self.assertEqual(given, {"fmt": {"answers": ["CSV（推荐）"]}})
        self.assertEqual(response["response_kind"], night.KIND)

    def watcher(self, minutes):
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": minutes})
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        return NightAutoAdvance(self.app.runtime, topics), SimpleNamespace(state_dir=self.ctx_topic.state_dir)

    def test_the_watcher_answers_a_due_card_and_waits_on_one_not_due(self):
        self.save()
        watcher, ctx = self.watcher(10)
        self.assertEqual(watcher.tick(ctx, now=NIGHT + 60), [])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["status"], "pending")
        with mock.patch.object(self.app.questions, "submit_answer", wraps=self.app.questions.submit_answer) as submit:
            self.assertEqual(watcher.tick(ctx, now=NIGHT + 600), [self.token])
        by = submit.call_args.kwargs["by"]
        self.assertEqual((by.party, by.channel), ("bridge", "auto"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["response_kind"], night.KIND)

    def test_the_watcher_drops_the_stamp_once_the_owner_turned_it_off(self):
        self.save()
        watcher, ctx = self.watcher(0)
        with mock.patch.object(self.app.questions, "paint_question_state") as paint:
            self.assertEqual(watcher.tick(ctx, now=NIGHT + 60), [])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn("auto_advance", saved)
        paint.assert_called_once()
        self.assertNotIn("夜间自动推进", text_of(question_element(paint.call_args.args[1])))

    def test_a_topic_no_card_can_answer_drops_the_stamp(self):
        self.save()
        watcher = NightAutoAdvance(self.app.runtime, SimpleNamespace(target=lambda *args: None))
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        self.assertEqual(watcher.tick(SimpleNamespace(state_dir=self.ctx_topic.state_dir), now=NIGHT + 600), [])
        self.assertNotIn("auto_advance", json.loads(self.path.read_text(encoding="utf-8")))

    def test_a_card_saved_at_night_is_stamped_when_registered(self):
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=NIGHT):
            path, saved, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-x", "isBlocking": True, "questions": [allowed()]},
                None, defer_question=True)
        self.assertEqual(saved["auto_advance"]["at"], NIGHT + 600)
        self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8"))["auto_advance"]["until"], END)
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=NIGHT), \
                mock.patch("covey.app.questions.native_questions.butler_settings.load") as load:
            _, plain, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-y", "isBlocking": True,
                                           "questions": [{**allowed(), "night_auto": False}]}, None, defer_question=True)
        self.assertNotIn("auto_advance", plain)
        load.assert_not_called()  # No file read for a card nobody allowed to go on.


class CardTest(unittest.TestCase):
    def test_the_open_card_has_one_grey_line_and_the_answered_card_says_it_went_on_by_itself(self):
        stamped = {**record(), **night.stamp(record(), ON, NIGHT)}
        self.assertIn("夜间自动推进：02:10 前没人回，就按推荐项继续", text_of(question_card(stamped, "T70")))
        self.assertIn("夜间自动推进：02:10 前没人回", text_of(question_element(stamped, "tag", headed=True)))
        self.assertNotIn("夜间自动推进", text_of(question_card(record(), "T70")))
        done = {**stamped, "status": "answered", "response_kind": night.KIND, "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"}, "supplement": night.note(stamped),
                "continuation_job_id": 8, "delivery_state": "running"}
        self.assertTrue(settled_title(done).startswith("#7 的提问 · 夜间已自动推进 → #8"))
        self.assertIn("夜间已自动推进：选了「CSV（推荐）」", settled_line(done)["content"])
        summary = settled_summary(done)
        self.assertIn("不算你同意", summary)
        self.assertNotIn("替他选", summary)  # The note for the model stays off the owner's card.
        self.assertNotIn("夜间自动推进：02:10", text_of(question_card(done, "T70")))


class WebTest(unittest.TestCase):
    def test_the_question_item_carries_when_it_goes_on_and_how_it_closed(self):
        stamped = {**record(question_message_id="om_q"), **night.stamp(record(), ON, NIGHT)}
        self.assertEqual(web_pairing.question(stamped, "t" * 16, 1)["auto_advance_at"], NIGHT + 600)
        self.assertIsNone(web_pairing.question(record(question_message_id="om_q"), "t" * 16, 1)["auto_advance_at"])
        done = {**stamped, "status": "answered", "response_kind": night.KIND, "answered_at": NIGHT + 600,
                "answers": {"fmt": {"answers": ["CSV（推荐）"]}}}
        item = web_pairing.question(done, "t" * 16, 1)
        self.assertEqual((item["closed_by"], item["auto_advance_at"]), ("night_auto", None))
        self.assertIn("按推荐项自动推进", web_pairing.settled_words(done))


class WebSettingsTest(SettingsCase):
    def op(self, **payload):
        """The page's ``settings`` op as Ops.run does it, from the owner (test_web_settings.py's)."""
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_the_config_reads_and_writes_the_switch_and_its_minutes(self):
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual((found["kind"], found["current"], found["minutes"], found["editable"]),
                         (settings_rows.NIGHT_AUTO_ADVANCE, "off", 0, True))
        self.assertEqual(found["options"][0], {"value": "off", "text": "关闭（默认）"})
        self.assertTrue(found["window"])  # The 夜间免打扰 hours it works in (following 早晚汇总 by default).
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="10")[0], "done")
        self.assertEqual(butler_settings.load(self.ctx.state_dir).night_auto_advance, 10)
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual((found["current"], found["minutes"]), ("10", 10))
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="off")[0], "done")
        self.assertEqual(json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())["night_auto_advance"], 0)
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="abc")[0], "failed")


if __name__ == "__main__":
    unittest.main()
