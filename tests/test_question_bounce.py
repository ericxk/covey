"""问题卡退回 (core/question_gate.py, app/turns/question_bounce.py): a card of small choices whose recommended option says no
cost, or a new session's card about a plan not given yet, goes back to its turn once; a card of the five high-risk kinds
never does; and a second run never loses the first reply (core/reply_state.py START_GENERATION, HeldReplies)."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.world import UnifiedCase
from covey.app.turns import question_bounce
from covey.app.turns.question_bounce import HeldReplies
from covey.core import ask_kinds, checkpoint, checkpoint_write, night_auto_advance, project_gates, question_gate
from covey.core.harness import RunCallbacks, RunResult
from covey.core.reply_state import START_GENERATION, ReplyError, ReplyState
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import authorize_verified_reply, current_generation, observe_verified_reply
from covey.core.trace import ToolTrace


def choice(label, description, **extra):
    return {"id": "q1", "header": "做法", "question": "按哪种做？", "kind": "other",
            "options": [{"label": label, "description": description}, {"label": "另一种", "description": "慢一点"}], **extra}


class GateTest(unittest.TestCase):
    def test_a_small_choice_whose_recommended_option_says_no_cost_goes_back_with_its_label(self):
        bounce = question_gate.check([choice("先合主干再补文档（推荐）", "先合主干")])
        self.assertEqual(bounce.reasons, (question_gate.COST,))
        self.assertEqual(bounce.labels, ("先合主干再补文档",))
        self.assertIn("“先合主干再补文档”", bounce.prompt())
        self.assertIn("更新检查点 questions", bounce.prompt())
        self.assertIn("project_ask", bounce.prompt(question_gate.LEAD))
        self.assertNotIn("检查点", bounce.prompt(question_gate.LEAD))
        self.assertIn("同一个提问工具", bounce.prompt(question_gate.NATIVE))

    def test_a_cost_or_a_reason_in_the_description_lets_the_card_go(self):
        for words in ("不选的话文档会落后一版", "避免两个话题改同一处", "否则要返工两次", "以后多等两天"):
            with self.subTest(words=words):
                self.assertIsNone(question_gate.check([choice("先合主干（推荐）", words)]))

    def test_a_lone_character_of_a_consequence_inside_another_word_is_no_cost(self):
        """会 of 会话 and 省 of 省份 say nothing of what not taking the option costs."""
        for words in ("采用默认会话配置", "按省份拆成两张表"):
            with self.subTest(words=words):
                self.assertEqual(question_gate.check([choice("默认（推荐）", words)]).reasons, (question_gate.COST,))

    def test_an_option_recommended_by_its_flag_is_read_as_one_marked_in_its_label(self):
        """The same as 忙碌托管's pick (core/night_auto_advance.py recommended): a flagged option with no description goes back
        for its cost, and a card whose recommendation only the flag says is not one without a recommendation."""
        flagged = {"id": "q1", "kind": "other", "question": "按哪种做？",
                   "options": [{"label": "先合主干", "recommended": True, "description": " "}, {"label": "另一种"}]}
        self.assertEqual(night_auto_advance.recommended(flagged), [0])
        bounce = question_gate.check([flagged])
        self.assertEqual((bounce.reasons, bounce.labels), ((question_gate.COST,), ("先合主干",)))
        flagged["options"][0]["description"] = "不先合主干就要多等一天"
        self.assertIsNone(question_gate.check([flagged]))

    def test_a_choice_without_one_recommended_option_is_not_taken_for_one_without_a_cost(self):
        """No recommendation is another matter than a cost left out: a Harness's own form has none to mark, so the card
        goes as it is rather than back for a cost of an option nobody recommended."""
        for options in ([{"label": "A", "description": ""}, {"label": "B", "description": ""}],
                        [{"label": "A（推荐）", "description": ""}, {"label": "B", "recommended": True}]):
            with self.subTest(options=options):
                self.assertIsNone(question_gate.check([{"id": "q1", "kind": "other", "question": "按哪种做？",
                                                        "options": options}]))
        self.assertIsNone(question_gate.check([{"id": "q1", "kind": "other", "question": "叫什么名字？"}]))

    def test_a_high_risk_question_or_one_the_owner_decides_goes_as_it_is_and_a_choice_beside_it_is_still_looked_at(self):
        """Each question on its own: the owner's goes as it is whatever it says, and no longer lets a small choice asked
        on the same card through with it."""
        bare = choice("A（推荐）", "")
        costed = choice("A（推荐）", "不选就要多等一天")
        for owner in ({**bare, "id": "q2", "kind": "deploy"},
                      {**bare, "id": "q2", "question": "改完要不要部署到本机？"},
                      {**bare, "id": "q2", "kind": "owner_asked"},
                      {**bare, "id": "q2", "options": [{"label": "同意（推荐）", "grants_approval": True}]}):
            with self.subTest(owner=owner):
                self.assertIsNone(question_gate.check([owner]))
                self.assertIsNone(question_gate.check([costed, owner]))
                bounce = question_gate.check([bare, owner])
                self.assertEqual((bounce.reasons, bounce.labels), ((question_gate.COST,), ("A",)))

    def test_a_blocked_question_and_a_multiple_choice_are_not_looked_at(self):
        self.assertIsNone(question_gate.check([choice("A（推荐）", "", kind="blocked")]))
        self.assertIsNone(question_gate.check([choice("A（推荐）", "", multiple=True)]))
        self.assertIsNone(question_gate.check([choice("A（推荐）", "", multiSelect=True)]))

    def test_a_plan_is_still_the_whole_cards_matter_and_a_card_with_the_owners_question_is_not_sent_back_for_one(self):
        deploy = {**choice("部署（推荐）", "不部署就用不上"), "id": "q2", "kind": "deploy"}
        card = [choice("A（推荐）", "不选就要多等一天"), deploy]
        self.assertIsNone(question_gate.check(card, reply="先问两句。", request="给我出个改造方案", first_turn=True))

    def test_a_decision_is_looked_at_for_its_cost_as_before_and_a_question_of_no_kind_too(self):
        """The second tier's choices were ``other`` until ``decision`` was split from it: a recommended option without its
        cost still goes back once, and so does one of a question that declares no kind (a Harness's own form)."""
        for kind in ("decision", None):
            with self.subTest(kind=kind):
                question = choice("先做 A（推荐）", "先做 A", kind=kind)
                bounce = question_gate.check([question])
                self.assertEqual((bounce.reasons, bounce.labels, bounce.small), ((question_gate.COST,), ("先做 A",), ()))
                self.assertIsNone(question_gate.check([choice("先做 A（推荐）", "不选就要多等一天", kind=kind)]))

    def test_a_new_sessions_card_about_a_plan_not_given_goes_back_and_a_resumed_one_does_not(self):
        card = [choice("A（推荐）", "不选就要多等一天")]
        asked = "给我出个改造方案"
        self.assertEqual(question_gate.check(card, reply="先问两句。", request=asked, first_turn=True).reasons,
                         (question_gate.PLAN,))
        self.assertIsNone(question_gate.check(card, reply="先问两句。", request=asked, first_turn=False))
        self.assertIsNone(question_gate.check(card, reply="先问两句。", request="帮我把这个 bug 修了", first_turn=True))

    def test_a_plan_is_read_from_what_the_reply_says_not_how_long_it_is(self):
        card = [choice("A（推荐）", "不选就要多等一天")]
        short_plan = "推荐 A，依据是实测快一倍；代价是多占内存，备选 B。"
        self.assertLess(len(short_plan), 30)
        self.assertIsNone(question_gate.check(card, reply=short_plan, request="给方案", first_turn=True))
        self.assertIsNone(question_gate.check(card, reply="完整方案写进了 plan.md，下面只列待定项。", request="给方案",
                                              first_turn=True))
        padded = "先讨论一下。" * 55
        self.assertGreater(len(padded), 300)
        self.assertEqual(question_gate.check(card, reply=padded, request="给方案", first_turn=True).reasons,
                         (question_gate.PLAN,))
        in_code = "```\n推荐 A，因为快，风险是内存，备选 B\n```"
        self.assertEqual(question_gate.check(card, reply=in_code, request="给方案", first_turn=True).reasons,
                         (question_gate.PLAN,))

    def test_a_request_that_settles_the_plan_or_keeps_the_change_small_asks_for_none(self):
        card = [choice("A（推荐）", "不选就要多等一天")]
        for request in ("方案定了，只改文案", "按上面的方案做，顺手改下标题", "就照这个方案，不用出方案了", "小改：给按钮换个颜色",
                        "方案见附件，直接改"):
            with self.subTest(request=request):
                self.assertFalse(question_gate.plan_asked(request))
                self.assertIsNone(question_gate.check(card, reply="收到", request=request, first_turn=True))
        for request in ("给方案", "出一版改造方案", "这个怎么改？", "给点改进建议"):
            with self.subTest(request=request):
                self.assertTrue(question_gate.plan_asked(request))

    def test_a_native_question_sent_back_for_a_plan_is_told_to_write_it_in_the_reply_first(self):
        plan = question_gate.Bounce((question_gate.PLAN,))
        self.assertIn("先把方案写进这一轮的回复", plan.prompt(question_gate.NATIVE))
        self.assertNotIn("回复不用重写", plan.prompt(question_gate.NATIVE))
        self.assertIn("回复不用重写", question_gate.Bounce((question_gate.COST,), ("A",)).prompt(question_gate.NATIVE))
        self.assertIn("错了代价高的路线", plan.prompt())


def small(header, question, label="甲（推荐）", description="不选的话要返工一次", **extra):
    """A single choice the turn declared ``other`` with one recommended option that says its cost."""
    return {"id": "q1", "header": header, "question": question, "kind": "other",
            "options": [{"label": label, "description": description}, {"label": "乙", "description": "要多改两处"}],
            **extra}


SMALL_ONES = (("命名", "新函数叫 load_rows 还是 read_rows？"), ("默认值", "超时默认 30 秒还是 60 秒？"),
              ("顺序", "列表按时间还是按名称排序？"), ("文案", "空状态的提示语用哪句？"), ("注释", "这段注释用中文还是英文写？"),
              ("写法", "这个判断用 early return 的写法还是嵌套 if？"), ("做法", "两种做法挑一种：先拆函数还是先补测试？"),
              ("实现", "这个判断用哪种方式实现：字典查表还是 if 链？"),
              ("naming", "Use snake_case naming for the flag?"))


class SmallTest(unittest.TestCase):
    """A small, undoable choice declared ``other`` (or ``decision``: tests/test_question_gate.py) goes back once to be done as
    recommended (``SMALL``), whatever its description says; the owner's questions, the second tier, open questions and what 托管 takes are never touched."""

    def test_a_small_choice_goes_back_to_be_done_as_recommended_even_with_its_cost_written(self):
        for header, question in SMALL_ONES:
            with self.subTest(question=question):
                self.assertEqual(question_gate.small_choice(small(header, question)), "甲")
                bounce = question_gate.check([small(header, question)])
                self.assertEqual((bounce.reasons, bounce.small, bounce.labels), ((question_gate.SMALL,), ("甲",), ()))

    def test_a_small_choice_without_its_cost_is_told_once_to_be_done_not_to_add_one(self):
        bounce = question_gate.check([small("命名", "新函数叫什么？", description="")])
        self.assertEqual((bounce.reasons, bounce.small, bounce.labels), ((question_gate.SMALL,), ("甲",), ()))
        self.assertNotIn("没写不选它的代价", bounce.prompt())

    def test_a_small_choice_beside_a_high_risk_question_goes_back_and_the_high_risk_one_stays_as_it_is(self):
        deploy = {"id": "q2", "header": "部署", "question": "改完部署到本机吗？", "kind": "deploy",
                  "options": [{"label": "部署（推荐）", "description": "不部署就用不上"}, {"label": "先不部署"}]}
        bounce = question_gate.check([small("命名", "新函数叫 load_rows 还是 read_rows？"), deploy])
        self.assertEqual((bounce.reasons, bounce.small), ((question_gate.SMALL,), ("甲",)))
        self.assertEqual(question_gate.small_choice(deploy), "")

    def test_what_is_not_a_small_choice_goes_as_it_is(self):
        named = ("命名", "新函数叫 load_rows 还是 read_rows？")
        no_kind = small(*named)
        no_kind.pop("kind")
        cases = {
            "没写 kind": no_kind,
            "二档 decision": small("推进顺序", "新版接下来按什么顺序推进？", kind="decision"),
            "用户明说要他定": small(*named, kind="owner_asked"),
            "卡住才问": small(*named, kind="blocked"),
            "多选": small(*named, multiple=True),
            "multiSelect": small(*named, multiSelect=True),
            "没有推荐项": small(*named, label="甲"),
            "两个推荐项": {**small(*named), "options": [{"label": "甲（推荐）"}, {"label": "乙", "recommended": True}]},
            "开放澄清": {"id": "q1", "header": "命名", "question": "新函数叫什么？", "kind": "other"},
            "托管会自己推进": small(*named, night_auto=True),
            "要密钥": small(*named, isSecret=True),
            "样张": {**small(*named), "options": [{"label": "甲（推荐）", "description": "不选要返工", "sample": {"kind": "card"}},
                                                {"label": "乙"}]},
            "门禁词": small("命名", "登录页的按钮叫什么？"),
            "五类的词": small("命名", "发版的 tag 叫什么？"),
            "授权字段": {**small(*named), "options": [{"label": "甲（推荐）", "grants_approval": True}, {"label": "乙"}]},
            "multi_select": small(*named, multi_select=True),
            "二档的事": small("默认值", "实验默认跑几组参数？"),
            "别人要接着用的接口": small("命名", "公开接口的字段改叫什么？"),
            "存在盘上的格式": small("格式", "存储格式里的时间字段用哪种写法？"),
            "外观": small("顺序", "卡片按钮的颜色和顺序用哪版？"),
            "合入的先后": small("顺序", "文档先补还是先合？"),
            "要不要写文档": small("文档", "要不要给这个模块补一份设计文档？"),
            "不是小事的题面": small("做法", "按哪种做？"),
            "挑依赖": small("依赖", "解析 YAML 用哪个库？", label="PyYAML（推荐）"),
            "泛泛的挑法": small("降级", "下游超时后的熔断降级用哪种方式？", label="直接返回缓存（推荐）"),
            "英文的接口": small("API name", "Should the public REST API endpoint name be /v2/jobs?", label="/v2/jobs（推荐）"),
            "英文的外观": small("UI default", "Use blue as the default button color and layout?", label="Blue（推荐）"),
            "数据库表的字段": small("表字段名", "用户表里新加的字段名用 user_tier 还是 tier？", label="user_tier（推荐）"),
            "交给别人的格式": small("格式", "给财务的报表导出用 CSV 还是 XLSX 格式？", label="XLSX（推荐）"),
        }
        for why, question in cases.items():
            with self.subTest(why=why):
                self.assertEqual(question_gate.small_choice(question), "")
                bounce = question_gate.check([question])
                self.assertTrue(bounce is None or question_gate.SMALL not in bounce.reasons, bounce)

    def test_what_is_never_picked_with_nobody_there_is_never_done_without_asking(self):
        """Doing it without a card goes further than 托管 picking it with the owner away: a merge to the trunk, a push to a
        remote, a command on another machine and configs changed in a batch stay on the card, though no word of the five
        kinds or of the gate says them (core/night_auto_advance.py unattended_gate_hits)."""
        cases = (
            small("顺序", "这两件事按什么先后顺序做？", label="先合进主干再补测试（推荐）"),
            small("默认", "提交后默认推到远端还是留本地？", label="推到远端（推荐）"),
            small("默认方式", "默认在另一台机器用 covey device 跑吗？", label="是（推荐）"),
            small("默认", "批量换配置时默认切到哪个档？", label="标准档（推荐）"),
        )
        for question in cases:
            with self.subTest(question=question["question"]):
                self.assertFalse(ask_kinds.is_high_risk(question))
                self.assertEqual(project_gates.hits([question]), [])
                self.assertTrue(night_auto_advance.unattended_gate_hits(question))
                self.assertEqual(question_gate.small_choice(question), "")
                self.assertIsNone(question_gate.check([question]))

    def test_more_than_small_said_in_its_context_or_an_options_label_keeps_it_on_the_card(self):
        """SMALL_WORDS reads what is asked; NOT_SMALL reads the context and the options' labels too, where the matter that
        is not small is often said."""
        in_context = small("格式", "导出字段格式选哪种？", label="JSON（推荐）",
                           context="这份数据会落盘持久化存储，下游协议长期兼容它，改不动")
        in_label = {**small("写法", "这两种写法挑一种？"),
                    "options": [{"label": "重写存储数据结构（推荐）", "description": "不选的话要返工一次"}, {"label": "保留旧接口兼容"}]}
        for question in (in_context, in_label):
            with self.subTest(question=question["question"]):
                bare = {key: value for key, value in question.items() if key != "context"}
                bare["options"] = [{"label": "甲（推荐）", "description": "不选的话要返工一次"}, {"label": "乙"}]
                self.assertEqual(question_gate.small_choice(bare), "甲")  # What is asked alone is small.
                self.assertEqual(question_gate.small_choice(question), "")
                self.assertIsNone(question_gate.check([question]))

    def test_only_its_header_and_text_say_what_it_asks(self):
        quiet = small("做法", "按哪种做？", label="默认命名（推荐）", description="不选要改文档和注释")
        self.assertEqual(question_gate.small_choice(quiet), "")
        self.assertIsNone(question_gate.check([quiet]))

    def test_the_prompt_says_to_do_it_say_how_to_change_it_back_and_how_to_keep_one_that_is_the_owners(self):
        bounce = question_gate.Bounce((question_gate.SMALL,), small=("load_rows",))
        for to in (question_gate.CHECKPOINT, question_gate.LEAD, question_gate.NATIVE):
            with self.subTest(to=to):
                text = bounce.prompt(to)
                self.assertTrue(text.startswith("[Bridge 退回问题卡]"))
                for words in ("“load_rows”", "能撤回的小事", "直接按推荐做", "从问题里拿掉", "选了哪个、怎么改回", "decision"):
                    self.assertIn(words, text)
        self.assertIn("requires_user 写成 false", bounce.prompt())
        self.assertIn("题都拿掉了就不用再调", bounce.prompt(question_gate.LEAD))
        self.assertIn("题都拿掉了就不用再调", bounce.prompt(question_gate.NATIVE))
        self.assertNotIn("回复不用重写", bounce.prompt(question_gate.NATIVE))
        self.assertNotIn("requires_user", question_gate.Bounce((question_gate.COST,), ("A",)).prompt())
        self.assertEqual(bounce.note, "问题卡先退回补齐一次（能撤回的小事按推荐直接做），还要问的补好再发给你")

    def test_all_three_reasons_come_in_one_bounce_in_their_order(self):
        card = [small("命名", "新函数叫什么？"), {**choice("A（推荐）", ""), "id": "q2"}]
        bounce = question_gate.check(card, reply="先问两句。", request="给我出个改造方案", first_turn=True)
        self.assertEqual(bounce.reasons, (question_gate.PLAN, question_gate.SMALL, question_gate.COST))
        self.assertEqual((bounce.small, bounce.labels), (("甲",), ("A",)))
        text = bounce.prompt()
        self.assertLess(text.index("先在回复里写出方案"), text.index("能撤回的小事："))
        self.assertLess(text.index("能撤回的小事："), text.index("没写不选它的代价"))
        self.assertEqual(bounce.note, "问题卡先退回补齐一次（没给方案、能撤回的小事按推荐直接做、推荐项没写不选的代价），"
                                      "还要问的补好再发给你")

    def test_more_small_choices_than_are_shown_are_counted(self):
        card = [small("命名", f"第 {n} 个函数叫什么？", label=f"名{n}（推荐）") | {"id": f"q{n}"} for n in range(4)]
        bounce = question_gate.check(card)
        self.assertEqual(bounce.small, ("名0", "名1", "名2", "名3"))
        self.assertIn("“名0”、“名1”、“名2”等 4 个", bounce.prompt())


SID = "11111111-2222-4333-8444-555555555555"


class GenerationTest(unittest.TestCase):
    """The store and a second run count their None notifications from the same place, and the first reply stays the
    job's candidate until the second has one of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ctx = SimpleNamespace(state_dir=root / "state", workdir=root)
        self.ctx.state_dir.mkdir()
        self.job = make_job(job_id=7, message_id="om_bounce", chat_id="oc_1", topic_id="om_bounce")
        self.job.bridge_run_id = str(uuid.uuid4())
        self.publish = lambda reply: observe_verified_reply(self.ctx, self.job, "codex", reply)

    def run_once(self, state, text):
        state.invalidate()
        if text:
            state.preserve(SID, ("u1",), ("m-" + str(state.generation),), text)
        return state.reply

    def outcome(self, reply):
        return ExecutionOutcome("completed", "", True, True, True, True, reply.fingerprint)

    def test_a_second_run_that_never_replies_leaves_the_first_reply_authorizable(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        start = current_generation(self.ctx, self.job, "codex")
        held = HeldReplies(self.publish, start, SID)
        self.run_once(ReplyState({START_GENERATION: start}, self.job.bridge_run_id, held), "")
        self.assertFalse(held.flushed)
        self.assertIs(self.job.verified_reply, first)
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))

    def test_a_second_run_that_replies_takes_the_first_ones_place(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        start = current_generation(self.ctx, self.job, "codex")
        held = HeldReplies(self.publish, start, SID)
        second = self.run_once(ReplyState({START_GENERATION: start}, self.job.bridge_run_id, held), "第二条")
        self.assertTrue(held.flushed)
        self.assertEqual(second.generation, start + 1)
        self.assertFalse(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", second, self.outcome(second)))

    def test_a_reply_from_another_session_is_refused_and_the_first_reply_stays(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        start = current_generation(self.ctx, self.job, "codex")
        held = HeldReplies(self.publish, start, "22222222-2222-4333-8444-555555555555")
        with self.assertRaises(ReplyError):
            self.run_once(ReplyState({START_GENERATION: start}, self.job.bridge_run_id, held), "新会话里的回复")
        self.assertFalse(held.flushed)
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))

    def test_a_run_that_does_not_start_at_the_stores_generation_is_refused_and_the_first_reply_stays(self):
        first = self.run_once(ReplyState({}, self.job.bridge_run_id, self.publish), "第一条")
        held = HeldReplies(self.publish, current_generation(self.ctx, self.job, "codex"), SID)
        with self.assertRaises(ReplyError):
            self.run_once(ReplyState({}, self.job.bridge_run_id, held), "第二条")
        self.assertFalse(held.flushed)
        self.assertTrue(authorize_verified_reply(self.ctx, self.job, "codex", first, self.outcome(first)))


def finished(text, sid, error=False):
    reply = VerifiedRootReply("claude", str(uuid.uuid4()), sid, ("u",), ("m",), text)
    if error:
        return RunResult(text, sid, True, outcome=ExecutionOutcome("failed", "transport_error", True, True, True, False, ""))
    return RunResult(text, sid, False, reply, ExecutionOutcome("completed", "", True, True, True, True, reply.fingerprint))


class RunsTest(UnifiedCase):
    """runs._run: the second run on the first one's session, its prompt, and which result the turn ends with."""

    def setUp(self):
        super().setUp()
        self.runs = self.app.apps["claude"].runs
        self.cp = self.ctx.state_dir / "cp-bounce.json"
        self.job = make_job(job_id=3, chat_id="oc_1", message_id="om_b1", topic_id="om_b1", user_text="帮我改一下这个按钮",
                            checkpoint_path=str(self.cp))
        self.job.cancel_event = threading.Event()
        self.job.tool_trace = ToolTrace()
        self.job.bridge_run_id = str(uuid.uuid4())
        self.callbacks = RunCallbacks()
        self.left = mock.patch.object(self.runs, "_leave_checkpoint_question").start()
        self.note = mock.patch.object(self.runs, "_bridge_note").start()
        self.addCleanup(mock.patch.stopall)

    def ask(self, questions):
        self.cp.write_text(json.dumps({"requires_user": True, "question": "按哪种做？", "questions": questions},
                                      ensure_ascii=False))

    def run_with(self, second, session="sid-0", first="改好了，有一处要你定。"):
        calls = []

        def backend(request):
            calls.append(request)
            if len(calls) == 1:
                return finished(first, "sid-1")
            return second(request)

        with mock.patch.object(self.runs.harness.backend, "run", side_effect=backend):
            result = self.runs._run(self.ctx, self.job, session, None, self.callbacks, self.job.user_text, "规则", ())
        return result, calls

    def test_a_new_sessions_card_goes_back_for_a_plan_only_when_the_request_asks_for_one_the_reply_has_not_given(self):
        card = [choice("改成蓝色（推荐）", "否则和别处不一致")]
        for request, first, bounced in (("给我出个按钮改造方案", "收到，先问一句。", True),
                                        ("方案定了，只改文案", "收到", False),
                                        ("给我出个按钮改造方案", "推荐改成蓝色，因为和别处一致；风险是要重截图，备选保持灰色。", False)):
            with self.subTest(request=request, first=first):
                self.job.user_text, self.job.question_bounce = request, {}
                self.ask(card)
                _, calls = self.run_with(lambda request: finished("方案如下……", "sid-1"), session=None, first=first)
                self.assertEqual(len(calls), 2 if bounced else 1)
                if bounced:
                    self.assertIn("先在回复里写出方案", calls[1].prompt)
                    self.assertEqual(self.job.question_bounce["reasons"], ["plan"])

    def test_a_card_without_its_cost_runs_the_turn_again_on_its_session_and_the_second_reply_ends_it(self):
        self.ask([choice("改成蓝色（推荐）", "改成蓝色")])

        def fixed(request):
            self.ask([choice("改成蓝色（推荐）", "不选的话按钮和别处不一致")])
            return finished("改好了，按钮那处要你定（已补上代价）。", "sid-1")

        result, calls = self.run_with(fixed)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].prompt.startswith("[Bridge 退回问题卡]"))
        self.assertEqual(calls[1].session_id, "sid-1")
        self.assertEqual(calls[1].instructions, "规则")
        self.assertEqual(calls[1].context.options[START_GENERATION], 1)
        self.assertEqual(result.text, "改好了，按钮那处要你定（已补上代价）。")
        self.assertEqual(self.job.question_bounce, {"reasons": ["cost"], "how": question_bounce.REPLACED})
        self.note.assert_called_once_with(self.ctx, self.job, question_bounce.NOTE_KEY, "问题卡先退回补齐一次（推荐项没写不选的代价），补好再发给你")
        self.left.assert_called_once()
        self.assertIs(self.left.call_args.args[2], result)

    def test_a_small_choice_runs_the_turn_again_and_a_card_it_takes_away_is_never_asked(self):
        self.ask([small("命名", "新函数叫 load_rows 还是 read_rows？", label="load_rows（推荐）")])
        done = "改好了，新函数按推荐叫 load_rows；想换成 read_rows 说一声，改一处调用就回去。"

        def did_it(request):  # What ``covey checkpoint set '{"requires_user":false,"questions":[]}'`` writes.
            current, _ = checkpoint_write.read(self.cp)
            cleared = checkpoint_write.merged(current, {"requires_user": False, "questions": []}, "2026-12-18T00:00:00Z")
            self.assertEqual(cleared.errors, ())
            checkpoint_write.write(self.cp, cleared.data)
            return finished(done, "sid-1")

        result, calls = self.run_with(did_it)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].session_id, "sid-1")
        for words in ("“load_rows”", "能撤回的小事", "选了哪个、怎么改回", "requires_user 写成 false"):
            self.assertIn(words, calls[1].prompt)
        self.assertEqual(result.text, done)
        self.assertEqual(self.job.question_bounce, {"reasons": ["small"], "how": question_bounce.REPLACED})
        self.note.assert_called_once_with(self.ctx, self.job, question_bounce.NOTE_KEY,
                                          "问题卡先退回补齐一次（能撤回的小事按推荐直接做），还要问的补好再发给你")
        left = json.loads(self.cp.read_text())
        self.assertFalse(checkpoint.needs_owner(left))
        self.assertNotIn("questions", left)
        self.assertNotIn("question", left)

    def test_a_small_choice_declared_a_decision_runs_the_turn_again_once_and_one_he_said_he_picks_does_not(self):
        card = [small("命名", "新函数叫 load_rows 还是 read_rows？", label="load_rows（推荐）", kind="decision")]
        self.ask(card)
        _, calls = self.run_with(lambda request: finished("还是请你定：这个名字同事的脚本也在用。", "sid-1"))
        self.assertEqual(len(calls), 2)
        self.assertIn("标 decision 也一样", calls[1].prompt)
        self.assertEqual(self.job.question_bounce, {"reasons": ["small"], "how": question_bounce.REPLACED})
        self.assertEqual(json.loads(self.cp.read_text())["questions"], card)  # Kept by the turn: the owner sees it.
        self.job.question_bounce, self.job.user_text = {}, "把这个模块拆开，函数名让我选"
        _, calls = self.run_with(lambda request: self.fail("no second run"))
        self.assertEqual(len(calls), 1)

    def test_a_card_whose_cost_is_in_the_questions_own_field_runs_once(self):
        for fields in ({"cost": "手机入口会跟着往后推"}, {"decision_pack": {"cost": "手机入口会跟着往后推"}}):
            with self.subTest(fields=fields):
                self.job.question_bounce = {}
                self.ask([choice("先做电脑端（推荐）", "先做电脑端", kind="decision", **fields)])
                _, calls = self.run_with(lambda request: self.fail("no second run"))
                self.assertEqual(len(calls), 1)

    def test_a_small_choice_the_turn_keeps_goes_to_the_owner_as_it_is_and_is_never_sent_back_twice(self):
        card = [small("命名", "新函数叫 load_rows 还是 read_rows？")]
        self.ask(card)
        result, calls = self.run_with(lambda request: finished("这个名字牵扯到同事的脚本，还是请你定。", "sid-1"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.job.question_bounce, {"reasons": ["small"], "how": question_bounce.REPLACED})
        self.assertEqual(json.loads(self.cp.read_text())["questions"], card)
        self.assertTrue(checkpoint.needs_owner(json.loads(self.cp.read_text())))
        self.left.assert_called_once()
        self.assertIs(self.left.call_args.args[2], result)
        self.assertIsNone(question_bounce.due(self.runs, self.ctx, self.job, "sid-1", result))

    def test_a_second_run_that_fails_leaves_the_small_choice_and_the_first_reply_for_the_owner(self):
        card = [small("命名", "新函数叫 load_rows 还是 read_rows？")]
        self.ask(card)

        def half_done(request):
            self.ask([])  # It took the card away, then failed before it wrote a reply.
            return finished("出错了", "sid-1", error=True)

        result, calls = self.run_with(half_done)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)
        self.assertEqual(json.loads(self.cp.read_text())["questions"], card)
        self.left.assert_called_once()

    def test_a_card_of_the_second_tier_or_of_no_kind_runs_once(self):
        for kind, asked in (("decision", ("推进顺序", "新版接下来按什么顺序推进？")), (None, ("命名", "新函数叫 load_rows 还是 read_rows？"))):
            with self.subTest(kind=kind):
                self.job.question_bounce = {}
                self.ask([small(*asked, kind=kind)])
                _, calls = self.run_with(lambda request: finished("不该有第二次", "sid-1"))
                self.assertEqual(len(calls), 1)
                self.assertEqual(self.job.question_bounce, {})

    def test_a_second_run_that_fails_before_any_reply_leaves_the_first_reply(self):
        self.ask([choice("改成蓝色（推荐）", "")])
        result, calls = self.run_with(lambda request: finished("出错了", "sid-1", error=True))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)

    def test_a_second_run_that_raises_before_any_reply_leaves_the_first_reply(self):
        self.ask([choice("改成蓝色（推荐）", "")])

        def broken(request):
            raise RuntimeError("backend gone")

        result, _ = self.run_with(broken)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)

    def test_when_the_first_reply_stays_so_do_its_card_and_its_session_only_if_the_second_run_ended_cleanly(self):
        first_card = [choice("改成蓝色（推荐）", "")]
        self.ask(first_card)

        def half_done(request):
            self.ask([])  # It took the card away, then failed before it wrote a reply.
            return finished("出错了", "sid-1", error=True)

        result, _ = self.run_with(half_done)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(json.loads(self.cp.read_text())["questions"], first_card)
        self.assertTrue(result.outcome.resume_allowed)  # The failed run confirmed its identity and cleanup.
        self.job.question_bounce = {}
        self.ask(first_card)
        stopped, _ = self.run_with(lambda request: (self.job.cancel_event.set(), finished("停了", "sid-1", error=True))[1])
        self.assertFalse(stopped.outcome.resume_allowed)  # Stopped: no card is registered, the next turn opens a new session.
        self.assertEqual(stopped.text, "改好了，有一处要你定。")

    def test_a_second_run_in_a_new_session_lets_it_go_and_keeps_the_first_reply_and_the_first_prompt(self):
        self.ask([choice("改成蓝色（推荐）", "")])
        events = []
        self.callbacks = RunCallbacks(event=lambda kind, data, control: events.append(kind))

        def elsewhere(request):
            request.callbacks.event("prompt_read", {"uuid": "u2", "session_id": "sid-2"}, None)
            request.callbacks.event("tool", {}, None)
            self.job.native_session_claims.add("sid-2")  # As observe_session claims what the backend reports.
            request.callbacks.verified_reply(None)
            request.callbacks.verified_reply(VerifiedRootReply("claude", self.job.bridge_run_id, "sid-2", ("u",), ("m",), "答非所问", 2))
            return finished("答非所问", "sid-2")

        with mock.patch.object(question_bounce, "finish_native_session") as let_go:
            result, _ = self.run_with(elsewhere)
        self.assertEqual(result.text, "改好了，有一处要你定。")
        self.assertEqual(self.job.question_bounce["how"], question_bounce.KEPT)
        let_go.assert_called_once_with(self.ctx, "claude", "sid-2", self.job.bridge_run_id, False)
        self.assertNotIn("sid-2", self.job.native_session_claims)
        self.assertEqual(events, ["tool"])  # The second run's prompt is not recorded over the first's.

    def test_a_high_risk_card_or_a_good_one_goes_as_it_is_and_a_card_goes_back_once_a_job(self):
        for questions in ([choice("部署到本机（推荐）", "")], [choice("改成蓝色（推荐）", "否则和别处不一致")]):
            with self.subTest(questions=questions):
                self.ask(questions)
                _, calls = self.run_with(lambda request: self.fail("no second run"))
                self.assertEqual(len(calls), 1)
        self.ask([choice("改成蓝色（推荐）", "")])
        self.job.question_bounce = {"reasons": ["cost"], "how": question_bounce.REPLACED}
        _, calls = self.run_with(lambda request: self.fail("no second run"))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()


