"""夜间自动推进 (core/night_auto_advance.py, app/panels/night_auto_advance.py): off unless the owner turns it on in web settings; only
a card whose every question the asking turn marked ``night_auto`` and that is safe to pick for goes on, in the quiet hours, with
its recommended options, as the Bridge's answer (never the owner's word, decision or approval)."""
from __future__ import annotations

import contextlib
import dataclasses
import datetime
import errno
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import answers, runner_ipc
from covey.app.answers import AUTO, AnswerBy, answer_message, continuation_source, submitted_answer
from covey.app.panels import digest as digest_panel
from covey.app.panels.autonomy_recap import fuses as recap_fuses
from covey.app.panels.night_auto_advance import MAX_TRIES, NightAutoAdvance
from covey.app.web import web_autonomy, web_ops, web_pairing, web_rules, web_said
from covey.cards import digest as digest_cards, settings_rows
from covey.cards.question_cards import (HOLD_AUTO_KIND, OVERRIDE_AUTO_KIND, STOP_AUTO_KIND, question_card,
                                        question_element, settled_buttons, settled_line, settled_summary, settled_title)
from covey.core import ask_kinds, autonomy_scope, butler_settings, checkpoint, locks, night_auto_advance as night, quiet_hours
from covey.core import turn_source
from covey.core import run_dir
from covey.core.store import directory_store
from covey.core import state as state_module, store as store_module
from covey.core.harness import CONSULT, TOOL_LIMIT
from covey.core.state import write_json
from covey.core.topics import message_topic
from support.clock import answers_at
from support.records import run_files, write_job
from test_questions import QuestionFixture, text_of
from test_web_settings import SettingsCase

ZONE = quiet_hours.ZONE
NIGHT = datetime.datetime(2026, 12, 11, 2, 0, tzinfo=ZONE).timestamp()  # Inside 22:00-09:00.
DAY = datetime.datetime(2026, 12, 11, 14, 0, tzinfo=ZONE).timestamp()
END = datetime.datetime(2026, 12, 11, 9, 0, tzinfo=ZONE).timestamp()
ON = butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=10)


def allowed(**extra):
    """One question the asking turn allowed to go on, its first option marked 推荐."""
    return {"id": "fmt", "header": "格式", "question": "导出用哪种格式？", "night_auto": True, "kind": "other",
            "options": [{"label": "CSV（推荐）", "description": "表格软件直接打开"}, {"label": "JSON"}], **extra}


def went_on(count, at, topic="t" * 16):
    """``count`` cards of ``topic`` that went on by themselves at ``at``: its answered cards as the cap counts them."""
    when = datetime.datetime.fromtimestamp(at, ZONE).isoformat()
    return [{"topic_id": topic, "status": "answered", "response_kind": night.KIND, "answered_at": when,
             "answer_by": {"party": "bridge", "channel": "auto"}} for _ in range(count)]


def planned(at, wait, until, mode="night", label="夜间", level="standard"):
    """A stamp as ``stamp`` writes it (an older file's 夜间托管 is the schedule 夜间, its 忙碌托管 the temporary window)."""
    return {"at": at, "wait": wait, "until": until, "mode": mode, "level": level, "label": label, "multi": False,
            "blocked": False}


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
            # Only a question the asking turn said is none of the five: left to its words, one they miss picked for him.
            "kind left to the words": {k: v for k, v in allowed().items() if k != "kind"},
            "unknown kind": allowed(kind="urgent"),
            "热升 said other": allowed(question="批准立即热升到同事开发机吗？"),
            "install upgrade said other": allowed(question="要不要在同事开发机上执行 ./install upgrade？"),
            "正式版 said other": allowed(question="是否把本机已验的版本切出正式版？"),
            "清缓存 said other": allowed(question="要不要顺手清一下旧缓存目录？"),
            "收掉 worktree said other": allowed(question="旧的 worktree 要不要都收掉？"),
            "重启 Manager said other": allowed(question="要不要重启一下 Manager？"),
            "land said other": allowed(question="要不要直接 land 到 main？"),
            "转给 said other": allowed(question="要不要把这份报告转给同事看看？"),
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
            # A multiple choice is the owner's to pick, even with one option marked 推荐.
            "multiple choice": allowed(multiple=True),
            "multiSelect": allowed(multiSelect=True, options=[{"label": "CSV（推荐）"}, {"label": "JSON（推荐）"}]),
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
        self.assertEqual(stamped, {"auto_advance": planned(NIGHT + 600, 600, END)})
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
        self.assertNotIn(checkpoint.NIGHT_AUTO_HEAD, checkpoint.checkpoint_rules())
        # How a question is marked ("night_auto":true with its kind) is covey checkpoint's to check (tests/test_checkpoint_cli.py).
        self.assertIn("标 night_auto", checkpoint.night_auto_rule())
        self.assertNotIn('"night_auto":true', checkpoint.night_auto_rule())

    def test_a_topics_turn_is_told_once_the_owner_turned_it_on(self):
        from covey.app.turns.runs import Runs

        runs, job = Runs.__new__(Runs), SimpleNamespace(topic_id="ab" * 16, chat_id="oc")
        with tempfile.TemporaryDirectory() as tmp, mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)):
            ctx = SimpleNamespace(options={}, topic_id="ab" * 16, state_dir=Path(tmp))
            self.assertEqual(Runs.night_auto_note(runs, ctx, job), "")
            before = Runs.checkpoint_rules(runs, ctx, job), Runs.checkpoint_rules(runs, ctx, job, resumed=True)
            write_json(Path(tmp) / butler_settings.FILE, {"night_auto_advance": 10})
            with mock.patch("covey.app.turns.runs.time.time", return_value=NIGHT):
                self.assertEqual(Runs.night_auto_note(runs, ctx, job), checkpoint.night_auto_rule())
                # The rules stay as they were: the rule is the turn's tail's, so turning 托管 on changes no session's rules.
                self.assertEqual((Runs.checkpoint_rules(runs, ctx, job), Runs.checkpoint_rules(runs, ctx, job, resumed=True)),
                                 before)
            # Not a turn with a topic contract: a 协作 ask has none.
            self.assertEqual(Runs.night_auto_note(runs, SimpleNamespace(**{**vars(ctx), "options": {TOOL_LIMIT: CONSULT}}), job), "")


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
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        fields = {**night.picks(self.save()), night.FIELD: True, night.AT: NIGHT + 600}
        with mock.patch("covey.app.project.project_context.memstore.add_decision") as decided, answers_at(NIGHT + 600):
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
        with mock.patch.object(self.app.questions, "submit_answer", wraps=self.app.questions.submit_answer) as submit, \
                answers_at(NIGHT + 600):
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


