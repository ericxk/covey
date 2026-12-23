"""``covey checkpoint`` (core/checkpoint_cli.py, core/checkpoint_write.py): a topic's turn writes its checkpoint through the
command, and what the Bridge would read other than meant is told in the same turn instead of fixed silently afterwards."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from support.checkout import local_checkout

from covey.core import (ask_kinds, checkpoint, checkpoint_cli, checkpoint_write, home, night_auto_advance, projects,
                        question_gate, revisit_checks, shown_images, topic_wake, turn_source)
from covey.core.jobs import checkpoint_file, job_key
from covey.core.run_dir import HANDOFF
from covey.core.state import write_json
from covey.core.topics import topic_file

TOPIC = "1" * 32
KEY = "om_turn1"
NOW = "2026-12-15T09:00:00Z"
COSTED = "不选就要多等一天"  # A description that says what not taking it costs (core/question_gate.py CONSEQUENCE).
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def choice(qid="q1", **more):
    """A small single choice of kind other whose recommended option says its cost: a card that goes as it is."""
    return {"id": qid, "header": "做法", "question": "用哪种做法？", "kind": "other",
            "options": [{"label": "甲（推荐）", "description": COSTED}, {"label": "乙", "description": "改动更大，要多测一轮"}],
            **more}


class Turn(unittest.TestCase):
    """A state directory with one local topic of the owner's private chat and one running turn of it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.task_dir = self.seed(TOPIC, KEY)
        self.path = checkpoint_file(self.state, KEY)
        write_json(self.path, {"phase": "准备处理本轮请求", "completed": [], "artifacts": [], "external_tasks": [],
                               "next_step": "", "requires_user": False})

    def seed(self, topic, key, *, chat="oc_owner", topic_extra=None, extras=None):
        write_json(topic_file(self.state, topic), {"topic_id": topic, "chat_id": chat, "workdir": str(self.root),
                                                   **(topic_extra or {})})
        task_dir = self.state / "runs" / key
        task_dir.mkdir(parents=True)
        write_json(task_dir / HANDOFF, {"schema_version": 1, "job": {
            "fields": {"job_id": 7, "topic_id": topic, "chat_id": chat, "message_id": key, "checkpoint_path": ""},
            "extras": extras or {}}})
        return task_dir

    def env(self, **over):
        return {"COVEY_TASK_DIR": str(self.task_dir), "COVEY_STATE": str(self.state), "COVEY_TOPIC": TOPIC, **over}

    def run_cli(self, *args, stdin=None, env=None):
        """(exit code, stdout, stderr) of ``covey checkpoint <args>`` run in this process."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or self.env()), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", io.StringIO(stdin or "")):
            code = checkpoint_cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def data(self):
        return json.loads(self.path.read_text(encoding="utf-8"))


class FindsTheTurnTest(Turn):
    def test_the_checkpoint_is_the_one_of_the_turn_it_runs_in(self):
        code, out, _ = self.run_cli("set", '{"phase":"读代码"}')
        self.assertEqual(code, 0)
        self.assertEqual(self.path, self.state / "checkpoints" / (job_key(KEY, 7) + ".json"))
        self.assertEqual(self.data()["phase"], "读代码")
        self.assertIn("已写入：阶段 读代码", out)

    def test_the_read_and_the_write_are_under_the_checkpoint_lock_the_bridge_takes(self):
        said, real_write = [], checkpoint_write.write

        @contextlib.contextmanager
        def lock(namespace, key):
            said.append(("take", namespace, Path(key)))
            yield
            said.append(("let go", namespace, Path(key)))

        def write(path, data):
            said.append(("write", "", Path(path)))
            real_write(path, data)

        with mock.patch.object(checkpoint_cli, "resource_lock", lock), \
                mock.patch.object(checkpoint_write, "write", side_effect=write):
            self.assertEqual(self.run_cli("add", "completed", "读完代码")[0], 0)
        self.assertEqual(said, [("take", "checkpoint", self.path), ("write", "", self.path),
                                ("let go", "checkpoint", self.path)])

    def test_outside_a_turn_or_with_another_topic_named_it_is_refused(self):
        code, _, err = self.run_cli("set", '{"phase":"x"}', env={"COVEY_TASK_DIR": "", "COVEY_STATE": str(self.state)})
        self.assertEqual(code, checkpoint_cli.REFUSED)
        self.assertIn("COVEY_TASK_DIR", err)
        code, _, err = self.run_cli("set", '{"phase":"x"}', env=self.env(COVEY_TOPIC="2" * 32))
        self.assertEqual(code, checkpoint_cli.REFUSED)
        self.assertIn("COVEY_TOPIC", err)
        self.assertEqual(self.data()["phase"], "准备处理本轮请求")

    def test_a_turn_whose_record_names_no_job_writes_no_shared_file(self):
        for message_id, job_id in (("", 0), ("", "0"), ("", None), ("   ", ""), ("///", 0)):
            with self.subTest(message_id=message_id, job_id=job_id):
                write_json(self.task_dir / HANDOFF, {"schema_version": 1, "job": {"fields": {
                    "job_id": job_id, "topic_id": TOPIC, "chat_id": "oc_owner", "message_id": message_id}}})
                code, _, err = self.run_cli("set", '{"phase":"ghost"}')
                self.assertEqual(code, checkpoint_cli.REFUSED, err)
                self.assertFalse((self.state / "checkpoints" / "job.json").exists())
        write_json(self.task_dir / HANDOFF, {"schema_version": 1, "job": {"fields": {
            "job_id": 9, "topic_id": TOPIC, "chat_id": "oc_owner", "message_id": ""}}})
        self.assertEqual(self.run_cli("set", '{"phase":"按任务号"}')[0], 0)
        self.assertEqual(json.loads(checkpoint_file(self.state, job_key("", 9)).read_text("utf-8"))["phase"], "按任务号")

    def test_turns_that_keep_no_checkpoint_are_refused(self):
        proxy = self.seed("3" * 32, "om_proxy", topic_extra={"proxy": True})
        code, _, err = self.run_cli("show", env=self.env(COVEY_TASK_DIR=str(proxy), COVEY_TOPIC="3" * 32))
        self.assertEqual(code, checkpoint_cli.REFUSED)
        self.assertIn("代答", err)
        ask = {turn_source.FIELD: {"v": 1, "kind": turn_source.ASK}}
        self.assertIn("协作", topic_wake.checkpoint_refusal(self.state, TOPIC, "oc_owner", job_record=ask))
        with mock.patch.object(projects, "topic_project", return_value=projects.TopicProject("p1", projects.LEAD, "oc_owner")), \
                mock.patch.object(projects, "is_lead_topic", return_value=True):
            self.assertIn("project_ask", topic_wake.checkpoint_refusal(self.state, TOPIC, "oc_owner"))
        self.assertEqual(topic_wake.checkpoint_refusal(self.state, TOPIC, "oc_owner"), "")


class SetTest(Turn):
    def test_it_changes_the_fields_given_keeps_the_bridges_and_stamps_the_time(self):
        write_json(self.path, {**self.data(), "saved_user_answers": {"q1": "甲"}, "origin": "project_ask"})
        code, _, _ = self.run_cli("set", '{"phase":"改代码","next_step":"跑测试","completed":null}')
        self.assertEqual(code, 0)
        data = self.data()
        self.assertEqual((data["phase"], data["next_step"]), ("改代码", "跑测试"))
        self.assertNotIn("completed", data)
        self.assertEqual((data["saved_user_answers"], data["origin"]), ({"q1": "甲"}, "project_ask"))
        self.assertRegex(data["updated_at"], r"^\d{4}-\d\d-\d\dT")

    def test_a_wrong_write_lists_every_reason_and_leaves_the_file_as_it_was(self):
        before = self.path.read_bytes()
        code, out, err = self.run_cli("set", json.dumps({
            "origin": "x", "completed": "做完了", "requires_user": "true",
            "steps": [{"title": "一", "state": "doing"}, {"title": "二", "state": "doing"}]}))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertEqual(out, "")
        for words in ("origin：这是 Bridge 写的字段", "completed：要是列表", "requires_user：要是布尔值（true 或 false）",
                      "steps：第 1、2 步都是 doing"):
            self.assertIn(words, err)
        self.assertEqual(self.path.read_bytes(), before)

    def test_json_comes_from_standard_input_and_a_bad_one_says_where(self):
        code, _, _ = self.run_cli("set", stdin='{"phase":"写 it\'s 的说明"}')
        self.assertEqual(code, 0)
        self.assertEqual(self.data()["phase"], "写 it's 的说明")
        code, _, err = self.run_cli("set", '{"phase":')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("第 1 行", err)
        self.assertIn("<<'EOF'", err)

    def test_an_unread_field_is_kept_with_a_note(self):
        code, out, _ = self.run_cli("set", '{"evidence":"见报告"}')
        self.assertEqual(code, 0)
        self.assertIn("evidence：Bridge 不读这个字段", out)
        self.assertEqual(self.data()["evidence"], "见报告")

    def test_a_field_the_bridge_reads_elsewhere_is_no_unread_one(self):
        code, out, _ = self.run_cli("set", '{"collab_gap":"缺另一个话题的接口文档"}')
        self.assertEqual(code, 0)
        self.assertNotIn("Bridge 不读", out)

    def test_nan_and_infinity_are_never_written(self):
        before = self.path.read_bytes()
        code, _, err = self.run_cli("set", '{"revisit":{"minutes":Infinity,"look":"CI"}}')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("revisit：minutes 要是分钟数", err)
        code, _, err = self.run_cli("set", '{"external_tasks":[{"id":"x","progress":NaN}]}')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("NaN 或 Infinity", err)
        self.assertEqual(self.path.read_bytes(), before)

    def test_the_file_is_replaced_whole_and_no_temporary_file_is_left(self):
        before = os.stat(self.path).st_ino
        self.assertEqual(self.run_cli("set", '{"phase":"x"}')[0], 0)
        self.assertNotEqual(os.stat(self.path).st_ino, before)
        left = sorted(p.name for p in self.path.parent.iterdir() if p.name != ".locks")  # The checkpoint lock's place.
        self.assertEqual(left, [self.path.name])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_hand_written_file_that_is_not_json_is_written_over_with_a_note(self):
        self.path.write_text("{oops", encoding="utf-8")
        code, out, _ = self.run_cli("set", '{"phase":"x"}')
        self.assertEqual(code, 0)
        self.assertIn("不是合法 JSON", out)
        self.assertEqual(self.data()["phase"], "x")

    def test_a_checkpoint_that_is_a_symlink_is_never_written(self):
        target = self.root / "elsewhere.json"
        target.write_text("{}", encoding="utf-8")
        self.path.unlink()
        self.path.symlink_to(target)
        code, _, err = self.run_cli("set", '{"phase":"x"}')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("符号链接", err)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}")

    def test_waiting_for_the_owner_without_a_question_is_refused(self):
        code, _, err = self.run_cli("set", '{"requires_user":true}')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("covey checkpoint ask", err)
        code, _, err = self.run_cli("set", json.dumps({"questions": [choice()]}))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("requires_user 不是 true", err)


class AddAndStepTest(Turn):
    def test_add_appends_once_and_an_artifact_is_an_absolute_path(self):
        self.assertEqual(self.run_cli("add", "completed", "读完", "设计")[0], 0)
        code, out, _ = self.run_cli("add", "completed", "读完 设计")
        self.assertEqual(code, 0)
        self.assertIn("已有这一条", out)
        self.assertEqual(self.data()["completed"], ["读完 设计"])
        code, _, err = self.run_cli("add", "artifacts", "report.md")
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("绝对路径", err)
        code, out, _ = self.run_cli("add", "artifacts", str(self.root / "later.md"))
        self.assertEqual(code, 0)
        self.assertIn("还不存在", out)
        self.assertEqual(self.run_cli("add", "phase", "x")[0], checkpoint_cli.BAD)
        spaced = self.root / "my  report.md"
        spaced.write_text("x", encoding="utf-8")
        code, out, _ = self.run_cli("add", "artifacts", f"  {spaced} ")
        self.assertEqual(code, 0)
        self.assertNotIn(f"{spaced} 现在还不存在", out)
        self.assertEqual(self.data()["artifacts"][-1], str(spaced))

    def test_step_moves_the_one_doing(self):
        steps = [{"title": "读", "state": "doing"}, {"title": "改", "state": "todo"}, {"title": "测", "state": "todo"}]
        self.assertEqual(self.run_cli("set", json.dumps({"steps": steps}))[0], 0)
        code, out, _ = self.run_cli("step", "2", "doing")
        self.assertEqual(code, 0)
        self.assertIn("第 1 步从 doing 改回 todo", out)
        self.assertIn("第 2/3 步：改", out)
        self.assertEqual([s["state"] for s in self.data()["steps"]], ["todo", "doing", "todo"])
        self.assertEqual(self.run_cli("step", "测", "done")[0], 0)
        self.assertEqual(self.data()["steps"][2]["state"], "done")
        code, _, err = self.run_cli("step", "部署", "doing")
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("1 读；2 改；3 测", err)
        self.assertEqual(self.run_cli("step", "1", "finished")[0], checkpoint_cli.BAD)
        code, _, err = self.run_cli("step", "²", "done")
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("没有“²”这一步", err)

    def test_a_long_title_is_a_note_and_too_many_steps_an_error(self):
        code, out, _ = self.run_cli("set", json.dumps({"steps": [{"title": "很" * 40, "state": "doing"}]}))
        self.assertEqual(code, 0)
        self.assertIn("截短", out)
        many = [{"title": f"第{n}步", "state": "todo"} for n in range(checkpoint.MAX_STEPS + 1)]
        self.assertEqual(self.run_cli("set", json.dumps({"steps": many}))[0], checkpoint_cli.BAD)


class AskTest(Turn):
    def test_ask_writes_the_card_and_the_bridge_reads_it_as_waiting(self):
        code, out, _ = self.run_cli("ask", json.dumps({"questions": [choice()]}))
        self.assertEqual(code, 0, out)
        data = self.data()
        self.assertIs(data["requires_user"], True)
        self.assertEqual(data["question"], "用哪种做法？")
        self.assertTrue(checkpoint.needs_owner(data))
        self.assertEqual(checkpoint.normalize_questions(data["questions"], data["question"])[0]["id"], "q1")
        self.assertIn("等用户（1 题", out)

    def test_a_small_choice_without_its_cost_more_than_four_and_a_secret_are_refused(self):
        bare = choice(options=[{"label": "甲（推荐）", "description": "好"}, {"label": "乙"}])
        code, _, err = self.run_cli("ask", json.dumps([bare]))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("“甲”没写不选它的代价", err)
        for fields in ({"cost": "手机入口会跟着往后推"}, {"decision_pack": {"cost": "手机入口会跟着往后推"}}):
            with self.subTest(fields=fields):  # Said in the question's own field, it is said.
                self.assertEqual(self.run_cli("ask", json.dumps([{**bare, **fields}]))[0], 0)
        self.assertEqual(self.run_cli("set", json.dumps({"requires_user": False, "questions": []}))[0], 0)
        code, _, err = self.run_cli("ask", json.dumps([choice(f"q{n}") for n in range(5)]))
        self.assertIn(f"一次最多问 {checkpoint_write.ASK_MAX} 题", err)
        code, _, err = self.run_cli("ask", json.dumps([{"id": "k", "question": "给我令牌", "isSecret": True},
                                                       {"id": "k", "header": "空"}]))
        self.assertIn("密钥", err)
        self.assertIn("第 2 题要有 question", err)
        self.assertIn("id 有重复", err)
        self.assertNotIn("questions", self.data())

    def test_a_small_choice_is_written_with_a_note_to_do_it_as_recommended(self):
        """Only a note: a turn that means to ask it still can, and the turn's end sends the card back for it once."""
        named = choice(header="命名", question="新函数叫 load_rows 还是 read_rows？")
        code, out, err = self.run_cli("ask", json.dumps([named]))
        self.assertEqual(code, 0, err)
        self.assertIn("提示：questions：第 1 题是能撤回的小事：直接按推荐做、从问题里拿掉，在最终回复里写一句选了哪个、怎么改回", out)
        self.assertIn("确实错了代价高的在 context 写清后果，用户明说要他定的 kind 写 owner_asked", out)
        self.assertNotIn("改成 decision", out)
        self.assertEqual(self.data()["questions"][0]["id"], "q1")
        cheap = [{"label": "甲（推荐）", "description": "不选就得再改一遍调用处"}, {"label": "乙"}]
        code, out, err = self.run_cli("ask", json.dumps([{**named, "kind": "decision", "options": cheap}]))
        self.assertEqual(code, 0, err)
        self.assertIn("第 1 题是能撤回的小事", out)  # Declaring it a decision makes it no less small.
        for quiet in ({**named, "kind": "decision"},  # A decision that says it costs a day is taken at its word.
                      choice(header="推进顺序", question="新版接下来按什么顺序推进？", kind="decision"),
                      choice(header="做法", question="按哪种做？"), choice(night_auto=True)):
            with self.subTest(quiet=quiet):
                code, out, err = self.run_cli("ask", json.dumps([quiet]))
                self.assertEqual(code, 0, err)
                self.assertNotIn("能撤回的小事", out)
        bare = choice(header="命名", question="新函数叫什么？", options=[{"label": "甲（推荐）", "description": "好"}, {"label": "乙"}])
        code, _, err = self.run_cli("ask", json.dumps([bare]))
        self.assertEqual(code, checkpoint_cli.BAD)  # Kept without its cost: refused, as any low-risk choice is.
        self.assertIn("“甲”没写不选它的代价", err)
        self.assertIn("提示：questions：第 1 题是能撤回的小事", err)

    def test_a_card_whose_questions_were_all_done_as_recommended_is_taken_away_with_set(self):
        """The bounce tells the turn to drop what it was told to do: ``set`` with ``requires_user`` false and ``questions``
        [] takes the card and its summary away; ``ask`` still wants a question, and so does a card still waiting."""
        named = choice(header="命名", question="新函数叫 load_rows 还是 read_rows？")
        self.assertEqual(self.run_cli("ask", json.dumps({"questions": [named], "question": "函数叫什么"}))[0], 0)
        code, _, err = self.run_cli("set", json.dumps({"questions": []}))
        self.assertEqual(code, checkpoint_cli.BAD)  # Still waiting for the owner: a card of no question is refused.
        self.assertIn("questions 不能为空", err)
        self.assertTrue(checkpoint.needs_owner(self.data()))
        code, out, err = self.run_cli("set", json.dumps({"requires_user": False, "questions": []}))
        self.assertEqual(code, 0, err)
        self.assertIn("不等用户", out)
        data = self.data()
        self.assertEqual((data["requires_user"], "questions" in data, "question" in data), (False, False, False))
        self.assertFalse(checkpoint.needs_owner(data))
        code, _, err = self.run_cli("ask", json.dumps({"questions": []}))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("questions 不能为空", err)

    def test_the_options_without_their_cost_are_named_in_the_cards_order(self):
        small = choice("q1", header="命名", question="新函数叫什么？", options=[{"label": "甲（推荐）", "description": "好"},
                                                                                  {"label": "乙"}])
        decision = choice("q2", kind="decision", question="先拆服务还是保持单体？",
                          options=[{"label": "单体（推荐）", "description": "稳"}, {"label": "拆服务"}])
        code, _, err = self.run_cli("ask", json.dumps([small, decision]))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("推荐项“甲”、“单体”没写不选它的代价", err)

    def test_a_choice_beside_a_high_risk_question_still_needs_its_cost(self):
        deploy = {"id": "d", "question": "现在部署到线上吗？", "kind": "deploy",
                  "options": [{"label": "部署（推荐）"}, {"label": "先不部署"}]}
        bare = choice(options=[{"label": "甲（推荐）", "description": "好"}, {"label": "乙"}])
        code, _, err = self.run_cli("ask", json.dumps([deploy, bare]))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("“甲”没写不选它的代价", err)
        self.assertNotIn("“部署”", err)
        self.assertEqual(self.run_cli("ask", json.dumps([deploy, choice()]))[0], 0)

    def test_a_decision_is_not_for_tuoguan_to_pick(self):
        code, _, err = self.run_cli("ask", json.dumps([choice(kind="decision", night_auto=True)]))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("第 1 题标了 night_auto，但要用户本人定", err)

    def test_a_high_risk_card_goes_as_it_is_and_a_missing_recommendation_is_a_note(self):
        deploy = {"id": "d", "question": "现在部署到线上吗？", "kind": "deploy",
                  "options": [{"label": "部署"}, {"label": "先不部署"}]}
        code, out, _ = self.run_cli("ask", json.dumps({"questions": [deploy], "question": "要不要部署"}))
        self.assertEqual(code, 0)
        self.assertIn("没有推荐项", out)
        self.assertEqual(self.data()["question"], "要不要部署")

    def test_night_auto_needs_its_kind_and_one_recommendation(self):
        marked = choice(night_auto=True)
        marked.pop("kind")
        code, _, err = self.run_cli("ask", json.dumps([marked]))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn('第 1 题标了 night_auto，但提问时没写明 "kind":"other"', err)
        self.assertEqual(self.run_cli("ask", json.dumps([choice(night_auto=True)]))[0], 0)
        self.assertEqual(self.run_cli("ask", json.dumps([choice(night_auto="yes")]))[0], checkpoint_cli.BAD)

    def test_string_and_aliased_options_are_judged_as_the_bridge_shapes_them(self):
        for options in (["甲（推荐）", "乙"], [{"text": "甲（推荐）"}, {"title": "乙"}]):
            with self.subTest(options=options):
                card = [{"id": "q1", "question": "用哪套？", "kind": "other", "options": options}]
                self.assertIsNotNone(question_gate.check(checkpoint.normalize_questions(card, "")))
                code, out, err = self.run_cli("ask", json.dumps(card))
                self.assertEqual(code, checkpoint_cli.BAD, out)
                self.assertIn("“甲”没写不选它的代价", err)
                self.assertNotIn("没有推荐项", err + out)
        several = {"id": "m", "question": "要哪几个？", "kind": "other", "multiSelect": True, "options": ["a", "b"]}
        code, out, _ = self.run_cli("ask", json.dumps([several]))
        self.assertEqual(code, 0, out)
        self.assertNotIn("单选题", out)

    def test_night_auto_on_a_card_of_several_follows_the_bridge(self):
        blocked = choice("q1", kind="blocked", night_auto=True)
        mixed = [blocked, choice("q2", night_auto=True)]
        trusted = types.SimpleNamespace(multi=True, blocked=True)  # The level that takes the most.
        self.assertTrue(night_auto_advance.refusal({"questions": checkpoint.normalize_questions(mixed, "")}, trusted))
        code, _, err = self.run_cli("ask", json.dumps(mixed))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("第 1 题标了 night_auto，但卡住才问的题只有单独一张卡时才能标", err)
        half = [choice("q1", night_auto=True), choice("q2")]
        self.assertTrue(night_auto_advance.refusal({"questions": checkpoint.normalize_questions(half, "")}, trusted))
        code, _, err = self.run_cli("ask", json.dumps(half))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("只有第 1 题标了 night_auto：几道题的卡要每道都标", err)
        both = [choice("q1", night_auto=True), choice("q2", night_auto=True)]
        self.assertEqual(night_auto_advance.refusal({"questions": checkpoint.normalize_questions(both, "")}, trusted), "")
        self.assertEqual(self.run_cli("ask", json.dumps(both))[0], 0)
        self.assertEqual(self.run_cli("ask", json.dumps([choice("q1", kind="blocked", night_auto=True)]))[0], 0)

    def test_blank_ids_are_left_to_the_bridge_and_are_no_repeat(self):
        code, out, err = self.run_cli("ask", json.dumps([choice("  "), choice("   ")]))
        self.assertEqual(code, 0, err)
        self.assertEqual([q["id"] for q in checkpoint.normalize_questions(self.data()["questions"], "")], ["q1", "q2"])
        self.assertIn("id 有重复", self.run_cli("ask", json.dumps([choice(" a "), choice("a")]))[2])

    def test_a_leads_project_ask_is_judged_by_the_same_checks(self):
        self.assertEqual(checkpoint_write.card_errors([{"id": "a", "question": "a?"}], strict=True)[0],
                         f"第 1 题的 kind 只能是 {'、'.join(ask_kinds.QUESTION_KINDS)} 之一")
        self.assertEqual(checkpoint_write.card_errors([{"question": "a?", "kind": "other"}], strict=True),
                         ["第 1 题要有 id 和 question"])
        self.assertEqual(checkpoint_write.card_errors([{"question": "a?"}]), [])


