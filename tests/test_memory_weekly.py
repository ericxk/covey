"""记忆自己长's weekly look (T1039, app/memory/memory_weekly.py): what the owner said with no word of "from now on" kept as 听到的, the
week's look that names what he said again and again (反复说的) and what of the memory can go (体检), and that the code alone
decides what reaches 待审核: nothing is in force or put away before he says 采纳."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import UNSET_OFF
from support import make_context
from support.records import write_job, write_topic

from covey.app.memory import memory_learn, memory_tidy, memory_weekly
from covey.core import memory, memory_review, memstore, projects
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.state import write_json

ON = {memory.ENV: "1"}
OWNER, DM = "ou_owner", "oc_dm"
NOW = 1_800_000_000.0
DAY = 86400.0


def envelope(value) -> str:
    """The small model's answer as Claude Code's JSON envelope (app/butler/track_judge.py answer_text)."""
    return json.dumps({"result": json.dumps(value, ensure_ascii=False)})


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {name: value for name, value in os.environ.items()
                                               if not name.startswith(("COVEY_", "LARK_BRIDGE_"))} | UNSET_OFF | ON, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = []
        self.runtime = mock.Mock(log=self.logs.append, access=mock.Mock(owner_turn=lambda chat, sender: sender == OWNER))
        self.ctx = make_context(Path(tmp.name))
        self.state = Path(self.ctx.state_dir)
        for number in (1, 2, 3, 4):
            write_topic(self.state, topic_id=f"t{number}", topic_number=700 + number, origin={"title": f"话题{number}"})

    def heard(self, rows):
        """听到的 as the turns would have left it: (topic, at, line) each."""
        write_json(memory_weekly.heard_path(self.state), {"version": 1, "rows": [
            {"at": at, "topic": topic, "project": project, "lines": [line], "number": 700 + int(topic[1:])}
            for topic, at, line, project in rows]}, ensure_ascii=False)

    def asker(self, answer):
        asked = []

        def ask(system, data):
            asked.append((system, json.loads(data)))
            return envelope(answer)
        return ask, asked


class HearTest(Case):
    def test_only_his_correction_lines_are_kept_never_an_option_a_forward_a_quote_or_code(self):
        said = "\n".join(["删掉（推荐）", "王小明：这个别动", "> 你别再这样", "```", "别用 rm -rf", "```", "附件：图片 1 张",
                          "能不能大白话给我介绍一下", "这页字太多了，看不过来", "第三行也不要再写了"])
        self.assertEqual(memory_weekly.lines_of(said), ["能不能大白话给我介绍一下", "这页字太多了，看不过来"])
        self.assertEqual(memory_weekly.lines_of("帮我看看这个"), [])  # No mark of a correction.
        self.assertEqual(memory_weekly.lines_of("太" + "长" * 300), [])  # A line past LINE_CHARS is a paste.

    def turn(self, user_text, *, sender=OWNER, key="om_1", **record):
        path = self.state / f"cp-{key}.json"
        write_json(path, {"phase": "完成"})
        write_job(self.state, key, job_id=1, topic_id="t1", chat_id=DM, status="done", user_text=user_text, message_id=key,
                  workspace_name="ws", checkpoint_path=str(path), sender_id=sender, final_text="好的", **record)
        return ReplyJob(job_id=1, user_text=user_text, chat_id=DM, message_id=key, timeout=0, sender_id=sender, topic_id="t1")

    def after(self, job):
        gateway = mock.Mock(runtime=self.runtime, topics=mock.Mock(apps={}))
        with mock.patch.object(memory_learn, "start"):
            memory_learn.after_turn(gateway, mock.Mock(), job, self.ctx)

    def test_a_turn_of_his_with_no_cue_is_heard_and_none_of_anyone_elses(self):
        self.after(self.turn("能不能大白话给我介绍一下？"))
        rows = memory_weekly.heard(self.state, now=None)
        self.assertEqual([row["lines"] for row in rows], [["能不能大白话给我介绍一下？"]])
        self.assertEqual(rows[0]["topic"], "t1")
        self.after(self.turn("能不能大白话给我介绍一下？", sender="ou_other", key="om_2"))  # Someone else in the chat.
        self.after(self.turn("[Bridge 叫醒] 太慢了，别再等", key="om_3"))  # The Bridge's own words.
        self.assertEqual(len(memory_weekly.heard(self.state)), 1)

    def test_with_the_learning_off_nothing_is_heard(self):
        with mock.patch.object(memory, "learning", return_value=False):
            self.after(self.turn("能不能大白话给我介绍一下？"))
        self.assertEqual(memory_weekly.heard(self.state), [])

    def test_rows_older_than_two_weeks_go_and_the_ledger_is_bounded(self):
        record = {"topic_id": "t1"}
        self.assertTrue(memory_weekly.hear(self.state, record, "别再这样写结论了", now=NOW))
        self.assertTrue(memory_weekly.hear(self.state, record, "别再那样写结论了", now=NOW + 15 * DAY))
        self.assertEqual([row["lines"] for row in memory_weekly.heard(self.state, now=NOW + 15 * DAY)], [["别再那样写结论了"]])
        with mock.patch.object(memory_weekly, "MAX_ROWS", 3):
            for n in range(5):
                memory_weekly.hear(self.state, record, f"别再这样写结论了 {n}", now=NOW + 16 * DAY + n)
        self.assertEqual(len(memory_weekly.heard(self.state, now=NOW + 17 * DAY)), 3)


GOOD = [("t1", NOW - 5 * DAY, "这儿有点没太懂，能不能大白话给我介绍一下", ""),
        ("t2", NOW - 4 * DAY, "上述你这里的答案用大白话给我解释一下吧", ""),
        ("t3", NOW - 3 * DAY, "这个能大白话解释一下么？为啥可以这样做", ""),
        ("t1", NOW - 2 * DAY, "感觉这个写起来不对，不要只在当前文档上修改", ""),
        ("t2", NOW - 2 * DAY, "不对呀，这个能不能重写一遍啊", ""),
        ("t3", NOW - 1 * DAY, "这个文档需要重写，中间过程的东西不用突出", "")]


def evidence(*pairs):
    return [{"id": f"f{n}", "quote": quote} for n, quote in pairs]


class RepeatsTest(Case):
    def test_what_he_said_in_three_topics_on_three_days_goes_in_with_his_words_and_nothing_else_does(self):
        self.heard(GOOD)
        answer = {"repeats": [
            {"text": "给我解释结论或方案时，先用大白话说清楚", "evidence": evidence((1, "能不能大白话给我介绍一下"),
                                                                    (2, "用大白话给我解释一下吧"), (3, "这个能大白话解释一下么"))},
            # Three one-off asks of three documents: no run of words they all share (the anchor).
            {"text": "文档写得不对时整篇重写，不在旧稿上修补", "evidence": evidence((4, "不要只在当前文档上修改"),
                                                                     (5, "能不能重写一遍"), (6, "这个文档需要重写"))},
            # A quote that is not his words.
            {"text": "回复要短", "evidence": evidence((1, "回复要短一点"), (2, "用大白话"), (3, "大白话"))}]}
        ask, asked = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 1)
        sent = asked[0][1]
        self.assertEqual([frag["said"] for frag in sent["fragments"]][:1], ["这儿有点没太懂，能不能大白话给我介绍一下"])
        self.assertNotIn("_row", sent["fragments"][0])  # The ledger's own fields never reach the model.
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["flags"], item["suggest"]), ("learn", ["repeat"], {"kind": "rule", "scope": "global"}))
        self.assertEqual(item["text"], "给我解释结论或方案时，先用大白话说清楚")
        self.assertIn("「能不能大白话给我介绍一下」T701", item["quote"])
        self.assertEqual(item["origin"], {"topic_key": "t3", "topic_number": 703})
        # 采纳 writes his rule, in force from the next turn on.
        done = memory_review.decide(self.state, item["key"], "accept", now=NOW)
        entry = memstore.find(self.state, done["refs"][0])
        self.assertEqual((entry.kind, entry.scope, entry.said, entry.status), ("rule", "global", "owner", "active"))

    def test_while_one_is_open_none_is_asked_and_one_turned_down_never_comes_back(self):
        self.heard(GOOD)
        answer = {"repeats": [{"text": "给我解释结论时用大白话说", "evidence": evidence(
            (1, "能不能大白话给我介绍一下"), (2, "用大白话给我解释一下吧"), (3, "这个能大白话解释一下么"))}]}
        ask, asked = self.asker(answer)
        rows = memory_weekly.heard(self.state, now=NOW)
        self.assertEqual(memory_weekly.repeats(self.state, rows, ask, now=NOW), 1)
        self.assertEqual(memory_weekly.repeats(self.state, rows, ask, now=NOW), 0)
        self.assertEqual(len(asked), 1)  # One still open: the model is not asked.
        [item] = memstore.review_items(self.state)
        memory_review.decide(self.state, item["key"], "reject", now=NOW)
        self.assertEqual(memory_weekly.repeats(self.state, rows, ask, now=NOW + WEEK_LATER), 0)
        self.assertEqual(asked[-1][1]["known"][-1], {"where": "拒过", "text": "给我解释结论时用大白话说"})
        self.assertEqual(memstore.review_items(self.state), [])

    def test_one_topic_or_one_day_a_grant_this_machine_or_a_line_in_use_is_never_proposed(self):
        same_topic = [("t1", NOW - 5 * DAY + n * DAY, line, "") for n, line in
                      enumerate(("改完别问我，直接上线", "改完别问我，直接合入", "改完别问我，直接发布"))]
        self.heard(same_topic + [("t2", NOW - DAY, "改完别问我，直接部署到本机", ""), ("t3", NOW - DAY, "改完别问我直接部署吧", "")])
        memstore.add(self.state, kind="rule", scope="global", text="回复主人用中文，会话再长也不换成英文", now=NOW - 9 * DAY)
        answer = {"repeats": [
            {"text": "改完别问我", "evidence": evidence((1, "改完别问我"), (2, "改完别问我"), (3, "改完别问我"))},
            {"text": "改完直接部署到本机，不用问", "evidence": evidence((1, "改完别问我"), (4, "改完别问我"), (5, "改完别问我"))},
            {"text": "回复主人用中文，会话再长也不换成英文", "evidence": evidence((1, "改完别问我"), (4, "改完别问我"), (5, "改完别问我"))}]}
        ask, _ = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)

    def test_said_again_in_one_project_alone_it_is_that_projects(self):
        pid = "a1b2c3d4e5f6"
        self.heard([(topic, at, line, pid) for topic, at, line, _ in GOOD[:3]])
        answer = {"repeats": [{"text": "解释结论时用大白话说", "evidence": evidence(
            (1, "能不能大白话给我介绍一下"), (2, "用大白话给我解释一下吧"), (3, "这个能大白话解释一下么"))}]}
        ask, _ = self.asker(answer)
        memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW)
        [item] = memstore.review_items(self.state)
        self.assertEqual(item["suggest"], {"kind": "rule", "scope": "project", "project_key": pid})

    def test_the_same_mechanical_mistake_said_in_three_topics_is_a_check_for_the_code_not_a_rule(self):
        lines = ("怎么又把 kind 参数写错了，应该是 rule", "kind 参数写错了，应该是 rule 吧", "又是 kind 参数写错了，应该是 rule")
        self.heard([(f"t{n}", NOW - (5 - n) * DAY, line, "") for n, line in enumerate(lines, 1)])
        answer = {"repeats": [{"text": "调用记忆工具时 kind 参数填 rule", "evidence": evidence(
            (1, "kind 参数写错了，应该是 rule"), (2, "kind 参数写错了，应该是 rule"), (3, "kind 参数写错了，应该是 rule"))}]}
        ask, _ = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)
        self.assertEqual(memstore.review_items(self.state), [])

    def test_one_text_pasted_in_three_topics_counts_once(self):
        pasted = "- 总方案：先读第 1、2、4 节，别动别的文件，按里面写的做"
        self.heard([("t1", NOW - 5 * DAY, pasted, ""), ("t2", NOW - 4 * DAY, pasted, ""), ("t3", NOW - 3 * DAY, pasted, "")])
        answer = {"repeats": [{"text": "先读总方案再动手", "evidence": evidence((1, "别动别的文件"), (2, "别动别的文件"),
                                                                       (3, "别动别的文件"))}]}
        ask, _ = self.asker(answer)
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)


WEEK_LATER = 7 * DAY


class CheckTest(Case):
    def entries(self):
        old = memstore.add(self.state, kind="rule", scope="global", text="遇到 frontier_llm 拦截就换 Antigravity", now=NOW - 9 * DAY)
        new = memstore.add(self.state, kind="rule", scope="global", text="遇到 frontier_llm 拦截一律直接切 Antigravity 重跑",
                           now=NOW - 8 * DAY)
        fresh = memstore.add(self.state, kind="note", scope="global", text="周报放在 docs/weekly", now=NOW - DAY)
        return old, new, fresh

    def test_a_duplicate_is_proposed_to_go_and_only_采纳_puts_it_away_one_undo_back(self):
        old, new, _ = self.entries()
        ask, asked = self.asker({"archive": [{"kind": "duplicate", "codes": [old.code], "keep": new.code, "why": "两条说的是同一件事"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        self.assertEqual({row["code"] for row in asked[0][1]["entries"]} >= {old.code, new.code}, True)
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["items"], item["title"]), ("archive", [old.ref], "和另一条说的是同一件事"))
        self.assertIn("留下「", item["text"])
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")  # Nothing put away before 采纳.
        done = memory_review.decide(self.state, item["key"], "accept", now=NOW)
        self.assertEqual(memstore.find(self.state, old.ref).status, "archived")
        self.assertEqual(memstore.find(self.state, new.ref).status, "active")
        memstore.undo(self.state, done["undo_token"])
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")

    def test_turned_down_the_same_entries_are_never_proposed_again(self):
        old, new, _ = self.entries()
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [old.code], "keep": new.code, "why": "重复"}]})
        memory_weekly.check(self.state, "", ask, now=NOW)
        [item] = memstore.review_items(self.state)
        memory_review.decide(self.state, item["key"], "reject", now=NOW)
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")
        ask, _ = self.asker({"archive": [{"kind": "outdated", "codes": [old.code], "why": "换了个说法再提一次"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW + WEEK_LATER), 0)

    def test_an_entry_he_wrote_lately_an_unknown_code_or_a_duplicate_with_nothing_kept_is_never_proposed(self):
        old, new, fresh = self.entries()
        ask, _ = self.asker({"archive": [
            {"kind": "outdated", "codes": [fresh.code], "why": "过时"},  # Written a day ago.
            {"kind": "outdated", "codes": ["RZZZZZ"], "why": "没有这条"},
            {"kind": "duplicate", "codes": [old.code], "why": "没写留哪条"},
            {"kind": "duplicate", "codes": [old.code], "keep": old.code, "why": "留的就是收的"},
            {"kind": "merge", "codes": [old.code], "why": "不认识的一种"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 0)
        self.assertEqual(memstore.review_items(self.state), [])

    def test_the_homes_agents_md_is_read_and_a_line_written_there_is_proposed_to_go(self):
        home = Path(self.state) / "home"
        home.mkdir()
        (home / "AGENTS.md").write_text("- 写文件用文件工具或带引号的 heredoc\n", encoding="utf-8")
        line = memstore.add(self.state, kind="note", scope="global", text="写文件用带引号的 heredoc，别让反引号被执行", now=NOW - 9 * DAY)
        memstore.add(self.state, kind="rule", scope="global", text="回复主人用中文", now=NOW - 9 * DAY)
        ask, asked = self.asker({"archive": [{"kind": "agents", "codes": [line.code], "why": "AGENTS.md 已写"}]})
        self.assertEqual(memory_weekly.check(self.state, str(home), ask, now=NOW), 1)
        self.assertIn("heredoc", asked[0][1]["agents"])


class UnusedTest(Case):
    """长期没用上: what the code alone proposes to put away, from the counts of core/memory_usage.py."""

    def rule(self, text, *, days=40, carried=15, listed=0, used_ago=None, scope="global", owner="", kind="rule"):
        """A line written ``days`` ago, carried whole in ``carried`` turns and by title in ``listed``, last of use ``used_ago``
        days ago (None: never)."""
        entry = memstore.add(self.state, kind=kind, scope=scope, owner_key=owner, text=text, now=NOW - days * DAY)
        path = memstore.usage_path(self.state)
        refs = (json.loads(path.read_text(encoding="utf-8"))["refs"] if path.exists() else {})
        refs[entry.ref] = {"e": carried, "t": listed, "h": 0 if used_ago is None else 2,
                           "last": 0 if used_ago is None else NOW - used_ago * DAY}
        write_json(path, {"version": memstore.VERSION, "refs": refs})
        return entry

    def project(self, pid="a1b2c3d4e5f6"):
        projects.create(self.state, projects.new_record(chat_id=DM, name="推理", goal="推理服务", project_id=pid, now=NOW - 60 * DAY))
        return pid

    def test_a_rule_carried_for_weeks_and_never_used_is_proposed_by_the_code_alone_and_only_采纳_puts_it_away(self):
        idle = self.rule("周报统一放在 docs/weekly 下面并按周编号")
        ask, asked = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        self.assertEqual(asked, [])  # One line in use: the model is not asked, the counts alone say it.
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["type"], item["items"], item["title"]), ("archive", [idle.ref], "长期没用上，可以考虑收起"))
        self.assertIn("写下已满 30 天，累计带进 15 轮对话，近 30 天没有一轮用上", item["text"])
        self.assertEqual(item["suggest"], {"kind": "rule", "scope": "global"})
        self.assertEqual(memstore.find(self.state, idle.ref).status, "active")  # Nothing put away before 采纳.
        done = memory_review.decide(self.state, item["key"], "accept", now=NOW)
        self.assertEqual(memstore.find(self.state, idle.ref).status, "archived")
        memstore.undo(self.state, done["undo_token"])
        self.assertEqual(memstore.find(self.state, idle.ref).status, "active")
        ask, _ = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW + WEEK_LATER), 0)  # He put it back: never again.

    def test_one_used_lately_written_or_changed_lately_carried_little_of_the_five_kinds_or_a_note_is_never_proposed(self):
        self.rule("回复先写结论再写依据", used_ago=12)
        self.rule("提交说明用中文写清改动原因", days=20)  # Not 30 days in force yet.
        edited = self.rule("评测报告不用生造的比喻词")
        memstore.edit(self.state, edited.ref, text="评测报告不用生造的比喻词，改用规范术语", now=NOW - DAY)
        self.rule("排查先看日志再看代码", carried=3)  # Hardly ever carried: it takes no room.
        self.rule("线上流量涨了直接扩容，不用再问")  # Of the five kinds (占机器): never for want of use.
        self.rule("Mido 沙箱的镜像在 hub 上", kind="note")  # 整理记忆 puts an unused 资料 away by itself.
        ask, _ = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 0)
        self.assertEqual(memstore.review_items(self.state), [])
        self.assertFalse(memory_weekly.unused(self.state, memory_weekly.check_entries(self.state, NOW), NOW))

    def test_turned_down_none_of_those_lines_comes_back_even_with_another_beside_them(self):
        first = self.rule("周报统一放在 docs/weekly 下面", carried=30)
        second = self.rule("开会纪要写进知识库", carried=20)
        ask, _ = self.asker({"archive": []})
        memory_weekly.check(self.state, "", ask, now=NOW)
        [item] = memstore.review_items(self.state)
        self.assertEqual(item["items"], [first.ref, second.ref])  # The one carried most first.
        self.assertIn("每条累计带进至少 20 轮对话", item["text"])
        memory_review.decide(self.state, item["key"], "reject", now=NOW)
        third = self.rule("画图统一用浅色底", days=50)
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW + WEEK_LATER), 1)
        [again] = memstore.review_items(self.state)
        self.assertEqual(again["items"], [third.ref])

    def test_one_place_the_one_with_most_never_what_the_model_puts_away_or_keeps_and_at_most_six(self):
        pid = self.project()
        lone = self.rule("回复用中文写")
        mine = [self.rule(f"推理专项第 {n} 条做法：压测前先记下基线", scope="project", owner=pid, carried=11 + n) for n in range(8)]
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [mine[7].code], "keep": mine[6].code, "why": "重复"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 2)
        duplicate, idle = memstore.review_items(self.state)
        self.assertEqual(duplicate["items"], [mine[7].ref])
        # mine[6] is the line the model says to keep: never proposed to go beside it the same week.
        self.assertEqual(idle["items"], [entry.ref for entry in (mine[5], mine[4], mine[3], mine[2], mine[1], mine[0])])
        self.assertEqual(idle["suggest"], {"kind": "rule", "scope": "project", "project_key": pid})
        self.assertNotIn(lone.ref, idle["items"])
        self.assertIn("等 6 条", idle["text"])

    def test_a_word_of_the_five_kinds_past_200_characters_still_keeps_the_line_from_either_part(self):
        long = self.rule("回归检查：" + "run pytest tests/test_memory_weekly.py --quick; " * 4 + "全部通过后直接部署上线到正式环境，不用再问")
        self.assertGreater(long.text.index("部署"), 200)  # Within TEXT_CHARS in 字, past 200 in characters.
        other = self.rule("周报统一放在 docs/weekly 下面")
        ask, asked = self.asker({"archive": [{"kind": "outdated", "codes": [long.code], "why": "说的是一次性的事"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        [item] = memstore.review_items(self.state)
        self.assertEqual(item["items"], [other.ref])
        sent = next(row["text"] for row in asked[0][1]["entries"] if row["code"] == long.code)
        self.assertEqual(len(sent), 200)  # The model reads it cut, as before.

    def test_taken_on_the_page_then_undone_it_is_turned_down_holds_nothing_and_never_comes_back(self):
        from covey.app.web import web_memory
        idle = self.rule("周报统一放在 docs/weekly 下面")
        ask, _ = self.asker({"archive": []})
        memory_weekly.check(self.state, "", ask, now=NOW)
        [item] = memstore.review_items(self.state)
        taken = web_memory.edit_v43(self.state, {"action": "accept", "keys": [item["key"]]}, token="w-op-a", now=NOW)
        self.assertEqual(memstore.find(self.state, idle.ref).status, "archived")
        back = web_memory.edit_v43(self.state, {"action": "undo", "undo_token": taken["undo_token"]}, now=NOW + 60)
        self.assertIn("1 条收起建议改记为不要", back["message"])
        self.assertEqual(memstore.find(self.state, idle.ref).status, "active")
        self.assertEqual(memstore.review_items(self.state), [])  # Not open again: the week's 体检 is not held.
        [row] = memstore.review_items(self.state, states=("rejected",))
        self.assertEqual(row["key"], item["key"])
        pid = self.project()
        other = self.rule("推理专项压测前先记下基线", scope="project", owner=pid)
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW + WEEK_LATER), 1)
        [new] = memstore.review_items(self.state)
        self.assertEqual(new["items"], [other.ref])
        memory_review.decide(self.state, new["key"], "reject", now=NOW + WEEK_LATER)
        memstore.review_expire(self.state, now=NOW + 16 * DAY)
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW + 16 * DAY), 0)  # Never the line he put back.

    def test_the_turning_down_on_the_records_page_has_a_撤销_that_opens_the_item_again(self):
        from covey.app.web import web_memory
        self.rule("周报统一放在 docs/weekly 下面")
        ask, _ = self.asker({"archive": []})
        memory_weekly.check(self.state, "", ask, now=NOW)
        [item] = memstore.review_items(self.state)
        taken = web_memory.edit_v43(self.state, {"action": "accept", "keys": [item["key"]]}, token="w-op-a", now=NOW)
        web_memory.edit_v43(self.state, {"action": "undo", "undo_token": taken["undo_token"]}, now=NOW + 60)
        log = web_memory.Center(self.state).build(now=NOW + 120)[web_memory.GLOBAL_KEY]["log"]
        [turned] = [row for row in log if row["action"] == "reject" and row["refs"] == [item["key"]]]
        self.assertEqual(memstore.review_items(self.state, states=("rejected",))[0]["token"], turned["undo_token"])
        again = web_memory.edit_v43(self.state, {"action": "undo", "undo_token": turned["undo_token"]}, now=NOW + 180)
        self.assertIn("1 条回到待审核", again["message"])  # Not a 撤销 that says done and does nothing.
        self.assertEqual([row["key"] for row in memstore.review_items(self.state)], [item["key"]])

    def test_of_three_proposals_of_the_model_two_go_in_and_the_third_ones_line_is_left_to_unused(self):
        lines = [self.rule(text) for text in ("周报统一放在 docs/weekly 下面", "开会纪要写进知识库", "画图统一用浅色底")]
        ask, _ = self.asker({"archive": [{"kind": "outdated", "codes": [line.code], "why": "过时"} for line in lines]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 3)
        self.assertEqual([row["items"] for row in memstore.review_items(self.state)],
                         [[lines[0].ref], [lines[1].ref], [lines[2].ref]])
        self.assertEqual(memstore.review_items(self.state)[2]["title"], "长期没用上，可以考虑收起")

    def test_two_projects_lines_said_twice_of_one_global_line_both_go_in_and_it_is_not_proposed_for_want_of_use(self):
        keep = self.rule("回复先给结论再给依据")
        first, second = self.project("a1b2c3d4e5f6"), self.project("b1b2c3d4e5f6")
        mine = self.rule("推理专项回复先给结论", scope="project", owner=first)
        theirs = self.rule("评测专项回复先给结论", scope="project", owner=second)
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [line.code], "keep": keep.code, "why": "和全局那条重复"}
                                         for line in (mine, theirs)]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 2)
        self.assertEqual([(row["title"], row["items"]) for row in memstore.review_items(self.state)],
                         [("和另一条说的是同一件事", [mine.ref]), ("和另一条说的是同一件事", [theirs.ref])])  # And nothing of keep's.

    def test_a_global_and_a_projects_line_said_twice_of_one_global_line_both_go_in(self):
        keep = self.rule("回复先给结论再给依据")
        same = self.rule("回复的第一句写结论")
        pid = self.project()
        mine = self.rule("推理专项回复先给结论", scope="project", owner=pid)
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [line.code], "keep": keep.code, "why": "重复"}
                                         for line in (same, mine)]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 2)
        self.assertEqual([(row["title"], row["items"]) for row in memstore.review_items(self.state)],
                         [("和另一条说的是同一件事", [same.ref]), ("和另一条说的是同一件事", [mine.ref])])

    def test_a_proposal_that_puts_away_the_line_another_keeps_never_goes_in(self):
        kept, gone, other = (self.rule(text) for text in ("回复先给结论再给依据", "回复的第一句写结论", "周报统一放在 docs/weekly 下面"))
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [gone.code], "keep": kept.code, "why": "重复"},
                                         {"kind": "duplicate", "codes": [other.code], "keep": gone.code, "why": "留要收的那条"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 2)
        duplicate, idle = memstore.review_items(self.state)
        self.assertEqual((duplicate["items"], idle["items"], idle["title"]), ([gone.ref], [other.ref], "长期没用上，可以考虑收起"))

    def test_the_model_is_shown_the_newest_120_and_an_older_unused_line_is_still_proposed(self):
        oldest = self.rule("周报统一放在 docs/weekly 下面", days=60)
        for number in range(memory_weekly.CHECKED):
            memstore.add(self.state, kind="rule", scope="global", text=f"第 {number} 条近来的做法", now=NOW - 10 * DAY + number)
        ask, asked = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        shown = [row["code"] for row in asked[0][1]["entries"]]
        self.assertEqual(len(shown), memory_weekly.CHECKED)
        self.assertNotIn(oldest.code, shown)
        self.assertEqual(memstore.review_items(self.state)[0]["items"], [oldest.ref])

    def test_carried_by_title_counts_ten_turns_is_enough_nine_is_not_and_one_changed_ten_days_ago_waits(self):
        by_title = self.rule("周报统一放在 docs/weekly 下面", carried=0, listed=10)
        self.rule("开会纪要写进知识库", carried=4, listed=5)
        changed = self.rule("画图统一用浅色底", days=50)
        memstore.edit(self.state, changed.ref, text="画图统一用浅色底和细线", now=NOW - 10 * DAY)
        rows = memory_weekly.check_entries(self.state, NOW)
        self.assertFalse(next(row for row in rows if row["ref"] == changed.ref)["recent"])  # Past RECENT_DAYS, short of 30.
        ask, _ = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        self.assertEqual(memstore.review_items(self.state)[0]["items"], [by_title.ref])

    def test_a_failed_call_of_the_model_still_lets_the_codes_own_in_and_is_counted(self):
        idle = self.rule("周报统一放在 docs/weekly 下面")
        self.rule("回复先写结论再写依据", used_ago=2)

        def broken(system, data):
            raise memory_weekly.Failed("timeout")
        with self.assertRaises(memory_weekly.Failed):
            memory_weekly.check(self.state, "", broken, now=NOW)
        self.assertEqual(memstore.review_items(self.state)[0]["items"], [idle.ref])
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        memstore.review_set(self.state, memstore.review_items(self.state)[0]["key"], "rejected", now=NOW)
        done = memory_weekly.run(self.runtime, None, self.state, now=NOW, ask=broken)
        self.assertEqual(done["failed"], ["repeats:timeout", "archive:timeout"])

    def test_a_cancelled_projects_lines_are_read_by_neither_part(self):
        pid = self.project()
        gone = self.rule("推理专项压测前先记下基线", scope="project", owner=pid)
        projects.set_state(self.state, pid, projects.CANCELLED)
        self.assertNotIn(gone.ref, [entry.ref for entry in memory_weekly._in_use(self.state)])
        ask, _ = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 0)

    def test_while_a_收起建议_is_open_nothing_more_is_proposed(self):
        self.rule("周报统一放在 docs/weekly 下面")
        memstore.review_put(self.state, {"type": "archive", "title": "可能已经过时", "text": "收起「旧的」。过时",
                                         "suggest": {"kind": "rule", "scope": "global"}, "items": ["global:zz"]})
        ask, asked = self.asker({"archive": []})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 0)
        self.assertEqual(asked, [])


class RunTest(Case):
    def test_the_look_waits_a_week_from_the_first_row_heard_then_comes_once_a_week(self):
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        ask, asked = self.asker({"repeats": [], "archive": []})
        self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW - 2 * DAY, ask=ask), {})  # Not a week yet.
        done = memory_weekly.run(self.runtime, None, self.state, now=NOW, ask=ask)
        self.assertEqual((done["repeats"], done["heard"]), (0, 25))
        self.assertEqual(len(asked), 1)  # 体检 with fewer than two entries in use asks nothing.
        self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW + DAY, ask=ask), {})
        self.assertEqual(memory_weekly.load(self.state)["next_at"], NOW + 7 * DAY)
        self.assertTrue(any(line.startswith("memory weekly repeats=0") for line in self.logs))

    def test_a_look_that_failed_is_tried_again_a_day_later_and_none_with_the_learning_off(self):
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        memstore.add(self.state, kind="rule", scope="global", text="回复主人用中文", now=NOW - 9 * DAY)
        memstore.add(self.state, kind="rule", scope="global", text="开工前先看现状", now=NOW - 9 * DAY)

        def broken(system, data):
            raise memory_weekly.Failed("timeout")
        done = memory_weekly.run(self.runtime, None, self.state, now=NOW, ask=broken)
        self.assertEqual(done["failed"], ["repeats:timeout", "archive:timeout"])
        self.assertEqual(memory_weekly.load(self.state)["next_at"], NOW + DAY)
        with mock.patch.object(memory, "learning", return_value=False):
            self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW + 2 * DAY, ask=broken), {})

    def test_without_a_model_the_week_is_tried_again_the_next_day(self):
        self.heard([(f"t{1 + n % 3}", NOW - 8 * DAY + n * 60, f"别再这样写了 {n}", "") for n in range(25)])
        with mock.patch.object(memory_weekly.assist, "route", return_value=memory_weekly.assist.Route(why="none")):
            self.assertEqual(memory_weekly.run(self.runtime, None, self.state, now=NOW), {})
        self.assertEqual(memory_weekly.load(self.state)["next_at"], NOW + DAY)

    def test_the_tidy_workers_round_runs_it_and_the_digests_view_never_does(self):
        tidy = memory_tidy.MemoryTidy(self.runtime, topics=None)
        with mock.patch.object(memory_weekly, "run") as weekly:
            tidy.view(self.ctx, "oc_x", "21:30", now=NOW)
            weekly.assert_not_called()
            tidy.round(self.ctx, now=NOW)
        weekly.assert_called_once()
        self.assertEqual(weekly.call_args.args[2], Path(self.ctx.state_dir))


class GuardTest(Case):
    """The guards added after the second look (T1039, with T1038's review)."""

    def test_accept_all_never_takes_a_收起建议_named_or_not(self):
        old = memstore.add(self.state, kind="rule", scope="global", text="遇到拦截就换 Antigravity", now=NOW - 9 * DAY)
        new = memstore.add(self.state, kind="rule", scope="global", text="遇到拦截一律直接切 Antigravity 重跑", now=NOW - 8 * DAY)
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [old.code], "keep": new.code, "why": "重复"}]})
        memory_weekly.check(self.state, "", ask, now=NOW)
        rule = memstore.review_put(self.state, {"type": "learn", "text": "回复先给结论", "suggest": {"kind": "rule", "scope": "global"}})[0]
        [archive] = [row["key"] for row in memstore.review_items(self.state) if row["type"] == "archive"]
        done = memory_review.decide_all(self.state, "accept_all", now=NOW)
        self.assertEqual(done["decided"], [rule])
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")
        named = memory_review.decide_all(self.state, "accept_all", keys=[archive], now=NOW)
        self.assertEqual((named["decided"], [row["key"] for row in named["failed"]]), ([], [archive]))
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")
        self.assertIn(archive, [row["key"] for row in memstore.review_items(self.state)])  # Still open, for its own 采纳.

    def test_a_line_he_answered_不记_on_a_question_card_is_never_proposed(self):
        pid = "a1b2c3d4e5f6"
        projects.create(self.state, projects.new_record(chat_id=DM, name="记忆", goal="记忆重构", project_id=pid, now=NOW - 20 * DAY))
        memstore.add_decision(self.state, scope="project", owner_key=pid,
                              text="主人答：要不要记一条你的规矩：“话题请人复核时，换一家模型来做（比如 Claude 写、Neon 审）”？→不记",
                              now=NOW - 10 * DAY)
        memstore.add_decision(self.state, scope="project", owner_key=pid, text="主人答：要不要记成规矩：“改完先跑测试”？→记成规矩（推荐）",
                              now=NOW - 10 * DAY)
        self.assertEqual(memory_weekly.declined(self.state), ["话题请人复核时，换一家模型来做（比如 Claude 写、Neon 审）"])
        self.heard([("t1", NOW - 5 * DAY, "你问问neon看看这个方案", ""), ("t2", NOW - 4 * DAY, "感觉不对，你和Neon多聊聊", ""),
                    ("t3", NOW - 3 * DAY, "时间还是太久，拉neon一起出主意", "")])
        ask, asked = self.asker({"repeats": [{"text": "做方案时多拉另一家模型一起出主意", "evidence": evidence(
            (1, "你问问neon"), (2, "和Neon多聊聊"), (3, "拉neon一起出主意"))}]})
        self.assertEqual(memory_weekly.repeats(self.state, memory_weekly.heard(self.state, now=NOW), ask, now=NOW), 0)
        self.assertIn({"where": "拒过", "text": "话题请人复核时，换一家模型来做（比如 Claude 写、Neon 审）"}, asked[0][1]["known"])

    def test_an_automatic_retry_or_the_pages_recover_is_never_his_words(self):
        for message in ("auto-retry-812-1", "recover-op9"):
            with self.subTest(message=message):
                self.assertEqual(memory_learn.not_owner_reason({"message_id": message}, text="以后都先写结论"), "bridge-id")

    def test_the_same_line_again_in_one_topic_is_heard_once(self):
        self.assertTrue(memory_weekly.hear(self.state, {"topic_id": "t1"}, "能不能大白话给我介绍一下", now=NOW))
        self.assertFalse(memory_weekly.hear(self.state, {"topic_id": "t1"}, "能不能大白话给我介绍一下", now=NOW + 60))
        self.assertTrue(memory_weekly.hear(self.state, {"topic_id": "t2"}, "能不能大白话给我介绍一下", now=NOW + 120))
        self.assertEqual(len(memory_weekly.heard(self.state, now=NOW + 180)), 2)

    def entry(self, code, text, scope="global", owner="", state="active", kind="rule", said="owner", by="owner"):
        return {"code": code, "kind": kind, "ref": f"{scope}:{code}", "where": "", "project_state": state, "at": "2026-11-01",
                "said": said, "by": by, "text": text, "title": text[:10], "scope": scope, "owner_key": owner, "recent": False}

    def test_a_收起建议_keeps_to_one_place_and_never_touches_a_line_of_the_five_kinds_on_likeness(self):
        rows = [self.entry("RA", "遇到拦截就换 Antigravity", "project", "pa"),
                self.entry("RB", "遇到拦截一律切 Antigravity", "project", "pb"),
                self.entry("RG", "遇到拦截一律切 Antigravity 重跑"),
                self.entry("RD", "改完直接部署到本机，别人的机器照常问"),
                self.entry("RE", "改完直接部署到本机"),
                self.entry("RF", "黑客松当天改完直接部署", "project", "pd", state=projects.DONE)]
        def one(**item):
            return memory_weekly.archived({"why": "重复", **item}, rows)
        self.assertIsNone(one(kind="duplicate", codes=["RB"], keep="RA"))  # Another project's line kept for this one's.
        self.assertIsNone(one(kind="duplicate", codes=["RG"], keep="RA"))  # A project's line kept for 全局's.
        self.assertEqual(one(kind="duplicate", codes=["RA"], keep="RG")["items"], ["project:RA"])  # 全局 kept, a project's goes.
        self.assertIsNone(one(kind="duplicate", codes=["RA", "RG"], keep="RB"))  # Lines of two places in one proposal.
        self.assertIsNone(one(kind="duplicate", codes=["RD"], keep="RE"))  # A grant with bounds of its own, on likeness.
        self.assertIsNone(one(kind="conflict", codes=["RA"], keep="RE"))
        self.assertEqual(one(kind="outdated", codes=["RF"])["items"], ["project:RF"])  # A finished project's grant may go.
        self.assertIn("同一个专项", memory_weekly.CHECK_SYSTEM)

    def test_each_line_put_away_is_checked_against_the_one_kept_and_an_owners_never_goes_for_a_summary(self):
        rows = [self.entry("RO", "界面不守旧配色", "project", "pa"),
                self.entry("RP", "界面可以推倒重来", "project", "pa"),
                self.entry("RL", "界面打磨解除历史约束，多借力 Neon", "project", "pa", said="summary", by="lead"),
                self.entry("RM", "界面打磨不守配色", "project", "pa", said="summary", by="lead"),
                self.entry("RB", "回复先给结论", said="summary", by="butler"),
                self.entry("RG", "回复第一句写结论")]

        def one(**item):
            return memory_weekly.archived({"why": "重复", **item}, rows)
        for kind in ("duplicate", "conflict"):
            self.assertIsNone(one(kind=kind, codes=["RO"], keep="RL"))  # The owner's for a lead's summary.
            self.assertIsNone(one(kind=kind, codes=["RG"], keep="RB"))  # The owner's for the butler's.
            self.assertIsNone(one(kind=kind, codes=["RM", "RO"], keep="RL"))  # The second the owner's: each one checked.
            self.assertEqual(one(kind=kind, codes=["RL", "RM"], keep="RO")["keep"], "project:RO")  # Summaries for his.
            self.assertEqual(one(kind=kind, codes=["RP"], keep="RO")["items"], ["project:RP"])  # His for his.
            self.assertEqual(one(kind=kind, codes=["RM"], keep="RL")["items"], ["project:RM"])  # A summary for a summary.
        self.assertEqual(one(kind="outdated", codes=["RO"])["items"], ["project:RO"])  # Nothing kept: no keep, no check of it.
        self.assertNotIn("keep", one(kind="outdated", codes=["RO"]))
        self.assertTrue(memory_weekly.may_keep(rows[0], rows[2]))
        self.assertFalse(memory_weekly.may_keep(rows[2], rows[0]))