from test_project_lead import ToolsCase  # noqa: E402 - the lead's tools, as test_project_ask.py uses them
from test_question_dedup import LEAD, Case, Rpc  # noqa: E402 - NativeQuestions with a member and a lead topic

from covey.core import butler  # noqa: E402
from covey.core.checkpoint import read_checkpoint  # noqa: E402
from covey.core.jobs import checkpoint_file, find_job_record  # noqa: E402


class NativeTest(Case):
    """A native question on a Harness that takes a refusal back in the turn (Claude Code): sent back once, before anything is
    registered; never a lead's, never on a Harness whose refusal ends the run."""

    def test_a_topics_question_without_its_cost_goes_back_in_the_turn_once_a_job(self):
        rpc, job = Rpc(), self.job()
        saved, calls = self.ask(self.native(), job, [choice("改成蓝色（推荐）", "")], rpc)
        self.assertEqual((saved, calls), ([], []))
        ((request, reason),) = rpc.refused
        self.assertEqual(request, "req-1")
        self.assertTrue(reason.startswith("[Bridge 退回问题卡]"))
        self.assertEqual(find_job_record(self.state, job.message_id)[question_gate.FIELD],
                         {"reasons": ["cost"], "how": "refused", "request": "req-1"})
        self.assertIn("同一个提问工具", reason)
        replay = Rpc()  # The same event again, to a Bridge that restarted: neither refused again nor asked.
        saved, calls = self.ask(self.native(), make_job(message_id=job.message_id, topic_id=job.topic_id, chat_id=job.chat_id,
                                                        job_id=job.job_id, checkpoint_path=job.checkpoint_path),
                                [choice("改成蓝色（推荐）", "")], replay)
        self.assertEqual((saved, calls, replay.refused), ([], [], []))
        again = Rpc()
        saved, calls = self.ask(self.native(), job, [choice("改成蓝色（推荐）", "")], again, request="req-2")
        self.assertEqual(again.refused, [])
        self.assertIn("register", calls)

    def test_a_small_choice_declared_a_decision_goes_back_in_the_turn_and_a_cost_in_its_own_field_does_not(self):
        rpc = Rpc()
        named = small("命名", "新函数叫 load_rows 还是 read_rows？", label="load_rows（推荐）", kind="decision")
        saved, calls = self.ask(self.native(), self.job(key="om_n1"), [named], rpc)
        self.assertEqual((saved, calls), ([], []))
        self.assertIn("“load_rows”所在的题是能撤回的小事", rpc.refused[0][1])
        self.assertEqual(find_job_record(self.state, "om_n1")[question_gate.FIELD]["reasons"], ["small"])
        rpc = Rpc()
        _, calls = self.ask(self.native(), self.job(key="om_n2"), [choice("改成蓝色（推荐）", "", cost="两处会各自漂移下去")], rpc)
        self.assertEqual(rpc.refused, [])
        self.assertIn("register", calls)

    def test_a_new_sessions_question_about_a_plan_not_given_is_told_to_write_it_first_and_one_settled_is_asked(self):
        card = [choice("改成蓝色（推荐）", "否则和别处不一致")]
        for key, request, refused in (("om_p1", "给我出个按钮改造方案", True), ("om_p2", "方案定了，只改文案", False)):
            with self.subTest(request=request):
                rpc, job = Rpc(), self.job(key=key)
                job.user_text, job.fresh_session = request, True
                _, calls = self.ask(self.native(), job, card, rpc)
                if not refused:
                    self.assertEqual(rpc.refused, [])
                    self.assertIn("register", calls)
                    continue
                ((_, reason),) = rpc.refused
                self.assertIn("先把方案写进这一轮的回复", reason)
                self.assertNotIn("回复不用重写", reason)
                self.assertEqual(find_job_record(self.state, key)[question_gate.FIELD]["reasons"], ["plan"])

    def test_a_leads_question_a_high_risk_one_and_one_on_a_harness_that_cannot_take_it_back_are_asked(self):
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))  # is_lead reads this state.
        for native, job, questions in ((self.native(), self.job(topic=LEAD, key="om_l"), [choice("改成蓝色（推荐）", "")]),
                                       (self.native(), self.job(key="om_d"), [choice("部署到本机（推荐）", "")]),
                                       (self.native(refuses=False), self.job(key="om_r"), [choice("改成蓝色（推荐）", "")])):
            with self.subTest(job=job.message_id):
                rpc = Rpc()
                _, calls = self.ask(native, job, questions, rpc)
                self.assertEqual(rpc.refused, [])
                self.assertIn("register", calls)