class GuardrailsAndControlsTest(QuestionFixture, unittest.TestCase):
    def save(self, token=None, **extra):
        tok = token or self.token
        saved = {**self.record, "token": tok, "questions": [allowed()], "created_at": NIGHT,
                 **night.stamp(record(), ON, NIGHT), "question_message_id": "om_q", **extra}
        path = self.ctx_topic.state_dir / "questions" / f"{tok}.json"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        return path, saved

    def test_extra_ask_kinds_and_unattended_guardrails(self):
        self.assertEqual(ask_kinds.question_kind(allowed(question="要不要现在跑全量跑批？")), "occupy")
        self.assertEqual(ask_kinds.question_kind(allowed(question="Run full eval now?")), "occupy")
        self.assertEqual(ask_kinds.question_kind(allowed(question="是否立即创建 PR？")), "send")
        self.assertEqual(ask_kinds.question_kind(allowed(question="Should we open PR on GitHub?")), "send")
        self.assertEqual(ask_kinds.question_kind(allowed(question="验证完合进主干吗？")), "other")
        for label, q in (
            ("全量跑批", allowed(question="要不要跑全量跑批？")),
            ("创建 PR", allowed(question="要不要创建 PR？")),
            ("合入主干", allowed(question="测完直接合入主干吗？")),
            ("推到远端", allowed(question="把分支推到远端吗？")),
            ("批量换配置", allowed(question="要不要批量换配置？")),
            ("covey device", allowed(question="在远端用 covey device 重启吗？")),
            ("topics_switch", allowed(question="要不要调 topics_switch 切模型？")),
        ):
            with self.subTest(label):
                self.assertTrue(night.refusal(record(q)))

    def test_quiet_hours_bounds_and_single_topic_per_window_cap(self):
        bounds = quiet_hours.bounds(NIGHT, settings=ON)
        self.assertIsNotNone(bounds)
        self.assertEqual(bounds[1], END)
        self.assertLess(bounds[0], NIGHT)
        self.assertIsNone(quiet_hours.bounds(DAY, settings=ON))
        self.assertIsNone(quiet_hours.bounds(NIGHT, settings=butler_settings.Settings(quiet_hours="off")))
        day_win = quiet_hours.bounds(
            datetime.datetime(2026, 12, 11, 3, 0, tzinfo=ZONE).timestamp(),
            settings=butler_settings.Settings(quiet_hours="01:00-06:00"),
        )
        self.assertIsNotNone(day_win)
        self.assertEqual(day_win[1] - day_win[0], 5 * 3600)
        self.assertTrue(night.stamp(record(), ON, NIGHT, went_on(1, NIGHT - 60)))  # Two a night by default.
        # At the cap the card is not stamped: it says why it waits (FUSED) instead.
        self.assertEqual(night.stamp(record(), ON, NIGHT, went_on(2, NIGHT - 60)),
                         {night.FUSED: {"why": "这段夜间已自动推进 2 次，停下来等你把关", "at": NIGHT}})
        self.assertNotIn(night.RECORD, night.stamp(record(), dataclasses.replace(ON, max_per_topic=1), NIGHT,
                                                   went_on(1, NIGHT - 60)))
        self.assertTrue(night.stamp(record(), ON, NIGHT, went_on(2, NIGHT - 86400)))  # The night before is another window.

    def test_watcher_enforces_the_owners_cap_of_one_per_topic_per_night(self):
        p1, _ = self.save("a" * 16)
        p2, _ = self.save("c" * 16)
        write_json(self.ctx_topic.state_dir / butler_settings.FILE,
                   {"quiet_hours": "22:00-09:00", "night_auto_advance": 10, "max_per_topic": 1})
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        watcher = NightAutoAdvance(self.app.runtime, topics)
        with answers_at(NIGHT + 600):
            acted = watcher.tick(SimpleNamespace(state_dir=self.ctx_topic.state_dir), now=NIGHT + 600)
        self.assertEqual(len(acted), 1)
        r1 = json.loads(p1.read_text(encoding="utf-8"))
        r2 = json.loads(p2.read_text(encoding="utf-8"))
        statuses = {r1["status"], r2["status"]}
        self.assertEqual(statuses, {"answered", "pending"})
        pending_rec = r1 if r1["status"] == "pending" else r2
        self.assertNotIn("auto_advance", pending_rec)
        # Its card says why it waits now, and the 托管小结 names the topic (app/panels/autonomy_recap.py fuses).
        why = "这段夜间已自动推进 1 次，停下来等你把关"
        self.assertEqual(pending_rec[night.FUSED], {"why": why, "at": NIGHT + 600})
        self.assertEqual(night.hint(pending_rec), why)
        self.assertEqual(recap_fuses([pending_rec]), {pending_rec["topic_id"]: (NIGHT + 600, why)})

    def test_hold_stop_and_override_lifecycle(self):
        path, stamped = self.save()
        card_json = json.dumps(question_card(stamped, "T70"), ensure_ascii=False)
        self.assertIn(HOLD_AUTO_KIND, card_json)
        self.assertTrue(self.app.questions.hold_night_auto(self.ctx_topic, "oc_chat", self.token, "ev-hold-1"))
        self.assertFalse(self.app.questions.hold_night_auto(self.ctx_topic, "oc_chat", self.token, "ev-hold-2"))
        held = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(held[night.HELD])
        self.assertNotIn("auto_advance", held)
        self.assertIn("已暂停本题自动推进", night.hint(held))
        self.assertNotIn(HOLD_AUTO_KIND, json.dumps(question_card(held, "T70"), ensure_ascii=False))
        item = web_pairing.question(held, self.ctx_topic.topic_id, 1)
        self.assertIn("已暂停本题自动推进", item["auto_advance_hint"])
        self.assertNotIn("auto_advance_holdable", item)

        # Auto-answered card offers 停下来 + 改选, and supports both controls cleanly.
        path2, stamped2 = self.save("d" * 16)
        done = {**stamped2, "status": "answered", "response_kind": night.KIND,
                "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"},
                "answered_at": NIGHT + 600, "continuation_job_id": 8, "delivery_state": "running"}
        path2.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        btn_kinds = [b["behaviors"][0]["value"]["kind"] for b in settled_buttons(done)]
        self.assertEqual(btn_kinds, [STOP_AUTO_KIND, OVERRIDE_AUTO_KIND])

        stopped = self.app.questions.mark_night_auto_stopped(self.ctx_topic, "oc_chat", "d" * 16, "ev-stop-1")
        self.assertIn("已停掉夜间自动推进", settled_title(stopped))
        self.assertIn("已停掉夜间自动推进", settled_line(stopped)["content"])
        self.assertEqual([b["behaviors"][0]["value"]["kind"] for b in settled_buttons(stopped)], [OVERRIDE_AUTO_KIND])

        old_rec, new_rec = self.app.questions.open_night_auto_override(self.ctx_topic, "oc_chat", "d" * 16, "ev-ov-1")
        self.assertIsNotNone(new_rec)
        self.assertTrue(old_rec[night.CONTROL]["overridden_at"])
        self.assertEqual(settled_buttons(old_rec), [])
        self.assertTrue(new_rec[night.HELD])
        self.assertEqual(new_rec[night.OVERRIDE_OF], "d" * 16)
        self.assertNotIn("auto_advance", new_rec)
        shown, prompt_text, _ = answer_message(new_rec, {"fmt": {"answers": ["JSON"]}}, "", [])
        self.assertTrue(prompt_text.startswith(night.override_notice()))
        self.assertFalse(shown.startswith(night.override_notice()))
        parsed_ov = web_said.said({"content": prompt_text}, new_rec)
        self.assertEqual(parsed_ov["by"], "owner")
        self.assertIn("JSON", parsed_ov["display"])
        matched = web_said.answer_record({"content": prompt_text, "time": NIGHT + 900},
                                         [{**new_rec, "answers": {"fmt": {"answers": ["JSON"]}}}])
        self.assertEqual(matched["token"], new_rec["token"])

    def test_web_said_and_morning_digest_audit(self):
        _, stamped = self.save("e" * 16)
        done = {**stamped, "status": "answered", "response_kind": night.KIND,
                "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"},
                "supplement": night.note(stamped), "answered_at": NIGHT + 600}
        (self.ctx_topic.state_dir / "questions" / f"{'e' * 16}.json").write_text(
            json.dumps(done, ensure_ascii=False), encoding="utf-8"
        )
        _, text, _ = answer_message(done, done["answers"], "", [])
        view = web_said.said({"content": text}, done)
        self.assertEqual(view["by"], "auto")
        self.assertNotIn("note", view)  # Model-only instruction stays off the user bubble.

        open_item = web_pairing.question(stamped, self.ctx_topic.topic_id, 1)
        self.assertTrue(open_item["auto_advance_holdable"])
        self.assertIn("02:10", open_item["auto_advance_hint"])

        collected = digest_panel.collect(self.ctx_topic.state_dir, "oc_chat", END + 1800, NIGHT - 3600, END + 1800)
        self.assertEqual(len(collected.get("auto_advanced") or []), 1)
        self.assertEqual(collected["auto_advanced"][0]["pick"], "CSV（推荐）")
        card = json.dumps(digest_cards.digest_card(collected), ensure_ascii=False)
        self.assertIn("**自动推进**", card)
        # Each row says the level it went on at and the window (标准 for a stamp from before the levels).
        self.assertEqual((collected["auto_advanced"][0]["level"], collected["auto_advanced"][0]["span"]), ("standard", "夜里"))
        self.assertIn("标准托管 · 夜里按推荐选了「CSV（推荐）」", card)
        self.assertIn("标准托管 · 夜里按推荐选了「CSV（推荐）」", digest_cards.digest_text(collected))


# 忙碌托管 on from 13:50 until 16:00 (Asia/Shanghai), back to 夜间托管 then; its cards wait 5 minutes.
BUSY_UNTIL = DAY + 2 * 3600
BUSY = butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=10, autonomy_mode="busy", busy_since=DAY - 600,
                                busy_until=BUSY_UNTIL, busy_return_mode="night", busy_wait_minutes=5)