class RevisitAndImagesTest(Turn):
    def test_a_wrong_revisit_is_told_in_the_words_the_bridge_would_have_used_later(self):
        code, _, err = self.run_cli("set", '{"revisit":{"minutes":"半小时","look":"CI"}}')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("revisit：minutes 要是分钟数", err)
        check = {"run": ["bash", "-c", "test -e /x"]}
        code, _, err = self.run_cli("set", json.dumps({"revisit": {"minutes": 30, "look": "CI", "check": check}}))
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn(revisit_checks.parse(check), err)
        code, _, err = self.run_cli("set", json.dumps({"revisit": {"minutes": 30, "check": {"run": "test -e /x"}}}))
        self.assertIn(revisit_checks.parse({"run": "test -e /x"}), err)

    def test_a_revisit_out_of_range_is_kept_within_it_with_a_note(self):
        code, out, _ = self.run_cli("set", json.dumps({"revisit": {"minutes": 1, "look": "看训练",
                                                                   "check": {"run": ["test", "-e", "/x"]}}}))
        self.assertEqual(code, 0)
        self.assertIn("minutes 按 3 算", out)
        self.assertIn("3 分钟后回来看", out)

    def test_images_must_be_absolute_existing_image_files(self):
        shot = self.root / "qr.png"
        shot.write_bytes(PNG)
        code, _, err = self.run_cli("set", json.dumps({"show_images": ["qr.png", str(self.root / "none.png"),
                                                                       {"path": str(shot), "urgent": "yes"},
                                                                       str(self.root / "a.txt")]}))
        self.assertEqual(code, checkpoint_cli.BAD)
        for words in ("第 1 张（qr.png）要是绝对路径", "第 2 张", "文件不存在", "第 3 张的 urgent 要是 true 或 false",
                      "第 4 张", "不是图片文件"):
            self.assertIn(words, err)
        self.assertEqual(self.run_cli("set", json.dumps({"show_images": [{"path": str(shot), "urgent": True}]}))[0], 0)

    def test_the_bridge_sends_what_the_command_lets_through(self):
        from covey.app.turns import turn_images
        shot = self.root / "shot.png"
        shot.write_bytes(PNG)
        empty = self.root / "empty.png"
        empty.write_bytes(b"")
        for path in (str(shot), str(empty), "shot.png", str(self.root / "none.png")):
            with self.subTest(path):
                self.assertEqual(bool(turn_images.wanted({"show_images": [path]})), not shown_images.problem(path))

    def test_a_gist_without_its_essence_or_goal_is_refused(self):
        code, _, err = self.run_cli("set", '{"topic_gist":{"goal":"做完"}}')
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("essence", err)
        self.assertEqual(self.run_cli("set", '{"topic_gist":{"essence":"给 X 加 Y"}}')[0], checkpoint_cli.BAD)
        self.assertEqual(self.run_cli("set", '{"topic_gist":{"essence":"给 X 加 Y","goal":"上线"}}')[0], 0)