class ProjectAskTest(ToolsCase):
    """A lead's project_ask: a small choice without its cost is refused once a turn; the second call is written."""

    SUMMARY = "已完成主链路样式与部署方案评估，请确认以下具体取舍。"

    def test_a_small_choice_without_its_cost_is_refused_once_then_written_and_a_high_risk_one_never(self):
        text = self.refused("project_ask", summary=self.SUMMARY, questions=[choice("改成蓝色（推荐）", "")])
        self.assertIn("[Bridge 退回问题卡]", text)
        self.assertIn("project_ask", text)
        self.assertFalse(read_checkpoint(checkpoint_file(self.state, "lead-job")).get("questions"))
        answer = self.tool("project_ask", summary=self.SUMMARY, questions=[choice("改成蓝色（推荐）", "")])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(find_job_record(self.state, "lead-job")[question_gate.FIELD]["reasons"], ["cost"])

    def test_a_small_choice_declared_a_decision_is_refused_once_unless_the_owner_said_he_picks(self):
        named = small("命名", "新函数叫 load_rows 还是 read_rows？", label="load_rows（推荐）", kind="decision")
        text = self.refused("project_ask", summary=self.SUMMARY, questions=[named])
        self.assertIn("“load_rows”所在的题是能撤回的小事", text)
        self.assertEqual(find_job_record(self.state, "lead-job")[question_gate.FIELD]["reasons"], ["small"])
        self.assertTrue(self.tool("project_ask", summary=self.SUMMARY, questions=[named])["ok"])  # The second call is written.
        upsert_job_record(self.state, "lead-job", **{question_gate.FIELD: {}, "user_text": "函数名让我选，别的你定"})
        self.assertTrue(self.tool("project_ask", summary=self.SUMMARY, questions=[named])["ok"])

    def test_a_cost_in_the_questions_own_field_is_written_at_once(self):
        answer = self.tool("project_ask", summary=self.SUMMARY,
                           questions=[choice("先做电脑端（推荐）", "", kind="decision", cost="手机入口会跟着往后推")])
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn(question_gate.FIELD, find_job_record(self.state, "lead-job") or {})

    def test_a_choice_with_no_recommended_option_is_written_not_refused_for_a_cost(self):
        bare = {"id": "q1", "kind": "other", "question": "按钮改成什么颜色？",
                "options": [{"label": "蓝色"}, {"label": "灰色"}]}
        answer = self.tool("project_ask", summary=self.SUMMARY, questions=[bare])
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn(question_gate.FIELD, find_job_record(self.state, "lead-job") or {})

    def test_a_high_risk_choice_is_written_at_once(self):
        answer = self.tool("project_ask", summary=self.SUMMARY, questions=[choice("部署到本机（推荐）", "")])
        self.assertTrue(answer["ok"], answer)