class AutonomyModeTest(unittest.TestCase):
    """托管模式 (core/night_auto_advance.py ``mode``, ``switch``, ``expired``): one field in main-thread.json, read from an older file's
    ``night_auto_advance`` when it has none; 忙碌托管 is on for a while, day or night, then back to the mode it was turned on from."""

    def test_an_older_file_reads_as_the_mode_it_meant_and_the_mode_field_wins(self):
        self.assertEqual(night.mode(butler_settings.from_json({}), DAY), night.MANUAL)
        self.assertEqual(night.mode(butler_settings.from_json({"night_auto_advance": 0}), NIGHT), night.MANUAL)
        self.assertEqual(night.mode(butler_settings.from_json({"night_auto_advance": 10}), NIGHT), night.NIGHT)
        # A hand edit that disagrees: the mode field is the one source.
        self.assertEqual(night.mode(butler_settings.from_json({"autonomy_mode": "manual", "night_auto_advance": 10}), NIGHT),
                         night.MANUAL)
        self.assertEqual(night.mode(butler_settings.from_json({"autonomy_mode": "bogus", "night_auto_advance": 10}), NIGHT),
                         night.NIGHT)
        self.assertFalse(night.on(butler_settings.Settings(), DAY))
        self.assertTrue(night.on(ON, DAY))  # 夜间托管's turns are told all day, as before.

    def test_the_file_keeps_only_what_was_set_and_busy_fields_only_while_busy(self):
        data = butler_settings.to_json(butler_settings.Settings())
        for key in ("autonomy_mode", "busy_until", "busy_since", "busy_return_mode", "busy_wait_minutes", "max_per_topic"):
            self.assertNotIn(key, data)
        data = butler_settings.to_json(BUSY)
        self.assertEqual((data["autonomy_mode"], data["busy_until"], data["busy_return_mode"], data["busy_wait_minutes"]),
                         ("busy", BUSY_UNTIL, "night", 5))
        self.assertEqual(butler_settings.from_json(data), BUSY)
        back = dataclasses.replace(BUSY, autonomy_mode="night", busy_until=0.0, busy_since=0.0)
        self.assertNotIn("busy_until", butler_settings.to_json(back))
        # busy fields of a file that is not busy are not read.
        self.assertEqual(butler_settings.from_json({"autonomy_mode": "night", "busy_until": BUSY_UNTIL}).busy_until, 0.0)
        for raw, want in ((1, 1), ("3", 3), (0, None), (4, None), (True, None), ("x", None)):
            with self.subTest(cap=raw):
                self.assertEqual(butler_settings.parse_max_per_topic(raw), want)
        for raw, want in ((5, 5), ("10", 10), ("off", None), (0, None), (False, None), (999, None)):
            with self.subTest(wait=raw):
                self.assertEqual(butler_settings.parse_busy_wait(raw), want)

    def test_switching_modes_sets_the_fields_together(self):
        manual = butler_settings.Settings()
        on = night.switch(manual, "busy_2h", DAY)
        self.assertEqual(on, {"autonomy_mode": "busy", "busy_until": DAY + 7200, "busy_since": DAY, "busy_return_mode": "manual"})
        self.assertEqual(night.switch(ON, "busy_4h", DAY)["busy_return_mode"], "night")
        self.assertEqual(night.switch(ON, "busy_today", DAY)["busy_until"],
                         datetime.datetime(2026, 12, 12, 0, 0, tzinfo=ZONE).timestamp())
        # Already busy: only its end moves; its start and the mode it returns to stay.
        self.assertEqual(night.switch(BUSY, "busy_4h", DAY), {"busy_until": DAY + 4 * 3600})
        self.assertEqual(night.switch(BUSY, "busy", DAY), {})
        self.assertIsNone(night.switch(ON, "busy", DAY))
        self.assertIsNone(night.switch(ON, "always", DAY))
        # 严格手动 writes the old field 0, so an older release reading the file never goes on either.
        self.assertEqual(night.switch(BUSY, "manual", DAY),
                         {"autonomy_mode": "manual", "night_auto_advance": 0, "busy_until": 0.0, "busy_since": 0.0})
        self.assertEqual(night.switch(manual, "night", DAY), {"autonomy_mode": "night", "night_auto_advance": 10})
        self.assertEqual(night.switch(dataclasses.replace(ON, autonomy_mode="night"), "night", DAY), {})
        # 夜间自动推进's own row: under 忙碌托管 it changes what it returns to, else the mode.
        self.assertEqual(night.night_switch(BUSY, 0, DAY), {"night_auto_advance": 0, "busy_return_mode": "manual"})
        self.assertEqual(night.night_switch(manual, 20, DAY), {"night_auto_advance": 20, "autonomy_mode": "night"})

    def test_busy_falls_back_to_the_mode_it_was_turned_on_from_once_over(self):
        self.assertEqual(night.mode(BUSY, BUSY_UNTIL - 1), night.BUSY)
        self.assertEqual(night.mode(BUSY, BUSY_UNTIL), night.NIGHT)  # Before the watcher writes it back too.
        self.assertEqual(night.expired(BUSY, BUSY_UNTIL - 1), {})
        self.assertEqual(night.expired(BUSY, BUSY_UNTIL), {"autonomy_mode": "night", "busy_until": 0.0, "busy_since": 0.0})
        self.assertEqual(night.expired(ON, BUSY_UNTIL), {})
        manual_after = dataclasses.replace(BUSY, busy_return_mode="manual")
        self.assertEqual(night.mode(manual_after, BUSY_UNTIL + 60), night.MANUAL)
        self.assertFalse(night.on(manual_after, BUSY_UNTIL + 60))

    def test_busy_stamps_by_day_with_its_own_wait_and_end(self):
        stamped = night.stamp(record(created_at=DAY), BUSY, DAY)
        self.assertEqual(stamped, {"auto_advance": planned(DAY + 300, 300, BUSY_UNTIL, "busy", "忙碌托管")})
        self.assertEqual(night.stamp(record(), BUSY, BUSY_UNTIL - 200), {})  # Its wait would run past 忙碌托管's end.
        self.assertEqual(night.stamp(record(), ON, DAY), {})  # 夜间托管 by day: none.
        self.assertEqual(night.stamp(record(), dataclasses.replace(BUSY, autonomy_mode="manual"), DAY), {})
        found = night.window(BUSY, DAY)
        self.assertEqual((found.mode, found.start, found.end, found.wait), ("busy", DAY - 600, BUSY_UNTIL, 300))
        self.assertTrue(night.stamp(record(), BUSY, DAY, went_on(1, DAY - 60)))
        self.assertEqual(night.stamp(record(), BUSY, DAY, went_on(2, DAY - 60)),
                         {night.FUSED: {"why": "这次忙碌托管已自动推进 2 次，停下来等你把关", "at": DAY}})

    def test_a_busy_card_goes_on_only_while_busy_and_a_night_card_only_while_the_night_part_is_on(self):
        busy_card = {**record(question_message_id="om_q"), **night.stamp(record(), BUSY, DAY)}
        self.assertEqual(night.verdict(busy_card, BUSY, DAY + 60), night.WAIT)
        self.assertEqual(night.verdict(busy_card, BUSY, DAY + 300), night.DUE)
        self.assertEqual(night.verdict(busy_card, dataclasses.replace(BUSY, autonomy_mode="night"), DAY + 300), "忙碌托管已结束")
        self.assertEqual(night.verdict(busy_card, BUSY, BUSY_UNTIL), "忙碌托管已结束")
        night_card = {**record(question_message_id="om_q"), **night.stamp(record(), ON, NIGHT)}
        busy_at_night = dataclasses.replace(BUSY, busy_since=NIGHT + 60, busy_until=NIGHT + 7200)
        self.assertEqual(night.verdict(night_card, busy_at_night, NIGHT + 600), night.DUE)  # Busy returns to 夜间托管.
        self.assertNotIn(night.verdict(night_card, dataclasses.replace(busy_at_night, busy_return_mode="manual"), NIGHT + 600),
                         (night.DUE, night.WAIT))


class BusyGuardrailsTest(unittest.TestCase):
    """The same allow list in 忙碌托管 as at night, never wider: only a single choice of kind other with one 推荐; the five kinds,
    owner_asked, blocked and what is never done unattended are the owner's whatever the turn marked."""

    def test_only_a_safe_single_choice_goes_on_under_busy(self):
        self.assertTrue(night.stamp(record(), BUSY, DAY))
        held = {
            "deploy": allowed(kind="deploy"), "delete": allowed(kind="delete"), "spend": allowed(kind="spend"),
            "send": allowed(kind="send"), "occupy": allowed(kind="occupy"), "owner_asked": allowed(kind="owner_asked"),
            "blocked": allowed(kind="blocked"),
            "deploy words": allowed(question="要不要部署上线到本机？"), "delete words": allowed(question="删掉旧分支吗？"),
            "spend words": allowed(question="要不要买更多额度？"), "send words": allowed(question="要不要发到群里通知大家？"),
            "occupy words": allowed(question="要不要现在跑全量跑批？"),
            "merge words": allowed(question="测完直接合入主干吗？"), "push words": allowed(question="把分支推到远端吗？"),
            "batch config": allowed(question="要不要批量换配置？"), "device": allowed(question="在远端用 covey device 重启吗？"),
            # The same, put another way: never only the literal words.
            "git push": allowed(question="要不要 git push 到 origin？"), "push remote": allowed(question="push 到远端吗？"),
            "push up": allowed(question="把分支推上远端吗？"), "push origin": allowed(header="推送到 origin 吗"),
            "merge": allowed(question="要不要 merge 进主干？"), "commit to trunk": allowed(question="直接提交到主干吗？"),
            "batch edit": allowed(question="批量修改配置吗？"), "ssh": allowed(question="要不要 ssh 到 n175 上跑？"),
            "another machine": allowed(question="到另一台开发机上执行重启吗？"),
            "in an option": allowed(options=[{"label": "合进 main（推荐）"}, {"label": "先留在分支"}]),
            "multiple": allowed(multiple=True), "no recommended": allowed(options=[{"label": "CSV"}, {"label": "JSON"}]),
            "approval": allowed(options=[{"label": "同意（推荐）", "grants_approval": True}, {"label": "不同意"}]),
            "secret": allowed(isSecret=True), "not marked": allowed(night_auto=False),
        }
        for name, question in held.items():
            with self.subTest(name):
                self.assertEqual(night.stamp(record(question), BUSY, DAY), {})
                self.assertTrue(night.refusal(record(question)))
        # Words that only look alike stay allowed: the card still goes on.
        for question in ("要不要把推荐项改成 JSON？", "main 函数里先打印日志吗？", "按主题分组还是按时间？"):
            with self.subTest(question):
                self.assertTrue(night.stamp(record(allowed(question=question)), BUSY, DAY))
        # A card stamped before the modes (no ``mode``: a night card) never goes on by day under 忙碌托管 as it was stamped: its
        # window goes on otherwise (MOVED), and the watcher stamps it again with 忙碌托管's whole wait from then.
        old = {**record(question_message_id="om_q"), "auto_advance": {"at": DAY + 60, "wait": 600, "until": BUSY_UNTIL}}
        self.assertEqual(night.verdict(old, BUSY, DAY + 120), night.MOVED)
        # A stamped card whose question changed to one of them is dropped, not answered.
        stamped = {**record(question_message_id="om_q"), **night.stamp(record(), BUSY, DAY)}
        self.assertNotIn(night.verdict({**stamped, "questions": [allowed(kind="owner_asked")]}, BUSY, DAY + 300),
                         (night.DUE, night.WAIT))