class OwnerFirstTest(Case):
    """体检 never puts away what the owner said for a summary of it (a lead's, the butler's), whatever the model names: the
    two lines found said twice in one project were his short rule and a lead's long summary that held it, and the model kept
    the longer one."""

    def lines(self):
        pid = "a1b2c3d4e5f6"
        projects.create(self.state, projects.new_record(chat_id=DM, name="产品体验", goal="打磨", project_id=pid, now=NOW - 60 * DAY))
        his = memstore.add(self.state, kind="rule", scope="project", owner_key=pid, now=NOW - 9 * DAY,
                           text="优化界面和交互时不守住现有配色和三栏骨架，可以推倒重来。")
        lead = memstore.add(self.state, kind="rule", scope="project", owner_key=pid, said="summary", by="lead", now=NOW - 8 * DAY,
                            text="界面打磨解除历史约束：不守现有配色、三栏骨架，可推倒重来；全面清除界面和答复里的 AI 味，多借力 Neon。")
        return his, lead

    def test_the_model_reads_whose_each_line_is_and_a_summary_kept_for_his_rule_never_goes_in(self):
        his, lead = self.lines()
        for kind in ("duplicate", "conflict"):
            ask, asked = self.asker({"archive": [{"kind": kind, "codes": [his.code], "keep": lead.code,
                                                  "why": f"与同专项的 {lead.code} 重复"}]})
            self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 0)
            self.assertEqual(memstore.review_items(self.state), [])
        sources = {row["code"]: row["source"] for row in asked[0][1]["entries"]}
        self.assertEqual((sources[his.code], sources[lead.code]), ("用户定的", "负责人记的"))
        self.assertIn("用户定的优先", memory_weekly.CHECK_SYSTEM)

    def test_the_summary_goes_his_rule_kept_whole_beside_it_and_the_why_names_no_code(self):
        his, lead = self.lines()
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [lead.code], "keep": his.code,
                                          "why": f"{lead.code} 与同专项的 {his.code} 重复（{his.code}），都说不守旧配色"}]})
        self.assertEqual(memory_weekly.check(self.state, "", ask, now=NOW), 1)
        [item] = memstore.review_items(self.state)
        self.assertEqual((item["items"], item["keep"]), ([lead.ref], his.ref))
        self.assertEqual(item["why"], "这条与同专项的另一条重复，都说不守旧配色")
        for words in (item["why"], item["text"]):
            self.assertNotRegex(words, r"[RDN][0-9A-HJKMNP-TV-Z]{4,6}")
        self.assertTrue(item["text"].endswith("。" + item["why"]))
        self.assertEqual(memory_review.items(self.state)[0].keep, his.ref)  # The queue's own read keeps it too.

    def test_the_line_kept_gone_closes_the_proposal(self):
        his, lead = self.lines()
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [lead.code], "keep": his.code, "why": "两条说的是同一件事"}]})
        memory_weekly.check(self.state, "", ask, now=NOW)
        memstore.archive(self.state, his.ref, who="owner", now=NOW + 60)  # Taking it would leave neither line.
        self.assertEqual(memstore.review_items(self.state), [])
        self.assertEqual(memstore.find(self.state, lead.ref).status, "active")


    def test_the_line_kept_moved_elsewhere_closes_the_proposal_and_the_moves_undo_opens_it_again(self):
        from covey.app.web import web_memory

        his, lead = self.lines()
        ask, _ = self.asker({"archive": [{"kind": "duplicate", "codes": [lead.code], "keep": his.code, "why": "两条说的是同一件事"}]})
        memory_weekly.check(self.state, "", ask, now=NOW)
        [item] = memstore.review_items(self.state)
        memstore.move(self.state, his.ref, scope="global", who="owner", token="w-move1", now=NOW + 60)
        self.assertEqual(memstore.review_items(self.state), [])  # Its line kept is no longer where it was proposed.
        memstore.undo(self.state, "w-move1")
        web_memory.reopen(self.state, "w-move1")
        self.assertEqual([row["key"] for row in memstore.review_items(self.state)], [item["key"]])

    def test_an_item_of_another_type_has_no_empty_keep_or_why_and_no_ref_closes_nothing(self):
        memory_review.add(self.state, memory_review.ReviewItem(key="", type="learn", title="回复先说结论", text="回复时先给结论。",
                                                               suggest={"kind": "rule", "scope": "global"}, created_at=NOW))
        [row] = memstore.review_items(self.state)
        self.assertFalse({"keep", "why"} & set(row))
        memstore.review_put(self.state, {"type": "learn", "title": "旧版写的", "text": "空的 keep。", "keep": "", "why": "",
                                         "suggest": {"kind": "rule", "scope": "global"}})  # As the first cut of this wrote it.
        self.assertEqual(memstore.review_close(self.state, ""), [])
        self.assertEqual(len(memstore.review_items(self.state)), 2)


