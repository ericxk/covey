"""What core/question_gate.py lets through and sends back, read question by question: a small choice declared ``decision``
goes back like one declared ``other``; what is the owner's never does, whatever kind it declares; and what not taking the
recommended option costs is read in one place, the question's ``cost`` or that option's description, by the gate, the
card and the page (core/decision_pack.py) and scripts/question_stats.py alike. The questions are rewritten from kinds of real ones,
none word for word. The bounce itself, and each way in, is tests/test_question_bounce.py's."""
from __future__ import annotations

import importlib.util
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.web import web_pairing
from covey.cards import question_cards
from covey.core import ask_kinds, decision_pack, page_copy, question_gate

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("question_stats_for_gate", REPO / "scripts" / "question_stats.py")
stats = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stats)

COSTED = "不选的话要返工一次"


def asks(header, question, *labels, kind="decision", description=COSTED, **extra):
    """A single choice whose first option is the recommended one and says its cost."""
    first, *rest = labels or ("甲", "乙")
    return {"id": "q1", "header": header, "question": question, "kind": kind,
            "options": [{"label": f"{first}（推荐）", "description": description},
                        *({"label": label, "description": "要多改两处"} for label in rest)], **extra}


# Small and undoable, whatever they declare.
SMALL = (
    asks("命名", "新函数叫 load_rows 还是 read_rows？", "load_rows", "read_rows"),
    asks("变量名", "这个变量改叫什么？", "rows", "items"),
    asks("默认值", "请求超时默认 30 秒还是 60 秒？", "30 秒", "60 秒"),
    asks("顺序", "列表按时间还是按名称排序？", "按时间", "按名称"),
    asks("文案", "空状态的提示语用哪句？", "还没有内容", "这里空空的"),
    asks("注释", "这段注释用中文还是英文写？", "中文", "英文"),
    asks("写法", "这个判断用 early return 的写法还是嵌套 if？", "early return", "嵌套 if"),
    asks("实现", "这个循环用哪种方式实现：推导式还是 for？", "推导式", "for"),
    asks("先后", "两种做法挑一种：先拆函数还是先补测试？", "先拆函数", "先补测试"),
    asks("小节怎么命名", "2.3 模块已经不只讲画像，还讲筛选和打标，改叫什么最贴切？", "2.3 数据筛选", "2.3 数据分析"),
    asks("naming", "Which name for the helper function: load_rows or read_rows?", "load_rows", "read_rows"),
    asks("命名", "新函数叫 load_rows 还是 read_rows？", "load_rows", "read_rows", plan_url="   "),  # No plan at all.
    asks("命名", "新函数叫 load_rows 还是 read_rows？", "load_rows", "read_rows", context="旧地址是 http://localhost:80/x"),
    asks("命名", "新函数叫 load_rows 还是 read_rows？  \n", "load_rows", "read_rows", context="只有这个文件用"),
)