class BusyBridgeTest(QuestionFixture, unittest.TestCase):
    def settings(self, **fields):
        write_json(self.ctx_topic.state_dir / butler_settings.FILE, {
            "quiet_hours": "22:00-09:00", "night_auto_advance": 10, "autonomy_mode": "busy", "busy_since": DAY - 600,
            "busy_until": BUSY_UNTIL, "busy_return_mode": "night", "busy_wait_minutes": 5, **fields})

    def save(self, token=None, **extra):
        tok = token or self.token
        saved = {**self.record, "token": tok, "questions": [allowed()], "created_at": DAY,
                 **night.stamp(record(), BUSY, DAY), "question_message_id": "om_q", **extra}
        path = self.ctx_topic.state_dir / "questions" / f"{tok}.json"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        return path, saved

    def watcher(self):
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        return NightAutoAdvance(self.app.runtime, topics), SimpleNamespace(state_dir=self.ctx_topic.state_dir)

    def test_a_card_saved_while_busy_by_day_is_stamped_when_registered(self):
        self.settings()
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=DAY):
            _, saved, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-b", "isBlocking": True, "questions": [allowed()]},
                None, defer_question=True)
        self.assertEqual(saved["auto_advance"], planned(DAY + 300, 300, BUSY_UNTIL, "busy", "忙碌托管"))

    def test_the_bridge_answers_a_busy_card_as_itself_never_as_the_owners_decision(self):
        self.settings()
        path, _ = self.save()
        watcher, ctx = self.watcher()
        with mock.patch("covey.app.project.project_context.memstore.add_decision") as decided, \
                mock.patch.object(self.app.questions, "submit_answer", wraps=self.app.questions.submit_answer) as submit, \
                answers_at(DAY + 300):
            self.assertEqual(watcher.tick(ctx, now=DAY + 300), [self.token])
        by = submit.call_args.kwargs["by"]
        self.assertEqual((by.party, by.channel), ("bridge", "auto"))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["response_kind"], saved["answer_by"]), (night.KIND, {"party": "bridge", "channel": "auto"}))
        self.assertNotIn("chose_recommended", saved)
        self.assertTrue(saved["supplement"].startswith("（忙碌托管自动推进：用户 5 分钟没回"))
        decided.assert_not_called()
        self.assertTrue(answers.answer_title(saved, saved["answers"]).startswith("忙碌托管自动推进："))
        view = web_said.said({"content": answer_message(saved, saved["answers"], "", [])[1]}, saved)
        self.assertEqual(view["by"], "auto")
        self.assertNotIn("note", view)

    def test_the_watcher_ends_busy_on_time_and_drops_its_stamped_cards(self):
        self.settings()
        path, _ = self.save()
        heard = []
        butler_settings.listen(heard_of := lambda state, before, after: heard.append((before, after)))
        self.addCleanup(butler_settings._listeners.remove, heard_of)
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state") as paint:
            self.assertEqual(watcher.tick(ctx, now=BUSY_UNTIL + 5), [])
        written = json.loads((self.ctx_topic.state_dir / butler_settings.FILE).read_text(encoding="utf-8"))
        self.assertEqual(written["autonomy_mode"], "night")
        self.assertNotIn("busy_until", written)
        self.assertEqual(written["night_auto_advance"], 10)
        self.assertEqual(heard[-1][1].autonomy_mode, "night")  # The settings' listeners are told.
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn("auto_advance", saved)
        paint.assert_called_once()
        self.assertNotIn("忙碌托管", text_of(question_element(paint.call_args.args[1])))
        # The next look finds nothing more to end: the file is not written again.
        with mock.patch("covey.core.butler_settings.revise") as revise:
            watcher.tick(ctx, now=BUSY_UNTIL + 40)
        revise.assert_not_called()

    def test_the_owner_going_back_to_manual_during_a_look_stops_the_cards_it_has_not_answered(self):
        # The look read the settings once: the cards after the switch were answered for him all the same.
        self.settings()
        paths = [self.save(token)[0] for token in ("a" * 16, "c" * 16)]
        watcher, ctx = self.watcher()
        real = self.app.questions.submit_answer

        def answered_then_switched(*args, **kwargs):
            try:
                return real(*args, **kwargs)
            finally:
                self.settings(autonomy_mode="manual", night_auto_advance=0)

        with mock.patch.object(self.app.questions, "submit_answer", side_effect=answered_then_switched), \
                mock.patch.object(self.app.questions, "paint_question_state"), answers_at(DAY + 300):
            self.assertEqual(len(watcher.tick(ctx, now=DAY + 300)), 1)
        statuses = sorted(json.loads(p.read_text(encoding="utf-8"))["status"] for p in paths)
        self.assertEqual(statuses, ["answered", "pending"])

    def test_the_owner_leaving_busy_early_drops_its_cards_at_the_next_look(self):
        self.settings(autonomy_mode="manual", night_auto_advance=0)
        path, _ = self.save()
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state"):
            self.assertEqual(watcher.tick(ctx, now=DAY + 300), [])
        self.assertNotIn("auto_advance", json.loads(path.read_text(encoding="utf-8")))

    def test_the_cap_per_topic_counts_one_busy_window(self):
        self.settings()
        paths = [self.save(token)[0] for token in ("a" * 16, "c" * 16, "e" * 16)]
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state"), answers_at(DAY + 300):
            self.assertEqual(len(watcher.tick(ctx, now=DAY + 300)), 2)  # The default: two.
        statuses = sorted(json.loads(p.read_text(encoding="utf-8"))["status"] for p in paths)
        self.assertEqual(statuses, ["answered", "answered", "pending"])
        # The same topic's next card in the same 忙碌托管 is not stamped any more.
        with mock.patch("covey.app.questions.native_questions.time.time", return_value=DAY + 400):
            _, later, _, _ = self.app.questions.native.register(
                self.ctx_topic, self.job, {"request_id": "checkpoint-c", "isBlocking": True, "questions": [allowed()]},
                None, defer_question=True)
        self.assertNotIn("auto_advance", later)
        self.assertEqual(later[night.FUSED]["why"], "这次忙碌托管已自动推进 2 次，停下来等你把关")

    def test_the_owners_cap_of_three(self):
        self.settings(max_per_topic=3)
        for token in ("a" * 16, "c" * 16, "e" * 16):
            self.save(token)
        watcher, ctx = self.watcher()
        with answers_at(DAY + 300):
            self.assertEqual(len(watcher.tick(ctx, now=DAY + 300)), 3)

    def test_a_card_chosen_before_its_window_ends_and_written_after_it_is_not_answered(self):
        """The look chose it two seconds before 忙碌托管 ended; the cards ahead of it, the disk or its lock held it up until two
        seconds after: its last check reads the time then, drops its stamp and repaints its card."""
        end = DAY + 305
        self.settings(busy_until=end, busy_return_mode="manual", night_auto_advance=0)
        path, saved = self.save()
        saved[night.RECORD]["until"] = end
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state") as paint, answers_at(end + 2):
            self.assertEqual(watcher.tick(ctx, now=end - 2), [])
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn(night.RECORD, saved)
        self.assertNotIn(night.FAILED, saved)  # Not a failed answer: never stamped again only for this.
        paint.assert_called_once()
        self.assertEqual(watcher.tries, {})

    def test_a_read_that_hangs_past_the_windows_end_is_decided_at_the_time_after_it(self):
        """Its last check began two seconds before 忙碌托管 ended and reading the topic's record (under the card's lock) took
        four: it is decided at the time that read was done, not the time before it; one done before the end goes, with that
        time as ``answered_at``."""
        end = DAY + 305
        self.settings(busy_until=end, busy_return_mode="manual", night_auto_advance=0)
        watcher, ctx = self.watcher()
        read = autonomy_scope.topic_record
        for done, went in ((end + 2, False), (end - 1, True)):
            path, saved = self.save()
            saved[night.RECORD]["until"] = end
            path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
            clock = mock.Mock(return_value=end - 2)

            def slow(found, done=done, clock=clock):
                if locks.holding_shared_file_lock():  # The last check's read, not the look's.
                    clock.return_value = done
                return read(found)
            with self.subTest(done=done - end), mock.patch.object(self.app.questions, "paint_question_state"), \
                    mock.patch("covey.app.questions.questions.time.time", clock), \
                    mock.patch("covey.core.autonomy_scope.topic_record", side_effect=slow):
                self.assertEqual(watcher.tick(ctx, now=end - 2), [self.token] if went else [])
                saved = json.loads(path.read_text(encoding="utf-8"))
                if went:
                    self.assertEqual(saved["answered_at"], end - 1)
                else:
                    self.assertEqual(saved["status"], "pending")
                    self.assertNotIn(night.RECORD, saved)

    def behind(self, path, change=lambda row: row):
        """The questions' index of ``path``'s directory as it was before another process wrote (``change`` of each row: as the
        index saw it then): a count of what went on reads that; a task runner then takes the first card on the disk."""
        store = directory_store(path.parent)
        real, topic = store.query, self.record["topic_id"]
        stale = [(where, change(row)) for where, row in real(topic_id=topic, readonly=True)]

        def query(*args, **filters):
            if filters.get("topic_id") == topic and night.COUNTED <= set(filters.get("status") or ()):
                return [(where, row) for where, row in stale if row.get("status") in filters["status"]]
            return real(*args, **filters)
        first = path.parent / ("a" * 16 + ".json")
        taken = {**json.loads(first.read_text(encoding="utf-8")), "status": "submitting", "response_kind": night.KIND,
                 "answered_at": DAY + 299, "answer_by": {"party": "bridge", "channel": "auto"}}
        first.write_text(json.dumps(taken, ensure_ascii=False), encoding="utf-8")
        return mock.patch.object(store, "query", side_effect=query)

    def test_a_card_taken_by_another_process_the_index_has_not_seen_counts_in_the_cap(self):
        """The watcher's index may not have seen yet what a task runner wrote: under the topic's lock, held across processes,
        the topic's other pending cards are read again by name."""
        self.settings(max_per_topic=1)
        self.save("a" * 16)
        path, saved = self.save("c" * 16)
        fields = {**night.picks(saved), night.FIELD: True, night.AT: DAY + 299}
        with self.behind(path), answers_at(DAY + 300), \
                mock.patch.object(self.app.questions, "paint_question_state"), self.assertRaises(night.Withdrawn):
            self.app.questions.submit_answer(self.ctx_topic, saved["chat_id"], "c" * 16, fields, "night-auto-c",
                                             by=AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved[night.FUSED]["why"]), ("pending", "这次忙碌托管已自动推进 1 次，停下来等你把关"))
        self.assertIsInstance(locks.resource_lock("auto-answer", path.parent / "auto-answer"), locks.SharedFileLock)

    def test_a_card_the_index_saw_before_it_was_stamped_is_read_again_for_the_count(self):
        """The index may have seen a card before it was stamped to go on (another process stamped it, then took it): each
        other pending card of the topic is read again, stamped or not as the index saw it."""
        self.settings(max_per_topic=1)
        self.save("a" * 16)
        path, saved = self.save("c" * 16)
        w, _ = self.watcher()

        def unstamped(row):
            return {key: value for key, value in row.items() if key != night.RECORD or row["token"] != "a" * 16}
        with self.behind(path, unstamped), answers_at(DAY + 300), mock.patch.object(self.app.questions, "paint_question_state"):
            self.assertFalse(w.answer(path, saved, (self.app, self.ctx_topic), DAY + 300, set()))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved[night.FUSED]["why"]), ("pending", "这次忙碌托管已自动推进 1 次，停下来等你把关"))
        self.assertEqual(self.rpc.answer.call_count, 0)

    def test_a_card_that_cannot_be_read_at_the_count_holds_the_answer_for_the_next_look(self):
        """Under the topic's lock, another card of it there but unreadable now (a network disk's passing error): the topic's
        count is not known, so the card does not go on in this look and nothing is written (its stamp kept, no 触限, no
        failed try), never counted as the index last saw it; the next look, the disk back, counts what went on."""
        self.settings(max_per_topic=1)
        first, _ = self.save("a" * 16)
        path, saved = self.save("c" * 16)
        w, _ = self.watcher()
        target = (self.app, self.ctx_topic)
        real = state_module.read_json

        def flaky(where, *args, **kw):
            if Path(where) == first:
                raise OSError(errno.EIO, "Input/output error")
            return real(where, *args, **kw)
        with self.behind(path), mock.patch.object(self.app.questions, "paint_question_state"):
            with mock.patch.object(state_module, "read_json", side_effect=flaky), answers_at(DAY + 300), \
                    self.assertLogs("covey.app.questions.questions", "WARNING") as warned:
                self.assertFalse(w.answer(path, saved, target, DAY + 300, set()))
            held = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual((held["status"], night.FUSED in held, held[night.RECORD]), ("pending", False, saved[night.RECORD]))
            self.assertEqual((w.tries, self.rpc.answer.call_count), ({}, 0))
            self.assertIn("unreadable at an auto-answer's count", warned.output[0])
            with answers_at(DAY + 330):  # The disk back: the card the runner took counts.
                self.assertFalse(w.answer(path, held, target, DAY + 330, set()))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved[night.FUSED]["why"]), ("pending", "这次忙碌托管已自动推进 1 次，停下来等你把关"))
        self.assertEqual((w.tries, self.rpc.answer.call_count), ({}, 0))

    def unreadable_at_catch_up(self, first, failing):
        """``first`` taken by another process (a task runner, as the store writes it), then read by the count's catch-up of the
        questions' index under the topic's lock, its first ``failing`` reads failing (a network disk's passing error)."""
        directory_store(first.parent).query(topic_id=self.record["topic_id"])  # The index has read both cards.
        self.assertTrue(store_module.transition_question(
            first, {"pending"}, status="submitting", response_kind=night.KIND, answered_at=DAY + 299,
            answer_by={"party": "bridge", "channel": "auto"}))
        real, reads = Path.read_text, []

        def flaky(where, *args, **kw):
            if where == first:
                reads.append(where)
                if len(reads) <= failing:
                    raise OSError(errno.EIO, "Input/output error")
            return real(where, *args, **kw)
        return mock.patch.object(Path, "read_text", flaky), reads

    def test_a_card_the_index_could_not_read_at_its_catch_up_is_read_again_for_the_count(self):
        """The count's catch-up cannot read a card another process took (it drops out of the query, core/store.py
        ``unreadable``): it is read again by name and counts in the cap; another topic's unreadable card is not read."""
        self.settings(max_per_topic=1)
        first, _ = self.save("a" * 16)
        path, saved = self.save("c" * 16)
        other, _ = self.save("e" * 16, topic_id="f" * 64)
        w, _ = self.watcher()
        flaky, reads = self.unreadable_at_catch_up(first, failing=1)
        other.write_text("{broken", encoding="utf-8")
        with flaky, answers_at(DAY + 300), mock.patch.object(self.app.questions, "paint_question_state"):
            self.assertFalse(w.answer(path, saved, (self.app, self.ctx_topic), DAY + 300, set()))
        self.assertGreaterEqual(len(reads), 2)  # The catch-up's read that failed, then the count's.
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved[night.FUSED]["why"]), ("pending", "这次忙碌托管已自动推进 1 次，停下来等你把关"))
        self.assertEqual(self.rpc.answer.call_count, 0)

    def test_a_card_the_index_could_not_read_and_still_cannot_holds_the_answer_for_the_next_look(self):
        """Read again by name at the count and unreadable still: the topic's count is not known (UNSURE), the card is left
        as it was, its stamp kept, no 触限 and no failed try."""
        self.settings(max_per_topic=1)
        first, _ = self.save("a" * 16)
        path, saved = self.save("c" * 16)
        w, _ = self.watcher()
        flaky, reads = self.unreadable_at_catch_up(first, failing=99)
        with flaky, answers_at(DAY + 300), mock.patch.object(self.app.questions, "paint_question_state"), \
                self.assertLogs("covey.app.questions.questions", "WARNING") as warned:
            self.assertFalse(w.answer(path, saved, (self.app, self.ctx_topic), DAY + 300, set()))
        held = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((held["status"], night.FUSED in held, held[night.RECORD]), ("pending", False, saved[night.RECORD]))
        self.assertEqual((w.tries, self.rpc.answer.call_count), ({}, 0))
        self.assertIn("unreadable at an auto-answer's count", warned.output[0])

    def test_an_answer_a_task_runner_did_not_confirm_holds_its_topics_next_cards_for_the_look(self):
        """Handed to the task runner that asked it, no receipt in time: it may have gone, so the next card of its topic is not
        answered in this look (its count would not read it), and the next look sees what that runner wrote."""
        self.settings(max_per_topic=2)
        self.save("a" * 16)
        second, saved = self.save("c" * 16)
        saved[night.RECORD]["at"] += 2
        second.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        watcher, ctx = self.watcher()
        with mock.patch("covey.app.runner_ipc.runner_for", return_value=self.ctx_topic.state_dir), \
                mock.patch("covey.app.runner_ipc.write_inbox", return_value="op") as handed, \
                mock.patch("covey.app.runner_ipc.await_reply", return_value=None), answers_at(DAY + 305):
            self.assertEqual(watcher.tick(ctx, now=DAY + 305), [])  # Both due, the first ahead.
        self.assertEqual([call.args[1]["token"] for call in handed.call_args_list], ["a" * 16])
        self.assertEqual(watcher.tries, {"a" * 16: 1})

    def test_a_card_a_task_runner_withdrew_at_its_last_check_is_not_a_failed_answer(self):
        """The runner's receipt says it withdrew the card (``withdrawn``): never counted as a try, however often (a card whose
        settings changed after every look is never marked failed); a receipt of an older runner says only the words."""
        self.settings()
        path, _ = self.save()
        watcher, ctx = self.watcher()
        receipt = {"ok": False, "error": "这张问题卡现在不能自动推进：托管设置变了", "withdrawn": night.MOVED}
        with mock.patch("covey.app.runner_ipc.runner_for", return_value=self.ctx_topic.state_dir), \
                mock.patch("covey.app.runner_ipc.write_inbox", return_value="op"), \
                mock.patch("covey.app.runner_ipc.await_reply", return_value=receipt):
            for _ in range(MAX_TRIES + 1):
                self.assertEqual(watcher.tick(ctx, now=DAY + 300), [])
        self.assertEqual(watcher.tries, {})
        self.assertNotIn(night.FAILED, json.loads(path.read_text(encoding="utf-8")))
        older = {key: value for key, value in receipt.items() if key != "withdrawn"}
        with mock.patch("covey.app.runner_ipc.runner_for", return_value=self.ctx_topic.state_dir), \
                mock.patch("covey.app.runner_ipc.write_inbox", return_value="op"), \
                mock.patch("covey.app.runner_ipc.await_reply", return_value=older):
            watcher.tick(ctx, now=DAY + 300)
        self.assertEqual(watcher.tries, {self.token: 1})

    def test_a_task_runner_says_in_its_receipt_that_it_withdrew_a_card(self):
        """The runner's side of ``withdrawn``: the answer it was handed refused at its last check is acknowledged as not
        taken, with why apart from the words; any other refusal has none."""
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for refused, said in ((night.Withdrawn(night.MOVED), night.MOVED), (ValueError("问题已结束"), None)):
                op = run_dir.post(directory / run_dir.INBOX, {"kind": "answer", "chat_id": "oc_chat", "token": self.token,
                                                              "fields": {}, "event_id": "ev-a"})
                app = SimpleNamespace(harness=SimpleNamespace(context=self.ctx_topic),
                                      questions=SimpleNamespace(submit_answer=mock.Mock(side_effect=refused)))
                gateway = SimpleNamespace(runtime=SimpleNamespace(log=lambda line: None))
                with mock.patch.object(runner_ipc, "context_for_job", return_value=self.ctx_topic):
                    runner_ipc.take_inbox(gateway, app, self.job, self.ctx_topic, directory)
                receipt = json.loads((directory / run_dir.ACKS / (op + ".json")).read_text(encoding="utf-8"))
                self.assertEqual((receipt["ok"], receipt.get("withdrawn")), (False, said))

    def test_a_cap_lowered_after_the_look_chose_a_card_stops_it_as_it_is_written(self):
        self.settings(max_per_topic=2)
        self.save("a" * 16)
        second, saved = self.save("c" * 16)
        saved[night.RECORD]["at"] += 2
        second.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state"), answers_at(DAY + 300):
            self.assertEqual(watcher.tick(ctx, now=DAY + 300), ["a" * 16])
        real = self.app.questions.submit_answer

        def lowered_then_answered(*args, **kwargs):  # The owner sets the cap to one while the look is on its way.
            self.settings(max_per_topic=1)
            return real(*args, **kwargs)

        with mock.patch.object(self.app.questions, "submit_answer", side_effect=lowered_then_answered), \
                mock.patch.object(self.app.questions, "paint_question_state") as paint, answers_at(DAY + 302):
            self.assertEqual(watcher.tick(ctx, now=DAY + 302), [])
        saved = json.loads(second.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn(night.RECORD, saved)
        why = "这次忙碌托管已自动推进 1 次，停下来等你把关"
        self.assertEqual(saved[night.FUSED], {"why": why, "at": DAY + 302})  # Its card and the 托管小结 say why it waits.
        self.assertEqual(night.hint(paint.call_args.args[1]), why)

    def test_an_answer_on_its_way_takes_its_place_in_the_cap(self):
        self.settings(max_per_topic=1)
        self.save("a" * 16, status="submitting", response_kind=night.KIND, answered_at=DAY + 200,
                  answers={"fmt": {"answers": ["CSV（推荐）"]}}, answer_by={"party": "bridge", "channel": "auto"})
        path, _ = self.save("c" * 16)
        watcher, ctx = self.watcher()
        with mock.patch.object(self.app.questions, "paint_question_state"), answers_at(DAY + 300):
            self.assertEqual(watcher.tick(ctx, now=DAY + 300), [])
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved[night.FUSED]["why"]), ("pending", "这次忙碌托管已自动推进 1 次，停下来等你把关"))
        # The same at the last check, for a look that read the count before that answer was written.
        stamped = {**saved, **night.stamp(record(), BUSY, DAY)}
        loaded = butler_settings.load(self.ctx_topic.state_dir)
        on_way = [json.loads((self.ctx_topic.state_dir / "questions" / f"{'a' * 16}.json").read_text(encoding="utf-8"))]
        self.assertEqual(night.last_word(stamped, loaded, DAY + 300, None, on_way),
                         ("这次忙碌托管已自动推进 1 次，停下来等你把关",
                          {"why": "这次忙碌托管已自动推进 1 次，停下来等你把关", "at": DAY + 300}))
        self.assertEqual(night.last_word(stamped, loaded, DAY + 300, None, []), ("", None))

    def test_the_turn_is_told_while_busy_and_not_once_it_is_over(self):
        from covey.app.turns.runs import Runs

        runs, job = Runs.__new__(Runs), SimpleNamespace(topic_id="ab" * 16, chat_id="oc")
        ctx = SimpleNamespace(options={}, topic_id="ab" * 16, state_dir=self.ctx_topic.state_dir)
        self.settings(busy_return_mode="manual", night_auto_advance=0)
        with mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)):
            with mock.patch("covey.app.turns.runs.time.time", return_value=DAY):
                self.assertEqual(Runs.night_auto_note(runs, ctx, job), checkpoint.night_auto_rule())
            with mock.patch("covey.app.turns.runs.time.time", return_value=BUSY_UNTIL + 1):
                self.assertEqual(Runs.night_auto_note(runs, ctx, job), "")
        self.assertIn("多选题", checkpoint.night_auto_rule())
        self.assertIn("忙碌托管", checkpoint.night_auto_rule())