class HelpAndShowTest(Turn):
    def test_help_says_every_field_the_rules_no_longer_spell_out(self):
        for field in ("", "phase", "completed", "artifacts", "external_tasks", "next_step", "steps", "ask", "questions",
                      "delivery", "acceptance", "show_images", "revisit", "unchanged", "topic_gist", "ask_butler",
                      "criteria", "memory"):
            with self.subTest(field):
                code, out, _ = self.run_cli("help", *((field,) if field else ()))
                self.assertEqual(code, 0)
                self.assertTrue(out.strip())
        self.assertEqual(self.run_cli("help", "nonsense")[0], checkpoint_cli.BAD)
        self.assertEqual(self.run_cli()[0], checkpoint_cli.BAD)

    def test_help_ask_lists_the_question_kinds_in_their_order(self):
        text = checkpoint_cli.help_text("ask")
        self.assertIn(checkpoint.KIND_RULE, text)
        listed = re.search(r"（([a-z_、]+)）", checkpoint.KIND_RULE)
        self.assertEqual(tuple(listed.group(1).split("、")), ask_kinds.QUESTION_KINDS)
        for words in ("decision", "能撤回的小事", "先退回一次"):
            self.assertIn(words, text)
        revisit = checkpoint_cli.help_text("revisit")
        for number in (revisit_checks.EVERY_MIN, revisit_checks.EVERY_MAX, revisit_checks.EVERY_DEFAULT):
            self.assertIn(str(number), revisit)

    def test_the_rules_ask_the_cost_of_the_recommended_option_only(self):
        rules = checkpoint.checkpoint_rules(topic_first=True)
        self.assertIn("推荐项写不选它的代价", rules)
        self.assertNotIn("每个选项写不选它的代价", rules)
        self.assertIn("要写不选推荐项的代价：写在推荐项的 description，或写在这题的 cost", checkpoint_cli.help_text("ask"))

    def test_show_prints_the_checkpoint_and_where_it_is(self):
        code, out, _ = self.run_cli("show")
        self.assertEqual(code, 0)
        self.assertIn("准备处理本轮请求", out)
        self.assertIn(str(self.path), out)