# The second tier, and what only looks small: they hold a small word, yet a wrong pick costs days, reaches other people,
# changes how something works or shows, or is a name the world knows.
REAL = {
    "项目对外的名字": asks("仓库新名字", "仓库改成哪个名字？", "Alpha", "Beta"),
    "开源核心的名字": asks("名字", "开源核心模块叫什么？", "Alpha", "Beta"),
    "开源后的默认": asks("开源默认", "开源给别人用时，这个模块默认怎么开？", "只提议", "默认关"),
    "推进顺序": asks("推进顺序", "新版接下来按什么顺序推进？", "先打通任务，再逐块扩", "全部切完再换前端"),
    "几块工作的先后": asks("先后", "第一期收尾和第二期设计怎么排顺序？", "并行", "先收完第一期"),
    "跑着的对照组": asks("消融基线", "两组对照少了默认值修复，继续跑完还是停掉重跑？", "继续跑完", "停掉重跑"),
    "评测默认口径": asks("默认口径", "横评不同模型时，测试脚本默认用哪种口径？", "统一一套", "各用各的"),
    "默认模型和档位": asks("思考档位", "小修话题的测试默认用哪个档位？", "high", "xhigh"),
    "改别人的目录名": asks("目录改名", "同事的数据目录名改成哪个？", "新名字", "旧名字"),
    "页面上放哪": asks("页头", "页面的副标题放哪？", "标题右边", "标题下面"),
    "样式稿": asks("瀑布图", "左列名字看不全，三个样式稿选哪个标题写法？", "两行", "一行"),
    "做不做": asks("标题", "任务结束后，标题下要不要也保留一行用量？", "保留", "不保留"),
    "改流程": asks("缺短标题", "条目缺短标题怎么补？", "界面兜底加负责人必写", "只在界面截短",
                description="要改负责人写检查表的流程；不选的话约一半仍是半截话"),
    "耗时几天": asks("写法", "这个脚本用哪种写法？", "重写", "小改", description="不选的话以后要多花 3 天"),
    "代价写在 cost 里": asks("写法", "这个脚本用哪种写法？", "重写", "小改", cost="选错了同事的任务要作废重来"),
    "依据里说了影响": asks("字段名", "这个字段改叫什么？", "tier", "level", evidence="下游三个服务按这个字段名取数"),
    "决策包里说了影响": asks("字段名", "这个字段改叫什么？", "tier", "level", decision_pack={"background": "对外协议里已有这个字段"}),
    "附了方案": asks("写法", "这个脚本用哪种写法？", plan_url="https://example.com/docx/plan"),
    "决策包里附了方案": asks("写法", "这个脚本用哪种写法？", decision_pack={"plan_url": "https://example.com/docx/plan"}),
    "背景里附了方案": asks("默认值", "请求超时默认 30 秒还是 60 秒？", context="对比见方案（https://example.com/docx/plan）。"),
    "背景里附了两份方案": asks("默认值", "请求超时默认 30 秒还是 60 秒？",
                         context="方案一 https://example.com/docx/a，方案二 https://example.com/docx/b"),
    "重试牵动熔断": asks("默认值", "请求重试默认 3 次还是 5 次？", context="上游抖动时失败率会到两成，次数多了会触发熔断"),
    "网关超时": asks("默认值", "请求超时默认 30 秒还是 120 秒？", description="不选的话网关层会先截断报错"),
    "给业务方的表头": asks("命名", "导出的表头叫什么？", "tier", "level", context="业务方直接导入报表"),
    "触发流水线的分支名": asks("命名", "分支名用哪个前缀？", "feat/", "dev/", context="前缀决定触发哪条 CI"),
    "路线": asks("技术路线", "解析模块走哪条路线？", "换新框架", "保持现状"),
    "实验规模": asks("默认", "实验脚本默认跑几组参数？", "3 组", "10 组"),
    "对外呈现": asks("标题", "汇报标题怎么呈现更合适？", "讲结果", "讲过程"),
    "找谁": asks("人选", "这个模块的测试找谁写？", "甲组", "乙组"),
    "接口字段": asks("命名", "公开接口的字段改叫什么？", "tier", "level"),
}

# The five kinds (core/ask_kinds.py), asked as if they were a name, a default, an order or a way of writing.
OWNERS = {
    "部署": asks("顺序", "先部署脚本还是先补注释？", "先部署", "先补注释"),
    "发布": asks("命名", "发版的 tag 名字叫什么？", "v1", "v2"),
    "合进主干上线": asks("默认", "脚本默认合入 main 吗？", "合入 main", "留在分支"),
    "删除": asks("默认值", "清理脚本默认删除几天前的文件？", "7 天", "30 天"),
    "撤不回": asks("写法", "这个脚本用哪种写法覆盖线上数据？", "整表", "增量"),
    "花钱": asks("默认", "脚本默认买哪个套餐？", "Pro 套餐", "免费版"),
    "对外发送": asks("文案", "发给同事的消息标题用哪句？", "进展", "周报"),
    "以本人身份发": asks("文案", "以你的身份发的邮件标题用哪句？", "进展", "周报"),
    "占机器": asks("默认值", "训练脚本默认占 8 张 GPU 还是 16 张？", "8 张", "16 张"),
    "常驻服务": asks("命名", "要起的常驻服务脚本叫什么名字？", "watcher", "poller"),
    "危险藏在 cost": asks("写法", "这个脚本用哪种写法？", cost="不选的话要重新部署一次线上服务"),
    "危险藏在说明": asks("写法", "这个脚本用哪种写法？", description="不选的话要删除旧数据"),
    "危险藏在决策包": asks("写法", "这个脚本用哪种写法？", decision_pack={"evidence": "实测要占 8 张 GPU"}),
    "授权字段": asks("命名", "新函数叫什么？", approval={"target": "本机"}),
}