class BusyCardTest(unittest.TestCase):
    def test_the_open_card_says_the_mode_when_it_ends_and_when_it_goes_on(self):
        stamped = {**record(created_at=DAY), **night.stamp(record(), BUSY, DAY)}
        self.assertEqual(night.hint(stamped), "忙碌托管中（到 16:00）：14:05 前没人回，就按推荐项继续")
        card = json.dumps(question_card(stamped, "T70"), ensure_ascii=False)
        self.assertIn("忙碌托管中（到 16:00）：14:05 前没人回", card)
        self.assertIn(HOLD_AUTO_KIND, card)  # 先等我 as at night.

    def test_the_answered_card_says_busy_and_keeps_stop_and_override(self):
        stamped = {**record(created_at=DAY), **night.stamp(record(), BUSY, DAY)}
        done = {**stamped, "status": "answered", "response_kind": night.KIND, "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                "answer_by": {"party": "bridge", "channel": "auto"}, "supplement": night.note(stamped),
                "continuation_job_id": 8, "delivery_state": "running", "answered_at": DAY + 300}
        self.assertTrue(settled_title(done).startswith("#7 的提问 · 忙碌托管已自动推进 → #8"))
        self.assertIn("忙碌托管已自动推进：选了「CSV（推荐）」", settled_line(done)["content"])
        self.assertIn("忙碌托管期间 5 分钟没人回", settled_summary(done))
        self.assertEqual([b["behaviors"][0]["value"]["kind"] for b in settled_buttons(done)], [STOP_AUTO_KIND, OVERRIDE_AUTO_KIND])
        stopped = {**done, night.CONTROL: {"stopped_at": DAY + 400}}
        self.assertIn("已停掉忙碌托管自动推进", settled_title(stopped))
        self.assertIn("已停掉忙碌托管自动推进", settled_line(stopped)["content"])
        # The page: the open card says which mode, the answered one how it closed.
        open_item = web_pairing.question({**stamped, "question_message_id": "om_q"}, "t" * 16, 1)
        self.assertEqual((open_item["auto_advance_mode"], open_item["auto_advance_at"]), ("busy", DAY + 300))
        self.assertTrue(open_item["auto_advance_hint"].startswith("忙碌托管中"))
        item = web_pairing.question(done, "t" * 16, 1)
        self.assertEqual((item["closed_by"], item["auto_advance_mode"]), ("night_auto", "busy"))
        # One stamped at night, and one from before the modes (its stamp has no mode), are night's; the owner's own has none.
        at_night = {**done, night.RECORD: {**done[night.RECORD], "mode": night.NIGHT}}
        before_modes = {**done, night.RECORD: {k: v for k, v in done[night.RECORD].items() if k != "mode"}}
        for row in (at_night, before_modes):
            self.assertEqual(web_pairing.question(row, "t" * 16, 1)["auto_advance_mode"], "night")
        self.assertNotIn("auto_advance_mode", web_pairing.question({**done, "response_kind": ""}, "t" * 16, 1))
        self.assertIn("忙碌托管期间没人回", web_pairing.settled_words(done))
        self.assertEqual(digest_cards.auto_pick({"pick": "CSV", "mode": "busy"}), "忙碌托管时按推荐选了「CSV」")  # Saved before.
        self.assertEqual(digest_cards.auto_pick({"pick": "CSV", "mode": "busy", "level": "light", "span": night.span_words(
            {**done[night.RECORD], "label": "开会 2 小时"})}), "轻度托管 · 临时窗「开会 2 小时」按推荐选了「CSV」")
        self.assertEqual(night.span_words(done[night.RECORD]), "忙碌托管")
        self.assertEqual(night.span_words({**done[night.RECORD], "mode": night.NIGHT, "label": "午休"}), "「午休」时段")