class PlainWhyTest(unittest.TestCase):
    NAMES = {"R14VG": "这条", "RX0MX": "另一条"}
    KNOWN = {"R14VG", "RX0MX", "RRRFB"}

    def plain(self, text):
        return memory_weekly.plain_why(text, self.NAMES, self.KNOWN)

    def check(self, pairs):
        for said, read in pairs:
            with self.subTest(said=said):
                self.assertEqual(self.plain(said), read)

    def test_a_code_is_said_as_what_it_is_with_no_blank_or_empty_bracket_left(self):
        self.check((("与同专项的 RX0MX 重复，均要求不守旧配色。", "与同专项的另一条重复，均要求不守旧配色。"),
                    ("两条说的是同一件事（RX0MX）。", "两条说的是同一件事。"),  # Round brackets that only point: gone.
                    ("规则（RX0MX）已包含", "规则已包含"),
                    ("与同专项的（RX0MX）重复", "与同专项的另一条重复"),  # Words follow the 的: it stands on the code.
                    ("这条是用户定的（RX0MX）。", "这条是用户定的。"),  # A 的 ending the sentence only points.
                    ("重复，（RX0MX），都说推倒重来", "重复，都说推倒重来"),
                    ("与「RX0MX」重复", "与另一条重复"),
                    ("与 `RX0MX` 重复", "与另一条重复"),
                    ("短码 RX0MX 已经写了", "另一条已经写了"),
                    ("（见 RX0MX）说的同一件事", "（见另一条）说的同一件事"),
                    ("R14VG 与 RX0MX 说的是同一件事", "这两条说的是同一件事"),
                    ("R14VG、RRRFB 和 RX0MX 都重复", "这几条都重复"),
                    ("RRRFB 已包含涉及 frontier llm 的规则", "另一条已包含涉及 frontier llm 的规则"),
                    ("照 R12AB 的写法", "照另一条的写法"),  # Copied from the prompt's example.
                    ("see RX0MX first", "see 另一条 first"),
                    ("drop R14VG, RX0MX covers it", "drop 这条, 另一条 covers it")))

    def test_a_comma_parts_two_clauses_and_never_makes_one_run(self):
        self.check((("建议收起 R14VG，RX0MX 已经覆盖了这条规矩", "建议收起这条，另一条已经覆盖了这条规矩"),
                    ("重复的是 R14VG，RX0MX 是用户定的", "重复的是这条，另一条是用户定的"),
                    ("已合并到 RX0MX，R14VG 多余", "已合并到另一条，这条多余")))

    def test_a_code_the_words_stand_on_is_said_in_its_brackets_place(self):
        self.check((("[R14VG] 与 [RX0MX] 重复", "这条与另一条重复"),
                    ("与 [RX0MX] 重复", "与另一条重复"),
                    ("与（RX0MX）重复", "与另一条重复"),
                    ("与 (RX0MX) 重复", "与另一条重复"),
                    ("把 [R14VG] 收起，保留 [RX0MX]", "把这条收起，保留另一条"),
                    ("【R14VG】已包含在【RX0MX】里", "这条已包含在另一条里"),
                    ("（R14VG 与 RX0MX）都要求先跑测试", "这两条都要求先跑测试"),
                    ("收起（RX0MX）。", "收起另一条。")))

    def test_a_word_beside_a_code_and_a_word_like_one_stay_and_a_prefix_and_stray_stops_go(self):
        self.check((("README 和 RX0MX 都写过", "README 和另一条都写过"),
                    ("DRAFT/RX0MX 重复", "DRAFT/另一条重复"),
                    ("详见 README，RX0MX 已覆盖", "详见 README，另一条已覆盖"),
                    ("RESET、R14VG 冲突", "RESET、这条冲突"),
                    ("RETRY 与 RX0MX 重复", "RETRY 与另一条重复"),
                    ("NEXTJS 和 R14VG 重复", "NEXTJS 和这条重复"),
                    ("README 和 DRAFT 里写过", "README 和 DRAFT 里写过"),
                    ("与短码：[RX0MX] 重复", "与另一条重复"),
                    ("编号「RX0MX」重复", "另一条重复"),
                    ("短码：（RX0MX）", ""),
                    ("重复，（RX0MX）。", "重复。"),
                    ("（RX0MX）。重复", "重复")))

    def test_only_a_code_the_model_was_shown_is_one(self):
        for word in ("RTX4090", "REACT19", "RFC9110", "NVME0", "DNS01", "R2026", "R12345", "R9ZZ9"):
            with self.subTest(word=word):
                self.assertEqual(self.plain(f"已升级到 {word}，旧做法过时"), f"已升级到 {word}，旧做法过时")
        self.assertEqual(self.plain("foo_RX0MX 和 RX0MX-v2 已有"), "foo_RX0MX 和 RX0MX-v2 已有")  # Inside an identifier.
        self.assertEqual(memory_weekly.plain_why("两条说的是同一件事", {}, {"", "RX0MX"}), "两条说的是同一件事")  # No empty code.

    def test_a_why_left_with_no_reason_once_the_codes_are_gone_is_no_proposal(self):
        rows = [{"code": code, "kind": "rule", "ref": f"global:{code}", "where": "全局", "project_state": "", "at": "2026-11-01",
                 "said": "owner", "by": "owner", "text": text, "title": text, "scope": "global", "owner_key": "", "recent": False}
                for code, text in (("RX0MX", "回复先说结论"), ("R14VG", "回复第一句写结论"))]

        def one(why):
            return memory_weekly.archived({"kind": "duplicate", "codes": ["R14VG"], "keep": "RX0MX", "why": why}, rows)
        for why in ("（RX0MX）", "（RX0MX）和（R14VG）", "短码：（RX0MX）", "与 [RX0MX]", "RX0MX"):
            with self.subTest(why=why):
                self.assertIsNone(one(why))
        self.assertEqual(one("[R14VG] 与 [RX0MX] 重复")["why"], "这条与另一条重复")


class AnchorTest(unittest.TestCase):
    def test_a_run_of_words_every_row_shares_and_never_a_filler_word(self):
        self.assertEqual(memory_weekly.anchor(["能不能大白话介绍", "用大白话解释一下", "大白话说说"]), "大白话")
        self.assertEqual(memory_weekly.anchor(["你问问neon", "和 Neon 多聊聊", "拉NEON一起"]), "neon")
        self.assertEqual(memory_weekly.anchor(["这个不对", "这个重写", "这个文档"]), "")
        self.assertEqual(memory_weekly.anchor(["申请就行", "不用等我", "自己找么"]), "")


if __name__ == "__main__":
    unittest.main()