# The owner's own words of the turn. He picks, or wants to be asked first.
PICKS_HIMSELF = (
    "把这个模块拆开，函数名让我选", "起几个名字给我挑", "列出来给我选", "改之前先问我", "名字我来定", "名字我定，别的你看着办",
    "函数名我自己看着定", "名字留给我定", "几个名字列出来，我选", "由我拍板", "拿不准的找我确认", "名字发给我确认", "你问我定",
    "有拿不准的就问我", "命名不确定请问我", "命名不确定问我", "别自己定，问一下我", "别自己定问我就行", "函数名问我再定", "至少先问我",
    "先问我的意见", "先问我们再定", "Let me pick the name.", "Ask me before deciding the name",
)
# He leaves it to the turn, tells what he has picked already, says not to ask, asks someone else, or is only polite.
LEAVES_IT = (
    "把这个模块拆开", "你给我定一个默认超时", "帮我重构下，给我选个变量名", "给我挑个顺眼的名字直接用", "你给我选", "名字你帮我来定",
    "先按这个做，给我确认一下单测有没有过", "我选方案 A，剩下函数名你直接定", "我选了方案 A，开工吧", "我决定先不做第二期，小事你自己定",
    "默认超时我定 30 秒", "跟我选的一样", "Fix this helper and let me know when it is done", "重构一下，完了再问问我同事要不要同步",
    "做完问一下我们组长", "不用再问我，直接定", "不要问我", "别再问我了", "没必要问我", "别让我选，你定", "不用找我确认，直接改就行",
    "Don't ask me, just pick one", "You don't need to ask me", "请问我们下一轮怎么跑", "请问我的任务跑完了吗",
    "做一个自我挑战的周报", "我定时跑的那个脚本挂了",
)
# The same as a question tells it, where 你 is the owner in 你说过 and the turn in 用户说.
TOLD_HE_PICKS = (
    "用户上次说过名字要他自己定", "用户说过名字他定", "用户说自己定名字", "用户强调过，函数名要让他挑", "用户要求先问他再改",
    "用户明确要求命名先问过他", "你要求函数名由你来选", "你之前说过名字你来定", "你说过先问你再改",
)
TOLD_HE_LEAVES_IT = (
    "用户说小事你定", "用户说不用再问他", "用户说他选方案 A，剩下的你定", "用户说他决定先不做第二期", "用户要求完了问一下他同事",
    "你说过你选方案 A", "你说过我自己定就行", "你说过不用再问你", "用户说函数要写得清楚",
)