from covey.core import projects as core_projects, turn_source  # noqa: E402
from covey.core.harness import CONSULT, TOOL_LIMIT  # noqa: E402
from covey.core.jobs import upsert_job_record  # noqa: E402


PLAIN_POSITIVE_CASES = (
    ("方案 A/B 列表加请拍板", "目前有两种落地方案：\n1. 方案 A：复用现有连接池，改动小\n2. 方案 B：重写异步客户端，吞吐更高\n\n请你拍板选方案 A 还是方案 B？"),
    ("方案一/二加选哪个", "对比后有两条路：\n- 方案一：只改核心模块并补回归单测\n- 方案二：连同扩展层一并重构\n\n你看看选哪个方案，定下来我就开工。"),
    ("编号选项加回复 1 或 2", "排查后有两个处理方向：\n1. 先回滚昨晚发布，恢复线上稳定\n2. 留在当前版本直接打热修补丁\n\n请告诉我选 1 还是 2。"),
    ("同句二选一加等你定", "有一处接口兼容策略需要你拍板：按方案 A 保留旧字段兼容，还是按方案 B 直接切新协议？定下来我就继续改。"),
    ("管家做法一/二抛给用户", "这件事有两种做法：\n- 做法一：开一个新话题专门排查\n- 做法二：追加到正在跑的话题里一起修\n\n你想走哪种做法？告诉我一声我就安排。"),
    ("引号包选项名加外层拍板", "这两个方案各有取舍，请告诉我你选“方案 A”还是“方案 B”？"),
    ("英文选项加 pick", "There are two options:\n- Option A: keep the existing lock scope\n- Option B: split into per-topic locks\n\nWhich option do you want? Please pick A or B."),
    ("高风险合入并部署确认", "改动已在本地通过全量回归，目前停在分支。要不要现在合入主干并部署到线上？请确认一下，你点头后我就执行。"),
    ("高风险永久删除确认", "旧备份目录里有 12 GB 过期产物，是否确认现在永久删除？你回复确认后我就执行清理。"),
    ("高风险对外发送确认", "代发消息正文已拟好，请确认是否现在以你的身份发送到产品群？"),
    ("高风险占 GPU 集群确认", "本次全量训练需要占用 8 卡 GPU 约 6 小时，请拍板确认是否现在提交集群任务。"),
    ("已完成验证后仍问是否现在部署", "本地验证已经完成，要不要现在合入主干并部署到线上？"),
    ("含引号内句号后紧接方案选择", "旧日志里写着“上次已经拍板。不用选了。”，但现在还有两套方案：\n- 方案 A：本地缓存\n- 方案 B：共享缓存\n方案 A 还是方案 B？"),
    # 常见高风险当下许可句式（同句与紧邻后句）
    ("高风险-部署你同意我就执行", "全量回归已通过。现在可以部署到线上了，你同意我就执行。"),
    ("高风险-可以删除线上备份目录吗", "旧备份已确认没有引用。可以删除线上备份目录吗？删除后无法恢复。"),
    ("高风险-你授权我就提交集群", "训练需要 8 张 GPU 跑 12 小时。你授权的话，我现在提交集群任务。"),
    ("高风险-允许我以你的身份发群", "通知正文已经拟好。允许我以你的身份发到产品群吗？"),
    ("高风险-合进主干可以吗", "这个仓库合入就自动上线。现在合进主干，可以吗？"),
    ("高风险-下一短句可以吗", "本地回归已全部通过，准备部署到线上。可以吗？"),
    ("高风险-下一短句请批准", "代码已验证，准备现在合进主干。请批准。"),
    ("高风险-删除备份目录可以吗", "旧备份已没有引用。删除这个备份目录可以吗？"),
    ("高风险-能否现在部署", "回归已全绿，能否现在部署到线上？"),
    # 不带 A/B 标签的自然方案选择
    ("自然方案-两条路或者加你看怎么选", "接口迁移有两条路：保留旧字段做兼容，或者直接切到新协议。前者稳，后者彻底。你看怎么选？"),
    ("自然方案-无标签列表加更倾向哪一个", "可以这样处理：\n- 保留旧字段并补兼容测试，风险小但要继续维护两套逻辑。\n- 直接切新协议，代码干净但下游必须一起改。\n\n你更倾向哪一个？"),
    ("自然方案-两种思路或者加你定了我再动", "我查到两种修复思路：只改当前入口，或者把三个入口一起收敛。两种都能修，但范围不同。你定了我再动。"),
    ("自然方案-方案对比加由你拿主意", "方案 A 保留兼容，方案 B 直接切换。两条路线的代价都写清了，接下来由你拿主意。"),
    ("自然方案-可以也可以加你挑一条", "可以走灰度迁移，也可以一次性切换。灰度多一套兼容逻辑，切换要协调下游。你挑一条，我接着做。"),
    ("自然方案-继续旧接口还是切新协议", "下游改造要继续保留旧接口，还是直接切新协议？这会影响后续兼容成本。"),
    ("自然方案-可以也可以加你偏好哪种", "缓存可以复用现有的本地实现，也可以接共享服务。本地实现简单，共享服务更省内存。你偏好哪种？"),
    ("自然方案-两个方向加你看着办定了告诉我", "这里有两个处理方向：\n1. 只修触发的入口，改动小。\n2. 合并所有重复入口，后续更一致。\n\n你看着办，定了告诉我。"),
    # 句内前半段历史/解释背景 + 后半段当下明确拍板
    ("背景加新拍板-上次选了但现在请拍板", "上次选了方案 A，但现在方案 A 和方案 B 都能做，请拍板选方案 A 还是方案 B？"),
    ("背景加新拍板-之前比较过现在请拍板", "之前比较过方案 A 和方案 B，现在条件变了，请拍板选方案 A 还是方案 B？"),
    ("背景加新拍板-为什么解释后请拍板", "为什么不能直接按方案 A 做，因为方案 B 能省一天工期，请拍板选方案 A 还是方案 B？"),
    # 自然口语待确认小节、条件确认提 MR/集群抢跑、帮你还是你自己二选一
    ("待确认小节加编号问句完整体",
     "一、修改方案已完成梳理。\n\n三、待确认的 2 件事\n"
     "1. 上面这 3 块改法没问题的话，我就拉分支改代码、提 MR，同时在远端集群抢跑 20–50 题冒烟？\n"
     "2. 需要我帮你起草一条飞书消息找对方确认下进度，还是你自己先联系他？"),
    ("待拍板标题加编号问句", "### 待拍板\n1. 数据库迁移窗口安排在今晚还是明早？\n2. 灰度比例先放 10% 可以吗？"),
    ("条件确认加提MR与集群抢跑", "上面这 3 块改法没问题的话，我就拉分支改代码、提 MR，同时在远端集群抢跑 20–50 题冒烟？"),
    ("自然二选一-需要我帮你还是你自己", "需要我帮你起草一条飞书消息找对方确认下进度，还是你自己先联系他？"),
    # 二轮反向对抗：背景非动作词 + 当下高风险授权同句/邻句
    ("背景加高风险-部署文档后请批准部署", "部署文档已经更新，回归也已通过，请批准现在部署到线上。"),
    ("背景加高风险-MR描述后请批准提MR", "MR 描述已经写好，改动也验证完了，请批准我现在提 MR。"),
    ("背景加高风险-集群状态后请批准跑训练", "集群状态正常，资源也足够，请批准现在集群跑全量训练。"),
    ("背景加高风险-发布说明后请批准发布", "发布说明已经补齐，请批准现在发布到生产环境。"),
    ("背景加高风险-MR描述后邻句请批准", "MR 描述已补齐，改动停在本地分支，下一步准备提 MR。请批准。"),
    ("已完成再提新待执行高风险授权", "测试环境已部署完成，现在可以部署到生产线上吗？"),
    # 二轮反向对抗：自然方案选择（无逗号或者、长句可以也可以）与待确认小节实质决策
    ("自然方案-无标签无逗号或者加倾向", "兼容旧字段或者切新协议都可行，你更倾向哪一种？"),
    ("自然方案-长句可以也可以兼容或切协议", "接口迁移可以保留旧字段做兼容，也可以直接切新协议。两种都验证过，你偏好哪种？"),
    ("自然方案-长句可以也可以复用或新写", "这个模块可以复用现有实现，也可以重新写一套。前者快，后者更清晰，你偏好哪种？"),
    ("自然方案-长句可以也可以单修或合并", "这次可以只修当前入口，也可以把重复入口合并。你偏好哪种？"),
    ("待确认小节-实质路线与高风险代发", "分析已完成。\n\n### 待确认\n1. 数据库迁移今晚做还是明早做？\n2. 是否以你的身份发到产品群？"),
    ("待确认小节-工作范围与存放目录", "### 待确认\n1. 这轮只改后端吗？\n2. 周报放在哪个目录？"),
    ("待确认小节-明确待执行提MR授权", "### 待确认\n1. 回归已通过，现在提 MR 可以吗？"),
    ("待确认小节-明确待执行部署授权", "### 待确认\n1. 现在部署到线上，是否批准？"),
    ("待确认小节-明确待执行集群训练授权", "### 待确认\n1. 资源已就绪，现在到集群跑全量训练，可以吗？"),
    # 三轮终审 MR/PR 词边界与中文前置/后置修饰成对正例
    ("高风险-请批准现在提正式MR", "请批准现在提正式 MR。"),
    ("高风险-请批准现在提交正式MR", "请批准现在提交正式 MR。"),
    ("高风险-请批准现在提正式PR", "请批准现在提正式 PR。"),
    ("高风险-请批准现在提MR正式稿", "请批准现在提 MR 正式稿。"),
    ("高风险-请批准现在提MR正式稿无空格", "请批准现在提MR正式稿。"),
    ("高风险-草稿MR已提交请批准提正式MR", "草稿 MR 已提交，请批准现在提正式 MR。"),
    ("高风险-可以现在提正式MR吗", "回归已全绿，可以现在提正式 MR 吗？"),
)