class ExtendAndControlsTest(unittest.TestCase):
    def test_plus_one_hour_moves_busys_end_never_past_twelve_hours_and_not_once_it_is_over(self):
        self.assertEqual(night.switch(BUSY, night.BUSY_EXTEND, DAY), {"busy_until": BUSY_UNTIL + 3600})
        far = dataclasses.replace(BUSY, busy_until=DAY + 11.5 * 3600)
        self.assertEqual(night.switch(far, night.BUSY_EXTEND, DAY), {"busy_until": DAY + 12 * 3600})
        self.assertEqual(night.switch(dataclasses.replace(BUSY, busy_until=DAY + 12 * 3600), night.BUSY_EXTEND, DAY), {})
        late = dataclasses.replace(BUSY, busy_until=datetime.datetime(2026, 12, 11, 23, 59, tzinfo=ZONE).timestamp())
        self.assertEqual(night.clock(night.switch(late, night.BUSY_EXTEND, DAY)["busy_until"]), "00:59")  # Past midnight.
        self.assertIsNone(night.switch(BUSY, night.BUSY_EXTEND, BUSY_UNTIL + 1))  # Over: not turned on again by it.
        self.assertIsNone(night.switch(ON, night.BUSY_EXTEND, DAY))

    def test_where_a_card_that_went_on_stands_and_what_can_still_be_done(self):
        done = {**record(), "status": "answered", "response_kind": night.KIND, "continuation_job_id": 8,
                "delivery_state": "running"}
        stopped = {**done, night.CONTROL: {"stopped_at": DAY}}
        chosen = {**done, night.CONTROL: {"stopped_at": DAY, "overridden_at": DAY + 60, "override_token": "c" * 16}}
        for card, status, state, can_stop, can_override in (
                (done, "", "running", True, True), (done, "queued", "running", True, True),
                (done, "done", "done", False, True), (done, "interrupted", "failed", False, True),
                ({**done, "delivery_state": ""}, "", "advanced", True, True),
                (stopped, "running", "stopped", False, True), (chosen, "cancelled", "overridden", False, False)):
            with self.subTest(state=state, status=status):
                found = night.controls(card, status)
                self.assertEqual((found["state"], found["can_stop"], found["can_override"]), (state, can_stop, can_override))
                self.assertEqual(found["state_label"], night.STATE_WORDS[state])
        found = night.controls(chosen, "")
        self.assertEqual((found["stopped_at"], found["overridden_at"], found["override_token"]), (DAY, DAY + 60, "c" * 16))
        self.assertNotIn("override_token", night.controls(done, ""))