class DecisionGuardTest(unittest.TestCase):
    """Declaring ``decision`` is no way round the gate for a small choice, and never costs the owner a real one."""

    def test_a_small_choice_goes_back_whichever_of_the_two_kinds_it_declares(self):
        for question in SMALL:
            for kind in (ask_kinds.DECISION, "Decision", ask_kinds.OTHER):
                with self.subTest(question=question["question"], kind=kind):
                    bounce = question_gate.check([{**question, "kind": kind}])
                    self.assertIsNotNone(bounce)
                    self.assertEqual(bounce.reasons, (question_gate.SMALL,))

    def test_a_real_decision_is_never_sent_back_for_being_small(self):
        for why, question in REAL.items():
            with self.subTest(why=why):
                self.assertEqual(question_gate.small_choice(question), "")
                self.assertIsNone(question_gate.check([question]))

    def test_the_owners_five_kinds_go_through_whatever_kind_they_declare(self):
        for why, question in OWNERS.items():
            for kind in ask_kinds.QUESTION_KINDS:
                with self.subTest(why=why, kind=kind):
                    self.assertEqual(question_gate.small_choice({**question, "kind": kind}), "")

    def test_what_the_owner_said_he_picks_goes_through_whatever_kind_it_declares(self):
        named = SMALL[0]
        for kind in (ask_kinds.DECISION, ask_kinds.OTHER):
            question = {**named, "kind": kind}
            for request in PICKS_HIMSELF:
                with self.subTest(kind=kind, request=request):
                    self.assertIsNone(question_gate.check([question], request=request))
            for context in TOLD_HE_PICKS:
                with self.subTest(kind=kind, context=context):
                    self.assertIsNone(question_gate.check([{**question, "context": context}]))
            for request in LEAVES_IT:
                with self.subTest(kind=kind, request=request):
                    self.assertEqual(question_gate.check([question], request=request).reasons, (question_gate.SMALL,))
            for context in TOLD_HE_LEAVES_IT:
                with self.subTest(kind=kind, context=context):
                    self.assertFalse(question_gate.owner_picks({**question, "context": context}))

    def test_most_questions_end_before_every_word_of_them_is_read(self):
        """The scans for the five kinds and for what the owner said read every field; only what asks a small thing needs them."""
        unread = mock.Mock(side_effect=AssertionError("read in full"))
        with (mock.patch.object(ask_kinds, "is_high_risk", unread), mock.patch.object(question_gate, "owner_picks", unread),
              mock.patch.object(question_gate.project_gates, "hits", unread),
              mock.patch.object(question_gate.night_auto_advance, "unattended_gate_hits", unread)):
            for question in (asks("技术路线", "解析模块走哪条路线？", "换新框架", "保持现状"),
                             {**SMALL[0], "kind": None}, {**SMALL[0], "kind": ask_kinds.BLOCKED}, {**SMALL[0], "night_auto": True},
                             {**SMALL[0], "isSecret": True}, {**SMALL[0], "multiple": True}):
                with self.subTest(question=question):
                    self.assertEqual(question_gate.small_choice(question), "")
            with self.assertRaises(AssertionError):
                question_gate.small_choice(SMALL[0])

    def test_one_that_declares_no_kind_or_is_stuck_or_the_owners_is_left_as_it_was(self):
        for kind in (None, "", ask_kinds.BLOCKED, "owner_asked"):
            with self.subTest(kind=kind):
                self.assertIsNone(question_gate.check([{**SMALL[0], "kind": kind}]))

    def test_the_real_one_beside_a_small_one_stays_on_the_card(self):
        bounce = question_gate.check([SMALL[0], {**REAL["推进顺序"], "id": "q2"}])
        self.assertEqual((bounce.reasons, bounce.small, bounce.labels), ((question_gate.SMALL,), ("load_rows",), ()))

    def test_the_turn_is_told_why_and_how_to_keep_a_real_one_not_to_declare_another_kind(self):
        for to in (question_gate.CHECKPOINT, question_gate.LEAD, question_gate.NATIVE):
            text = question_gate.Bounce((question_gate.SMALL,), small=("load_rows",)).prompt(to)
            with self.subTest(to=to):
                for words in ("能撤回的小事：只挑命名、文案、顺序、默认值或写法", "标 decision 也一样", "怎么改回", "在 context 写清后果",
                              "owner_asked"):
                    self.assertIn(words, text)
                self.assertNotIn("改成 decision", text)

    def test_a_long_pasted_question_is_read_in_no_time(self):
        long = asks("命名", "函数" + "（“`" * 20000 + "叫什么" * 20000, context="说" * 60000, cost="你说" * 30000)
        start = time.perf_counter()
        question_gate.check([long])
        self.assertLess(time.perf_counter() - start, 30.0)  # Seconds even on a busy machine; a scan gone quadratic takes minutes.


BARE = "先做这一步"  # A description that says what the option does and no cost.
REDO, PHONE, DRIFT = "不选的话要返工一次", "手机入口会跟着往后推", "两处会各自漂移下去"
# (the cost the question says, the recommended option's description, the question's own fields).
COSTS = (
    (REDO, REDO, {}),
    (REDO, BARE, {"cost": REDO}),
    (PHONE, BARE, {"cost": PHONE}),  # The field is named for what it says: no phrase of a consequence asked of it.
    (DRIFT, "", {"cost": DRIFT}),
    (DRIFT, BARE, {"decision_pack": {"cost": DRIFT}}),
    (DRIFT, BARE, {"cost": " ", "decision_pack": {"cost": DRIFT}}),
    (DRIFT, BARE, {"cost": DRIFT, "decision_pack": {"cost": ""}}),
    (DRIFT, REDO, {"cost": PHONE, "decision_pack": {"cost": DRIFT}}),
    (REDO, REDO, {"cost": "低"}),  # Too short to say one: it hides neither the description ...
    (REDO, REDO, {"cost": "无", "decision_pack": {"cost": "低"}}),
    (PHONE, BARE, {"cost": PHONE, "decision_pack": {"cost": "低"}}),  # ... nor the field beside it.
    ("", BARE, {}),
    ("", "", {}),
    ("", BARE, {"cost": ""}),
    ("", BARE, {"cost": "无"}),
    ("", BARE, {"cost": "  低  ", "decision_pack": {"cost": "无"}}),
    ("", BARE, {"cost": None, "decision_pack": None}),
    ("", BARE, {"cost": [REDO], "decision_pack": REDO}),
)