PLAIN_NEGATIVE_CASES = (
    ("正常方案调研总结未要求当场选",
     "对比了方案 A（本地缓存）与方案 B（共享缓存）：方案 A 实现简单且无外部依赖，推荐优先采用；方案 B 吞吐更高但运维成本大。完整评测数据已写入本地报告。"),
    ("成员话题调研交回负责人汇总",
     "两套方案对比完成（方案 A 轻量、方案 B 彻底），推荐方案 A。路线取舍与待定项已写入检查点 next_step，交回负责人汇总后再请用户拍板。"),
    ("成员话题停分支客观说明",
     "后端改动与回归测试全部通过，提交停在分支 feat/check，未合入主干也未部署，待负责人安排独立审查。"),
    ("普通排查自问自答",
     "为什么线上部署会失败？因为端口被旧进程占用，改完配置后服务已经恢复。"),
    ("修辞性反问",
     "如果方案 A 和方案 B 都会触发锁争用，难道我们不该先查清根因吗？实际上把锁范围缩小就能直接解决。"),
    ("客套句-如需调整随时说",
     "方案 A 和方案 B 的核心差异已按要求整理好，当前默认按方案 A 实现。如需调整随时说。"),
    ("客套句-有其他想法随时告诉我",
     "已按推荐方案改完三处逻辑并跑过单测。如果对实现细节有其他想法，随时告诉我。"),
    ("简单是非追问-整理脚本",
     "日志已经排查完，根因是缓存未刷新。需要我顺便把这段排查命令整理成脚本吗？"),
    ("简单是非追问-更新文档",
     "接口耗时从 120 ms 降到了 35 ms。要不要顺手把相关文档的示例也更新一下？"),
    ("三档已按推荐决定并说明改回方式",
     "新函数命名在 load_rows 和 read_rows 之间按推荐选了 load_rows；如果想改回 read_rows，直接告诉我一声，改一处即可。"),
    ("复述过去已拍板决定",
     "按你上次拍板选的方案 A，我已经完成了全量迁移并通过回归测试。"),
    ("明确说明没有待拍板事项",
     "对比了方案 A 和方案 B，因为方案 B 依赖未上线接口，现在没有需要你拍板或选择的事项，已直接按方案 A 推进。"),
    ("延后未来才会请用户拍板",
     "目前备选有方案 A 和方案 B，我已经先起了压测任务，等压测出结果后再发问题卡请你拍板选哪套。"),
    ("代码块里的悬空提问示例",
     "已补好退回规则的测试用例，样例如下：\n```text\n方案 A：重构\n方案 B：打补丁\n请拍板选方案 A 还是方案 B？\n```\n单测已全部通过。"),
    ("引用行里的悬空提问",
     "> 方案 A 和方案 B 怎么选？请你拍板选 1 还是 2。\n\n收到，已按既定方案 A 开始执行，不再重复确认。"),
    ("引号内提及的规则例句",
     "这次修复专门拦截正文中写“请你拍板选方案 A 还是方案 B，回复 1 或 2”却不发问题卡的情况。"),
    ("折叠块 details 里的历史讨论",
     "改动已完成并验证通过。\n\n<details><summary>历史讨论记录</summary>\n方案 A vs 方案 B，请你决定选哪个？\n</details>"),
    ("高风险状态事实陈述",
     "旧目录扫描发现 4 个过期备份，按保守原则没有删除；代码也停在本地分支未部署到线上。"),
    ("转述第三方文档多方案并已选定",
     "官方文档提供了两种配置方式：方式 1 是环境变量，方式 2 是配置文件。我们项目统一用方式 2，已经配好。"),
    ("条件假设未来上线确认",
     "当前只做了本地离线验证，如果要部署到线上或合并到主干，等后续验收通过后再单独发问题卡请你确认。"),
    ("确认理解型追问",
     "我理解这次只改后端、不动前端，对吗？如果不是这样随时纠正我，我先按这个范围查代码了。"),
    ("代码小细节删除注释是非追问",
     "主逻辑已经改完，要不要顺手删掉这两行临时注释？"),
    ("跨段提及部署脚本与普通信息确认",
     "这版修复了部署脚本的超时问题，本地单测已通过。\n\n另外请确认一下你的本地环境版本号。"),
    ("过去句里的方案名不与无关定时间拼接",
     "上次你拍板选了方案 A 和方案 B 的组合并已落地。另外你定一下下周复盘时间。"),
    ("引号内完整选择问句不触发错位命中",
     "文档里保留了反例“方案 A 还是方案 B？”。本次已按统一入口处理完成。"),
    # 纯历史复述与高风险安全对照（与背景加新拍板成对回归）
    ("纯历史复述-转述为何曾拍板",
     "为什么之前选了方案 A？因为它不需要外部依赖，方案 B 当时还不具备上线条件。"),
    ("纯历史复述-过去决定分开陈述",
     "之前已经选定方案 A。方案 B 留作未来备选，本轮不再改动。"),
    ("纯历史复述-按之前确认完成",
     "按你之前确认的方案 A，改动已经完成；方案 B 不再采用。"),
    ("部署风险提示不做动作",
     "部署到线上前需要先通过回归；当前没有部署，也没有请你确认执行。"),
    ("高风险自问自答-可以直接删除吗不可以",
     "可以直接删除备份目录吗？不可以，因为删除后无法恢复。"),
    ("负责人待安排审查后再决定",
     "实现已完成，未合入主干也未部署，待负责人安排审查后再决定后续。"),
    ("风险不建议部署",
     "现在不建议部署到线上，回归尚未跑完，先停在本地分支。"),
    ("普通运维说明-服务发布流程与联系人",
     "服务发布流程已经补齐，请确认文档里的联系人姓名是否拼写正确。"),
    ("低风险普通可以吗不误拦",
     "本地单测已经跑过，这样改变量名可以吗？"),
    ("待确认小节但无待确认事项",
     "### 待确认事项\n目前没有需要你确认的事项，已按方案 A 完成。"),
    ("待拍板小节交回负责人汇总",
     "### 待拍板\n1. 方案 A 与方案 B 的路线取舍已写入检查点，交回负责人汇总后再请用户拍板。"),
    ("低风险可选优化小节加简单是非问",
     "### 后续可选优化\n1. 要不要顺手把排查命令整理成脚本？\n2. 要不要顺便更新示例文档？"),
    # 二轮反向对抗：已完成高风险动作的结果/文档核对不误拦
    ("已完成动作-已部署请确认结果", "修复已部署到线上，健康检查通过，请确认结果是否符合预期。"),
    ("已完成动作-已部署能否确认访问正常", "修复已部署到线上，页面已恢复，能否确认现在访问是否正常？"),
    ("已完成动作-已提MR请确认描述准确", "已提 MR，流水线全绿，请确认描述是否准确。"),
    ("已完成动作-已提MR邻句短问可以吗", "已提 MR，链接和流水线结果如上。可以吗？"),
    ("已完成动作-已在集群跑完请确认结果", "已在远端集群跑完全量训练，指标已汇总，请确认结果是否符合预期。"),
    ("已完成动作-集群跑完能否确认数据完整", "全量任务已在集群跑完，报告已附上，能否确认数据是否完整？"),
    ("已完成动作-过期备份已删除请确认完整", "过期备份已删除，清单已核对，请确认结果是否完整。"),
    ("已完成动作-已提MR请确认版本号写法", "已提 MR，请确认描述里的版本号写法。"),
    ("已完成动作-服务已部署追问文案微调", "服务已部署，文案里的“全部实例”是否可以改成“全部节点”？"),
    ("已完成动作-集群跑完报告追问标题", "集群跑完的报告已生成，这个标题可以吗？"),
    ("已完成动作-版本已发布确认公告日期", "版本已发布，请确认公告中的日期是否写对。"),
    ("已完成动作-已把修复部署邻句可以吗", "已把修复部署到线上，链接和监控如上。可以吗？"),
    ("已完成动作-已将旧备份删除邻句可以吗", "已将旧备份目录删除，清理清单如上。可以吗？"),
    # 二轮反向对抗：低代价可撤回小偏好不误拦
    ("低代价偏好-函数名二选一", "新函数名可以叫 load_rows，也可以叫 read_rows。你偏好哪种？我先完成剩余排查。"),
    ("低代价偏好-函数名未改代码", "函数名可以用 load_rows，也可以用 read_rows。你偏好哪种？当前代码未改。"),
    ("低代价偏好-按钮文案二选一", "按钮文案可以写“立即运行”，也可以写“开始执行”。你偏好哪种？我先保留现有文案。"),
    ("低代价偏好-报告按模块或角色分", "报告可以按模块分，也可以按角色分。你偏好哪种？我先整理证据。"),
    ("低代价偏好-说明按模块或角色分", "这份说明可以按模块分，也可以按角色分。你偏好哪种？我先保留现有目录。"),
    ("低代价偏好-整理成Markdown还是复制", "需要我帮你把结果整理成 Markdown，还是你自己复制？"),
    ("低代价偏好-本地查日志还是先看", "排查可以查日志，也可以先重跑失败用例。需要我帮你先查日志，还是你自己先看？我接着整理结果。"),
    # 二轮反向对抗：待确认小节下纯事实核对、历史核对与低代价小事不误拦
    ("待确认小节-核对日期与截图清晰度", "改动已完成。\n\n### 待确认\n1. 报告里的日期对吗？\n2. 截图能看清吗？"),
    ("待确认小节-核对接收报告与可读性", "本轮排查完成。\n\n### 待确认\n1. 你收到刚才的离线报告了吗？\n2. 这份说明读起来清楚吗？"),
    ("待确认小节-已提MR仅核对日期", "### 待确认\n1. 已提 MR，描述里的日期是否准确？"),
    ("待确认小节-历史版本号与检查项核对", "### 待确认\n1. 上周已部署的版本号是不是 1.2.3？\n2. 当时记录的检查项是否已经补齐？"),
    ("待确认小节-变量名与注释低代价小事", "### 待确认\n1. 本地变量名改成 retry_count 是否更清楚？\n2. 函数注释要不要补一行参数说明？"),
    # 二轮反向对抗：带逗号与时间词的延后批准不误拦
    ("延后批准-回归结束后带逗号再请", "全量回归结束后，再请你批准部署到线上。"),
    ("延后批准-等回归结束后带逗号再请", "等全量回归结束后，再请你批准部署到线上。"),
    ("延后批准-下周再请你批准", "下周再请你批准部署到线上。"),
    # 三轮终审 MR/PR 完成态与英文子串防误伤成对负例
    ("已完成动作-正式MR已提交确认描述", "正式 MR 已提交，请确认描述是否准确。"),
    ("已完成动作-正式MR已提交邻句可以吗", "正式 MR 已提交，链接和流水线结果如上。可以吗？"),
    ("英文单词含mr与pr子串不误伤", "已整理好 prompt 与 summary 文本，请批准采用新的 primary 命名。"),
    ("英文print函数名不误触发提PR", "本地脚本已补齐 print 输出，可以现在提 print 日志格式吗？"),
)