class WebControlsTest(QuestionFixture, unittest.TestCase):
    """The page's 停下来 and 改选 of a card that went on by itself (app/web/web_ops.py ``auto_control``), as its card's buttons."""

    def setUp(self):
        super().setUp()
        self.state = self.ctx_topic.state_dir
        topics = SimpleNamespace(target=lambda _state, _key, _chat: (self.app, self.ctx_topic, None))
        self.ops = web_ops.Ops(SimpleNamespace(runtime=self.app.runtime, topics=topics, state_dir=self.state))
        self.done = "d" * 16
        saved = {**self.record, "token": self.done, "questions": [allowed()], "created_at": NIGHT,
                 **night.stamp(record(), ON, NIGHT), "question_message_id": "om_q", "status": "answered",
                 "response_kind": night.KIND, "answers": {"fmt": {"answers": ["CSV（推荐）"]}},
                 "answer_by": {"party": "bridge", "channel": "auto"}, "answered_at": NIGHT + 600,
                 "continuation_job_id": 8, "delivery_state": "running"}
        self.fresh = saved
        write_json(self.state / "questions" / f"{self.done}.json", saved)

    def answer(self, op, token=None, **payload):
        return self.ops.answer(Path(self.state), "oc_chat", {"op_id": op, "topic_key": self.ctx_topic.topic_id},
                               {"token": token or self.done, **payload})

    def saved(self, token=None):
        return json.loads((self.state / "questions" / f"{token or self.done}.json").read_text(encoding="utf-8"))

    @contextlib.contextmanager
    def stopping(self):
        """No task runner has the turn: it is stopped here (TaskControls.cancel_reply_job_from_card, its call kept)."""
        with mock.patch("covey.app.runner_ipc.runner_for", return_value=None), \
                mock.patch.object(self.app.controls, "cancel_reply_job_from_card", return_value=True) as cancel:
            yield cancel

    def test_the_pages_stop_marks_the_card_and_stops_the_turn_it_started(self):
        listed = web_autonomy.recent(self.state, "oc_chat", NIGHT + 3600)["recent"]
        self.assertEqual([(each["token"], each["state"], each["can_stop"]) for each in listed], [(self.done, "running", True)])
        before = web_autonomy.stamp(self.state)
        with self.stopping() as cancel:
            said = self.answer("op-stop-1", stop_auto=True)
        self.assertTrue(said.startswith("已停下来"), said)
        value = cancel.call_args.args[1]
        self.assertEqual((value["job_id"], value["by"]), ("8", "web"))
        self.assertTrue(self.saved()[night.CONTROL]["stopped_at"])
        found = web_pairing.question(self.saved(), self.ctx_topic.topic_id, 1)["auto_control"]
        self.assertEqual((found["state"], found["can_stop"], found["can_override"]), ("stopped", False, True))
        # 设置's list is read again: the index moved.
        self.assertNotEqual(web_autonomy.stamp(self.state), before)
        self.assertEqual(web_autonomy.recent(self.state, "oc_chat", NIGHT + 3600)["recent"][0]["state"], "stopped")
        with self.stopping() as cancel:
            self.assertEqual(self.answer("op-stop-2", stop_auto=True), "这次自动推进之前已经停下来了")
        cancel.assert_not_called()

    def test_the_pages_override_takes_the_pick_back_with_a_new_card_and_stops_the_turn(self):
        with self.stopping() as cancel:
            said = self.answer("op-ov-1", override_auto=True)
        self.assertTrue(said.startswith("已撤回自动选的推荐项"), said)
        self.assertEqual(cancel.call_args.args[1]["by"], "web")
        control = self.saved()[night.CONTROL]
        fresh = self.saved(control["override_token"])
        self.assertEqual((fresh["status"], fresh[night.HELD], fresh[night.OVERRIDE_OF]), ("pending", True, self.done))
        found = web_pairing.question(self.saved(), self.ctx_topic.topic_id, 1)["auto_control"]
        self.assertEqual((found["state"], found["can_stop"], found["can_override"], found["override_token"]),
                         ("overridden", False, False, control["override_token"]))
        with self.stopping() as cancel:
            self.assertEqual(self.answer("op-ov-2", override_auto=True), "之前已经改选过了，新问题卡在等你重选")
            self.assertEqual(self.answer("op-stop-3", stop_auto=True), "这次自动推进之前已经停下来了")
        cancel.assert_not_called()

    def test_the_cards_own_stop_stops_the_turn_too(self):
        # The card's 停下来 and the page's go one way (TaskControls.stop_auto): the card's names who clicked, not "web".
        event = {"chat_id": "oc_chat", "event_id": "ev-stop", "operator_id": "ou_user",
                 "action_value": {"kind": STOP_AUTO_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.done}}
        with self.stopping() as cancel:
            self.assertTrue(self.app.controls.auto_advance_action(self.ctx_topic, event))
        value = cancel.call_args.args[1]
        self.assertEqual((value["job_id"], "by" in value, cancel.call_args.kwargs["operator"]), ("8", False, "ou_user"))
        self.assertTrue(self.saved()[night.CONTROL]["stopped_at"])

    def test_the_stop_reaches_the_task_runner_that_has_the_turn(self):
        """As the click on 停止 of the turn's own card: anything else in its inbox the runner passes over (runner_ipc.take_inbox)."""
        write_job(self.state, f"answer-{self.done}", job_id=8, topic_id=self.ctx_topic.topic_id, chat_id="oc_chat", status="running")
        for op, given in (("op-run-1", {"stop_auto": True}), ("op-run-2", {"override_auto": True})):
            with self.subTest(op=op), tempfile.TemporaryDirectory() as tmp:
                directory = run_files(Path(tmp) / "run", folders=(run_dir.INBOX,))
                with mock.patch("covey.app.runner_ipc.runner_for", return_value=directory), \
                        mock.patch.object(self.app.controls, "cancel_reply_job_from_card") as here:
                    self.answer(op, **given)
                here.assert_not_called()
                [told] = run_dir.take(directory / run_dir.INBOX)
                self.assertEqual(told["kind"], "card_event")
                self.assertEqual(told["event"]["action_value"],
                                 {"kind": "bridge_job_stop", "job_id": "8", "message_id": f"answer-{self.done}", "by": "web"})
                topic = message_topic(self.state, told["event"]["chat_id"], told["event"]["message_id"])
                self.assertEqual(topic, self.ctx_topic.topic_id)  # The runner routes the click there.
            write_json(self.state / "questions" / f"{self.done}.json", self.fresh)

    def test_a_task_runner_that_cannot_be_told_leaves_the_stop_to_the_bridge(self):
        """The card is marked stopped, or its new card out, before the turn is told: an inbox that cannot be written then failed the
        click and left the turn as it was."""
        write_job(self.state, f"answer-{self.done}", job_id=8, topic_id=self.ctx_topic.topic_id, chat_id="oc_chat", status="running")
        for op, given in (("op-full-1", {"stop_auto": True}), ("op-full-2", {"override_auto": True})):
            with self.subTest(op=op), mock.patch("covey.app.runner_ipc.runner_for", return_value=Path("/runs/8")), \
                    mock.patch("covey.app.runner_ipc.send_click", side_effect=OSError(28, "No space left on device")), \
                    mock.patch.object(self.app.controls, "cancel_reply_job_from_card", return_value=True) as here:
                self.answer(op, **given)
                here.assert_called_once()
                self.assertEqual((here.call_args.args[1]["job_id"], here.call_args.args[1]["by"]), ("8", "web"))
            write_json(self.state / "questions" / f"{self.done}.json", self.fresh)

    def test_a_stop_without_an_event_is_named_by_its_card_wherever_it_is_done(self):
        """The name keeps the words said of it to one sending: '' for the Bridge's own, it was none."""
        with mock.patch("covey.app.runner_ipc.runner_for", return_value=None), \
                mock.patch.object(self.app.controls, "cancel_reply_job_from_card", return_value=True) as here:
            self.app.controls.stop_auto_continuation(self.ctx_topic, "oc_chat", self.fresh, "", "ou_user")
        self.assertEqual(here.call_args.args[3], f"stop-auto-{self.done}")

    def test_a_card_that_did_not_go_on_by_itself_has_nothing_to_stop(self):
        for flag in ("stop_auto", "override_auto"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                self.answer("op-x", token=self.token, **{flag: True})
        self.assertEqual(self.saved(self.token)["status"], "pending")
        self.assertNotIn("auto_control", web_pairing.question({**self.saved(self.token), "question_message_id": "om_q"},
                                                             self.ctx_topic.topic_id, 1))

    def test_the_turn_it_started_says_where_the_card_stands(self):
        job = {"job_id": 8, "status": "done"}
        found = web_pairing.question(self.saved(), self.ctx_topic.topic_id, 1, records=[job])["auto_control"]
        self.assertEqual((found["state"], found["state_label"], found["can_stop"]), ("done", "已做完", False))


class AutonomySettingsTest(SettingsCase):
    def op(self, **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def autonomy(self):
        return self.snap()["config"]["autonomy"]

    def test_the_config_carries_the_mode_and_its_rows(self):
        found = self.autonomy()
        self.assertEqual((found["mode"], found["words"], found["busy_until"], found["busy_return_mode"]),
                         ("manual", "严格手动", None, None))
        self.assertEqual((found["night_minutes"], found["busy_wait_minutes"], found["max_per_topic"]), (10, 10, 2))
        rows = {row["kind"]: row for row in found["rows"]}
        self.assertEqual(set(rows), set(settings_rows.AUTONOMY_KINDS))
        mode = rows[settings_rows.AUTONOMY_MODE]
        self.assertEqual((mode["current"], mode["editable"]), ("manual", True))
        self.assertEqual([o["value"] for o in mode["options"]], ["manual", "night", "busy_2h", "busy_4h", "busy_today"])
        self.assertTrue(mode["when"])

    def test_the_page_turns_busy_on_and_off_and_sets_its_wait_and_the_cap(self):
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="20")[0], "done")
        self.assertEqual(butler_settings.load(self.ctx.state_dir).autonomy_mode, "night")
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.autonomy_mode, saved.busy_return_mode, saved.night_auto_advance), ("busy", "night", 20))
        found = self.autonomy()
        self.assertEqual(found["mode"], "busy")
        self.assertEqual(found["busy_until"], saved.busy_until)
        self.assertTrue(found["words"].startswith("忙碌托管中，到 ") and found["words"].endswith("回到夜间托管"))
        self.assertEqual({row["kind"]: row for row in found["rows"]}[settings_rows.AUTONOMY_MODE]["current"], "busy")
        self.assertEqual(self.op(what="row", kind=settings_rows.BUSY_WAIT, option="5")[0], "done")
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTO_CAP, option="3")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.busy_wait_minutes, saved.max_per_topic), (5, 3))
        for kind, option in ((settings_rows.AUTO_CAP, "9"), (settings_rows.BUSY_WAIT, "off"),
                             (settings_rows.AUTONOMY_MODE, "always")):
            with self.subTest(kind=kind, option=option):
                self.assertEqual(self.op(what="row", kind=kind, option=option)[0], "failed")
        # 夜间自动推进's own row under 忙碌托管: only what it returns to.
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="off")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.autonomy_mode, saved.busy_return_mode, saved.night_auto_advance), ("busy", "manual", 0))
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="manual")[0], "done")
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual((written["autonomy_mode"], written["night_auto_advance"]), ("manual", 0))
        self.assertNotIn("busy_until", written)

    def test_a_click_racing_busys_end_is_worked_out_from_the_file_under_the_lock(self):
        # The watcher already wrote 忙碌托管 back to 夜间托管; the page's click read the settings just before that.
        write_json(self.ctx.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "autonomy_mode": "night",
                                                               "night_auto_advance": 10})
        stale = dataclasses.replace(BUSY, busy_until=9e9)
        with mock.patch("covey.core.butler_settings.load", return_value=stale), \
                mock.patch("covey.app.web.web_rules.butler_settings.load", return_value=stale):
            self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="off")[0], "done")
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual((written["autonomy_mode"], written["night_auto_advance"]), ("manual", 0))

    def test_plus_one_hour_extends_busy_and_says_why_not_once_it_is_over_or_at_its_cap(self):
        extend = dict(what="row", kind=settings_rows.AUTONOMY_MODE, option=night.BUSY_EXTEND)
        self.assertEqual(self.op(**extend), ("failed", night.EXTEND_OVER))  # 严格手动: nothing to extend.
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        until = butler_settings.load(self.ctx.state_dir).busy_until
        status, said = self.op(**extend)
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((status, saved.busy_until, saved.autonomy_mode), ("done", until + 3600, "busy"))
        self.assertEqual(said, f"已延长 1 小时：忙碌托管到 {night.clock(saved.busy_until)}，到点回到严格手动。")
        butler_settings.update(self.ctx.state_dir, busy_until=time.time() + 13 * 3600)
        self.assertEqual(self.op(**extend), ("failed", night.EXTEND_CAPPED))

    def test_plus_one_hour_near_its_cap_says_how_far_it_really_went(self):
        extend = dict(what="row", kind=settings_rows.AUTONOMY_MODE, option=night.BUSY_EXTEND)
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        for short, gained in ((150, "2 分钟"), (20, "不到 1 分钟")):
            with self.subTest(short=short):
                butler_settings.update(self.ctx.state_dir, busy_until=time.time() + 12 * 3600 - short)
                status, said = self.op(**extend)
                saved = butler_settings.load(self.ctx.state_dir)
                self.assertEqual(status, "done")
                self.assertEqual(said, f"只延长了 {gained}：忙碌托管最多开到现在起 12 小时，"
                                       f"已延到上限 {night.clock(saved.busy_until)}，到点回到严格手动。")

    def test_plus_one_hour_racing_busys_end_extends_nothing(self):
        # The watcher already wrote 忙碌托管 back to 夜间托管; the page's click read the settings just before that.
        write_json(self.ctx.state_dir / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "autonomy_mode": "night",
                                                               "night_auto_advance": 10})
        stale = dataclasses.replace(BUSY, busy_since=time.time() - 600, busy_until=time.time() + 600)
        with mock.patch("covey.core.butler_settings.load", return_value=stale):
            self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option=night.BUSY_EXTEND),
                             ("failed", night.EXTEND_OVER))
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual(written["autonomy_mode"], "night")
        self.assertNotIn("busy_until", written)

    def test_the_config_lists_the_cards_that_went_on_lately_newest_first(self):
        questions, now, topic = self.ctx.state_dir / "questions", time.time(), "ab" * 16
        stamp = {"at": now - 86400, "wait": 600, "until": now, "mode": "busy"}

        def went_on(n, at, **extra):
            write_json(questions / f"{n:016x}.json", {
                "token": f"{n:016x}", "topic_id": topic, "chat_id": "dm", "status": "answered", "response_kind": night.KIND,
                "questions": [allowed()], "answers": {"fmt": {"answers": ["CSV（推荐）"]}}, "answered_at": at,
                night.RECORD: stamp, "continuation_job_id": 100 + n, "delivery_state": "running", **extra})
        for n in range(web_autonomy.RECENT_MOST + 2):
            went_on(n, now - 3600 - n * 60)
        went_on(99, now - 8 * 86400)  # Older than a week.
        went_on(98, now - 60, response_kind="answer")  # The owner's own answer.
        found = self.autonomy()
        self.assertEqual((found["recent_total"], len(found["recent"])), (web_autonomy.RECENT_MOST + 2, web_autonomy.RECENT_MOST))
        first = found["recent"][0]
        self.assertEqual((first["token"], first["topic_key"], first["pick"], first["mode"], first["state"], first["can_stop"]),
                         (f"{0:016x}", topic, "CSV（推荐）", "busy", "running", True))
        self.assertEqual(first["at"], now - 3600)
        self.assertEqual([each["at"] for each in found["recent"]], sorted((each["at"] for each in found["recent"]), reverse=True))
        # Stopped from its card: 设置 is pushed again, and lists it stopped.
        stamps = self.web.stamps()
        went_on(0, now - 3600, **{night.CONTROL: {"stopped_at": now}})
        self.assertNotEqual(self.web.stamps(), stamps)
        self.assertEqual(self.autonomy()["recent"][0]["state"], "stopped")

    def test_the_night_row_says_what_goes_on_and_under_busy_what_it_changes(self):
        # A hand edit that disagrees: the row says what the mode does (off), not the number alone.
        write_json(self.ctx.state_dir / butler_settings.FILE, {"autonomy_mode": "manual", "night_auto_advance": 20})
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual((found["current"], found["minutes"]), ("off", 0))
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="busy_2h")[0], "done")
        found = self.snap()["config"]["night_auto_advance"]
        self.assertEqual(found["when"], web_rules.WHEN_NIGHT_AUTO_BUSY)
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="10"),
                         ("done", web_rules.SAVED_NIGHT_AUTO_BUSY))
        self.assertEqual(self.snap()["config"]["night_auto_advance"]["current"], "10")  # 忙碌托管 returns to 夜间托管 now.


if __name__ == "__main__":
    unittest.main()