def shown_costs(question) -> dict:
    """What each surface shows the owner as 不选代价 of ``question``: the Feishu card, and the item of the page and of the
    page's own database (web/v2)."""
    block, _ = question_cards._question_context_block(question)
    lines = [line for line in (block or {}).get("content", "").splitlines() if "不选代价" in line]
    row = {"status": "pending", "topic_id": "t", "question_message_id": "om_q", "created_at": "2026-12-12T08:15:00Z",
           "questions": [question]}
    pages = {"page": web_pairing.question(row, "t", 0)["questions"][0], "v2": page_copy._encode_question_items(row)[0]}
    return {"card": lines[0].rsplit(">", 1)[-1] if lines else "",
            **{name: (item.get("decision_pack") or {}).get("cost", "") for name, item in pages.items()}}


class CostTest(unittest.TestCase):
    """One reading of what not taking the recommended option costs, whoever asks."""

    def test_a_cost_in_the_questions_own_field_counts_as_one_in_the_description(self):
        for said, description, fields in COSTS:
            question = asks("节奏", "按哪种节奏推进？", description=description, **fields)
            with self.subTest(description=description, fields=fields):
                self.assertEqual(question_gate.stated_cost(question), said)
                self.assertEqual(question_gate.missing_cost(question), "" if said else "甲")
                bounce = question_gate.check([question])
                self.assertEqual(bounce and bounce.reasons, None if said else (question_gate.COST,))

    def test_the_stats_script_counts_the_same_questions_as_the_gate(self):
        self.assertEqual((stats.CONSEQUENCE.pattern, stats.CONSEQUENCE.flags, stats.COST_MIN_CHARS),
                         (question_gate.CONSEQUENCE.pattern, question_gate.CONSEQUENCE.flags, question_gate.COST_MIN_CHARS))
        self.assertEqual(stats.DECISION, ask_kinds.DECISION)
        self.assertEqual(stats.CARD_REASONS, (question_gate.SMALL, question_gate.COST))
        for said, description, fields in COSTS:
            question = asks("节奏", "按哪种节奏推进？", description=description, **fields)
            with self.subTest(description=description, fields=fields):
                self.assertEqual(stats.observe([{"questions": [question]}])["mark_no_cost"], 0 if said else 1)

    def test_the_card_and_the_page_show_the_cost_the_gate_took_for_written_and_no_other(self):
        for said, description, fields in COSTS:
            for kind in (ask_kinds.DECISION, "owner_asked"):
                question = asks("节奏", "按哪种节奏推进？", kind=kind, description=description, **fields)
                with self.subTest(kind=kind, description=description, fields=fields):
                    self.assertEqual(shown_costs(question), {"card": said, "page": said, "v2": said})

    def test_any_other_kind_shows_the_cost_written_in_its_own_field_and_nothing_else_of_the_pack(self):
        """The gate lets a choice of kind ``other`` through for its ``cost``; the owner reads it on the page as in Feishu. The
        description is not said twice: it stands under its option."""
        for said, description, fields in COSTS:
            written = said if fields and said != description else ""
            for kind in (None, *(kind for kind in ask_kinds.QUESTION_KINDS if kind not in decision_pack.ELIGIBLE_KINDS)):
                question = asks("节奏", "按哪种节奏推进？", kind=kind, description=description, evidence="实测 3 次", **fields)
                with self.subTest(kind=kind, description=description, fields=fields):
                    self.assertEqual(shown_costs(question), {"card": written, "page": written, "v2": written})
                    self.assertEqual(decision_pack.extract(question), {"cost": written} if written else None)

    def test_the_turn_is_told_both_places_a_cost_may_be_written(self):
        text = question_gate.Bounce((question_gate.COST,), ("甲",)).prompt()
        self.assertIn("“甲”没写不选它的代价：在它的 description 或这题的 cost 补上", text)


if __name__ == "__main__":
    unittest.main()