class EntryTest(Turn):
    def test_the_shim_and_the_entry_run_it(self):
        self.assertIn('checkpoint) shift; exec "{python}" -B "{bin}/covey_checkpoint.py" "$@" ;;', home.SHIM_TEXT)
        self.assertIn("covey checkpoint set|add|step|ask|show|help", home.SHIM_TEXT)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.root), **self.env()}
        done = subprocess.run([sys.executable, "-B", str(local_checkout() / "bin" / "covey_checkpoint.py"), "set"],
                              input='{"phase":"从入口写"}', env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.data()["phase"], "从入口写")


    def test_a_shim_without_the_checkpoint_branch_is_written_again(self):
        data_root = self.root / "data"
        release_bin = data_root / "releases" / "rel1" / "bin"
        release_bin.mkdir(parents=True)
        (release_bin / "covey_repo.py").write_text("", encoding="utf-8")
        shim = home.ensure_shim(data_root, tool_bin=release_bin, force=True)
        text = shim.read_text(encoding="utf-8")
        shim.write_text("".join(line for line in text.splitlines(keepends=True) if "covey_checkpoint.py" not in line),
                        encoding="utf-8")
        home.ensure_shim(data_root, tool_bin=release_bin, force=False)
        self.assertIn("covey_checkpoint.py", shim.read_text(encoding="utf-8"))