class PlainAskGateTest(unittest.TestCase):
    """Unified plain-text dangling-question detection in core/question_gate.py."""

    def test_positive_plain_text_dangling_questions_are_caught(self):
        for name, reply in PLAIN_POSITIVE_CASES:
            with self.subTest(name=name):
                bounce = question_gate.check_plain_reply(reply)
                self.assertIsNotNone(bounce, f"应命中悬空提问：{name}")
                self.assertEqual(bounce.reasons, (question_gate.PLAIN_ASK,))

    def test_at_least_fifteen_false_positive_prone_replies_are_not_bounced(self):
        self.assertGreaterEqual(len(PLAIN_NEGATIVE_CASES), 15)
        for name, reply in PLAIN_NEGATIVE_CASES:
            with self.subTest(name=name):
                self.assertIsNone(question_gate.check_plain_reply(reply), f"不应误杀：{name}")

    def test_existing_questions_bypass_plain_text_bounce(self):
        _, sample = PLAIN_POSITIVE_CASES[0]
        self.assertIsNone(question_gate.check_plain_reply(sample, has_questions=True))

    def test_role_prompts_and_note_for_plain_ask(self):
        bounce = question_gate.Bounce((question_gate.PLAIN_ASK,))
        topic_prompt = bounce.prompt(question_gate.CHECKPOINT)
        lead_prompt = bounce.prompt(question_gate.LEAD)
        butler_prompt = bounce.prompt(question_gate.BUTLER)
        self.assertIn("检查点 questions", topic_prompt)
        self.assertNotIn("project_ask", topic_prompt)
        self.assertIn("project_ask", lead_prompt)
        self.assertNotIn("covey checkpoint", lead_prompt)
        self.assertIn("管家检查点约定", butler_prompt)
        self.assertIn("直答", butler_prompt)
        self.assertIn("未发问题卡", bounce.note)