class TraceTest(unittest.TestCase):
    """The task card's 执行过程 shows a ``covey checkpoint`` step as 更新检查点, as a hand-written one (core/trace.py)."""

    CP = "/state/checkpoints/om_1.json"

    def test_a_command_that_only_writes_the_checkpoint_with_the_command(self):
        from covey.core.text import only_names
        for case in ("covey checkpoint set '{\"phase\":\"x\"}'",
                     "# 写检查点\ncovey checkpoint set <<'EOF'\n{\"phase\":\"it's\"}\nEOF",
                     "/data/bin/covey checkpoint step 2 done",
                     "/bin/bash -lc 'covey checkpoint add completed 跑通测试'"):
            self.assertTrue(only_names(case, self.CP), case)
        for case in ("covey checkpoint set '{}' && pytest -q", "echo covey checkpoint > /repo/notes.txt",
                     "covey repo use covey --write"):
            self.assertFalse(only_names(case, self.CP), case)

    def test_the_step_reads_as_the_checkpoints(self):
        from covey.core.trace import CHECKPOINT_STEP, task_trace
        trace = task_trace()
        now = time.time()
        trace.apply_normalized({"id": "1", "name": "bash", "detail": "covey checkpoint set '{\"phase\":\"x\"}'",
                                "status": "succeeded", "started_at": now, "ended_at": now}, checkpoint=self.CP)
        trace.apply_normalized({"id": "2", "name": "bash", "detail": "covey checkpoint set '{}' && pytest -q",
                                "status": "running", "started_at": now}, checkpoint=self.CP)
        self.assertEqual(trace.steps["1"]["title"], CHECKPOINT_STEP)
        self.assertNotEqual(trace.steps["2"]["title"], CHECKPOINT_STEP)


if __name__ == "__main__":
    unittest.main()