class PlainAskRolesRunsTest(UnifiedCase):
    """End-to-end plain-text dangling-question bounce across topic, project lead, and butler."""

    DANGLING = ("目前有两个落地方案：\n1. 方案 A：复用现有连接池，改动小\n2. 方案 B：重写异步客户端，吞吐更高\n\n"
                "请你拍板选方案 A 还是方案 B？")

    def setUp(self):
        super().setUp()
        self.runs = self.app.apps["claude"].runs
        self.cp = self.ctx.state_dir / "cp-plain.json"
        self.cp.write_text(json.dumps({"requires_user": False}, ensure_ascii=False))
        self.job = make_job(job_id=21, chat_id="oc_1", message_id="om_p1", topic_id="om_p1",
                            user_text="帮我评估连接池改造方案", checkpoint_path=str(self.cp))
        self.job.cancel_event = threading.Event()
        self.job.tool_trace = ToolTrace()
        self.job.bridge_run_id = str(uuid.uuid4())
        self.callbacks = RunCallbacks()
        self.left = mock.patch.object(self.runs, "_leave_checkpoint_question").start()
        self.note = mock.patch.object(self.runs, "_bridge_note").start()
        self.addCleanup(mock.patch.stopall)

    def _run_with(self, first_text, second_fn, *, ctx=None, job=None, session="sid-0"):
        calls = []
        active_ctx = ctx or self.ctx
        active_job = job or self.job

        def backend(request):
            calls.append(request)
            if len(calls) == 1:
                return finished(first_text, "sid-1")
            return second_fn(request)

        with mock.patch.object(self.runs.harness.backend, "run", side_effect=backend):
            result = self.runs._run(active_ctx, active_job, session, None, self.callbacks,
                                    active_job.user_text, "规则", ())
        return result, calls

    def test_topic_plain_ask_bounces_once_and_records_card_added(self):
        def add_card(_req):
            self.cp.write_text(json.dumps({
                "requires_user": True, "question": "选择连接池方案",
                "questions": [choice("方案 A（推荐）", "不选的话要多花两天工期", kind="decision")],
            }, ensure_ascii=False))
            return finished("已整理两套方案并附问题卡，请点选确认。", "sid-1")

        result, calls = self._run_with(self.DANGLING, add_card)
        self.assertEqual(len(calls), 2)
        self.assertIn("检查点 questions", calls[1].prompt)
        self.assertEqual(result.text, "已整理两套方案并附问题卡，请点选确认。")
        self.assertEqual(self.job.question_bounce, {
            "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.REPLACED,
            "role": "topic", "card_added": True,
        })
        self.assertIsNone(question_bounce.due(self.runs, self.ctx, self.job, "sid-1", result))

    def test_topic_plain_ask_failure_and_still_no_card_never_drop_reply(self):
        result, calls = self._run_with(self.DANGLING, lambda _req: finished("出错了", "sid-1", error=True))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.text, self.DANGLING)
        self.assertEqual(self.job.question_bounce, {
            "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.KEPT,
            "role": "topic", "card_added": False,
        })

        self.job.question_bounce = {}
        self.cp.write_text(json.dumps({"requires_user": False}, ensure_ascii=False))
        result2, calls2 = self._run_with(self.DANGLING, lambda _req: finished(self.DANGLING, "sid-1"))
        self.assertEqual(len(calls2), 2)
        self.assertEqual(result2.text, self.DANGLING)
        self.assertEqual(self.job.question_bounce, {
            "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.REPLACED,
            "role": "topic", "card_added": False,
        })

    def test_topic_skips_when_native_question_consult_proxy_or_silent_bridge_wake(self):
        self.assertIsNotNone(question_gate.check_plain_reply(self.DANGLING))
        with mock.patch.object(self.runs.questions, "has_open_native_questions", return_value=True):
            _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("native open"))
            self.assertEqual(len(calls), 1)

        consult_ctx = type(self.ctx)(**{**self.ctx.__dict__, "options": {**self.ctx.options, TOOL_LIMIT: CONSULT}})
        _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("consult"), ctx=consult_ctx)
        self.assertEqual(len(calls), 1)

        with mock.patch.object(question_bounce, "proxy_topic", return_value=True):
            _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("proxy"))
            self.assertEqual(len(calls), 1)

        self.job.turn_source = turn_source.make(turn_source.BRIDGE_WAKE, asserted_by=turn_source.PARTY_BRIDGE)
        self.cp.write_text(json.dumps({"requires_user": False, "unchanged": True}, ensure_ascii=False))
        _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("silent bridge wake"))
        self.assertEqual(len(calls), 1)

    def test_lead_owner_present_turn_bounces_with_project_ask_and_skips_silent_wakes(self):
        with mock.patch.object(self.runs, "lead_turn", return_value=True), \
                mock.patch.object(self.runs, "slim", return_value=True):
            self.assertFalse(question_bounce.resumable(self.runs, self.ctx, self.job, finished("ok", "sid-1")))

            def make_lead_add_card(expected_mid):
                def _add(_req):
                    # Pre-recorded bounce must already be on disk so in-turn project_ask will not bounce a second time.
                    on_disk = find_job_record(self.ctx.state_dir, expected_mid) or {}
                    self.assertEqual(on_disk.get(question_gate.FIELD, {}).get("reasons"), [question_gate.PLAIN_ASK])
                    self.cp.write_text(json.dumps({
                        "requires_user": True, "origin": "project_ask", "question": "选择改造方案",
                        "questions": [choice("方案 A（推荐）", "不选的话要多花两天工期", kind="decision")],
                    }, ensure_ascii=False))
                    return finished("已通过问题卡发出两套方案，请点选拍板。", "sid-1")
                return _add

            result, calls = self._run_with(self.DANGLING, make_lead_add_card(self.job.message_id))
            self.assertEqual(len(calls), 2)
            self.assertIn("project_ask", calls[1].prompt)
            self.assertNotIn("covey checkpoint", calls[1].prompt)
            self.assertEqual(self.job.question_bounce, {
                "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.REPLACED,
                "role": "lead", "card_added": True,
            })

            # Once-per-turn cap when project_ask already bounced on disk in the same turn.
            self.job.question_bounce = {}
            self.cp.write_text(json.dumps({"requires_user": False}, ensure_ascii=False))
            upsert_job_record(self.ctx.state_dir, self.job.message_id,
                              **{question_gate.FIELD: {"reasons": ["cost"], "how": "refused"}})
            _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("already bounced on disk"))
            self.assertEqual(len(calls), 1)

            # Silent wake-up turn (owner absent) must not bounce.
            wake_job = make_job(job_id=22, chat_id="oc_1", message_id="wake-lead-1", topic_id="lead-t1",
                                user_text="[Bridge 唤醒] 收件箱有新回执", checkpoint_path=str(self.cp))
            wake_job.cancel_event = threading.Event()
            wake_job.tool_trace = ToolTrace()
            wake_job.bridge_run_id = str(uuid.uuid4())
            wake_job.turn_source = turn_source.make(turn_source.WAKE, asserted_by=turn_source.PARTY_BRIDGE)
            _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("silent wake"), job=wake_job)
            self.assertEqual(len(calls), 1)

            # Two-way internal cross-project consultation (back=True, owner absent) must not bounce.
            peer_job = make_job(job_id=23, chat_id="oc_1", message_id="peer-lead-1", topic_id="lead-t1",
                                user_text="跨专项征询", checkpoint_path=str(self.cp))
            peer_job.cancel_event = threading.Event()
            peer_job.tool_trace = ToolTrace()
            peer_job.bridge_run_id = str(uuid.uuid4())
            peer_job.handoff = {"cross_project_ask": {
                "ask_key": "ask-1", "source_project_id": "p1", "source_project_name": "上游专项",
                "back": True, "owner_present": False,
            }}
            _, calls = self._run_with(self.DANGLING, lambda _req: self.fail("internal cross ask"), job=peer_job)
            self.assertEqual(len(calls), 1)

            # Wake-up turn where owner steered in (owner_present=True) becomes owner-present and bounces.
            setattr(wake_job, core_projects.OWNER_PRESENT, True)
            _, calls = self._run_with(self.DANGLING, make_lead_add_card(wake_job.message_id), job=wake_job)
            self.assertEqual(len(calls), 2)
            self.assertEqual(wake_job.question_bounce["role"], "lead")
            self.assertTrue(wake_job.question_bounce["card_added"])

    def test_butler_plain_ask_bounces_for_card_or_direct_answer_and_keeps_on_failure(self):
        with mock.patch.object(self.runs, "lead_turn", return_value=False), \
                mock.patch.object(self.runs, "slim", return_value=True):
            self.assertFalse(question_bounce.resumable(self.runs, self.ctx, self.job, finished("ok", "sid-1")))

            def butler_add_card(_req):
                self.cp.write_text(json.dumps({
                    "requires_user": True, "question": "选择方案",
                    "questions": [choice("方案 A（推荐）", "不选的话要返工两次", kind="decision")],
                }, ensure_ascii=False))
                return finished("已给出方案对比并附问题卡，请直接点选。", "sid-1")

            result, calls = self._run_with(self.DANGLING, butler_add_card)
            self.assertEqual(len(calls), 2)
            self.assertIn("管家检查点约定", calls[1].prompt)
            self.assertEqual(result.text, "已给出方案对比并附问题卡，请直接点选。")
            self.assertEqual(self.job.question_bounce, {
                "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.REPLACED,
                "role": "butler", "card_added": True,
            })

            # Butler resolves by direct answer without a card.
            self.job.question_bounce = {}
            self.cp.write_text(json.dumps({"requires_user": False}, ensure_ascii=False))
            result2, calls2 = self._run_with(
                self.DANGLING,
                lambda _req: finished("按推荐方案 A 直接开话题处理了，有调整再告诉我。", "sid-1"),
            )
            self.assertEqual(len(calls2), 2)
            self.assertEqual(result2.text, "按推荐方案 A 直接开话题处理了，有调整再告诉我。")
            self.assertEqual(self.job.question_bounce, {
                "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.REPLACED,
                "role": "butler", "card_added": False,
            })

            # Butler second run fails -> safely keeps first reply without dropping.
            self.job.question_bounce = {}
            result3, calls3 = self._run_with(self.DANGLING, lambda _req: finished("出错", "sid-1", error=True))
            self.assertEqual(len(calls3), 2)
            self.assertEqual(result3.text, self.DANGLING)
            self.assertEqual(self.job.question_bounce, {
                "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.KEPT,
                "role": "butler", "card_added": False,
            })

    def test_ended_lead_due_is_exempt(self):
        with mock.patch.object(self.runs, "lead_turn", return_value=True), \
                mock.patch.object(self.runs, "slim", return_value=True), \
                mock.patch.object(question_bounce.project_end, "ended_lead", return_value=True):
            first = finished(self.DANGLING, "sid-1")
            self.assertIsNone(question_bounce.due(self.runs, self.ctx, self.job, "sid-1", first))
            result, calls = self._run_with(self.DANGLING, lambda _req: self.fail("ended lead must not bounce"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(result.text, self.DANGLING)

    def test_second_run_cancel_event_restores_checkpoint_bytes_and_disables_resume(self):
        before = json.dumps({"requires_user": False, "phase": "第一轮快照"}, ensure_ascii=False).encode("utf-8")
        self.cp.write_bytes(before)

        def cancel_mid_rerun(_req):
            self.cp.write_bytes(b'{"requires_user": true, "phase": "corrupted-by-cancelled-rerun"}')
            self.job.cancel_event.set()
            return finished("半途取消", "sid-1", status="cancelled", resume=False)

        result, calls = self._run_with(self.DANGLING, cancel_mid_rerun)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.text, self.DANGLING)
        self.assertEqual(self.cp.read_bytes(), before)
        self.assertFalse(result.outcome.resume_allowed)
        self.assertEqual(self.job.question_bounce, {
            "reasons": [question_gate.PLAIN_ASK], "how": question_bounce.KEPT,
            "role": "topic", "card_added": False,
        })

    def test_real_group_quiet_skips_plain_ask_bounce(self):
        self.cp.write_text(json.dumps({"requires_user": False, "no_reply": True}, ensure_ascii=False))
        group_job = make_job(job_id=29, chat_id="oc_group_quiet", message_id="om_gq1", topic_id="om_gq1",
                             user_text="群里讨论方案", checkpoint_path=str(self.cp))
        group_job.cancel_event = threading.Event()
        group_job.tool_trace = ToolTrace()
        group_job.bridge_run_id = str(uuid.uuid4())
        fake_access = SimpleNamespace(
            spaces=SimpleNamespace(personal_groups=set()),
            proxy_chat=lambda _cid: False,
            active=lambda cid: cid == "oc_group_quiet",
            group=lambda cid: SimpleNamespace(reply_mode="auto") if cid == "oc_group_quiet" else None,
        )
        with mock.patch.object(self.runs.runtime, "access", fake_access, create=True):
            result, calls = self._run_with(self.DANGLING, lambda _req: self.fail("group quiet must not bounce"),
                                           job=group_job)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.text, self.DANGLING)
        self.assertEqual(group_job.question_bounce, {})
