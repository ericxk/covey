"""Whether a question card goes back to the model once before the owner sees it (问题卡退回): a card that asks a small,
undoable thing the turn should have done as recommended, a card of small choices that misses something one can tell is
missing, or a new session's card that asks about a plan the owner asked for while its reply has not given one. The rules
have said all three for long (core/checkpoint.py ASK_TIERS, PLAN_TIERS); saying them a fourth time did not make them
kept, so the card is checked here and the turn told once what to fix.

- Each question is looked at on its own. One of the five high-risk kinds, one with an approval, one the owner said he
  decides (core/ask_kinds.py ``is_high_risk``, ``owner_asked``) and a ``blocked`` one go as they are, whatever their
  wording; a choice asked beside them on the same card is still looked at. Only single choices of kind ``other`` or
  ``decision`` with options are (a ``blocked`` one says what is missing, not a choice; a multiple choice may well have no
  one pick).
- ``check``: the ``Bounce`` of a card, None when it goes as it is. A recommended option is ``"recommended": true`` or the
  推荐 mark in its label (core/look.py ``is_recommended``, the same as 忙碌托管's pick).
- ``SMALL`` (``small_choice``): a single choice the turn itself declared ``other`` (the third tier: core/ask_kinds.py) or
  ``decision`` (one that declares nothing is never taken for one), with exactly one recommended option, that asks only
  about a name, a default, an order, the wording of a document or of the page, or one of a few ways of writing the same
  code (``SMALL_WORDS`` in its header or text), with none of ``NOT_SMALL`` in its header, text, context or any option's
  label, no gate word anywhere in it (core/project_gates.py ``hits``: the five kinds, secrets, quota, a sample of how a
  card looks), nothing that is never picked with nobody there (core/night_auto_advance.py ``unattended_gate_hits``: a
  merge to the trunk, a push to a remote, a command on another machine, configs changed in a batch), and not marked
  ``night_auto`` (the turn handed it to 托管, which picks for it in its hours and leaves it to the owner outside them;
  this gate does not take it over). One the owner said he picks himself, in the request or as the question tells it
  (``owner_picks``: 我来定, 先问我; not 你给我定一个, 我选方案 A nor 不用再问我), is never one, whatever its kind. Done without
  asking, it is held to more than what 托管 may pick with the owner away. The turn is told to do it as recommended, take it
  off the card and say in its reply what it picked and how to change it back.
- A small choice declared ``decision`` is held to more still (``_plainly_small``), for the turn says it costs much when
  wrong: what it asks (its header and the sentence that asks, not what is quoted or in brackets) names a part of the
  code or of a text (``LOCAL_THING``) and is not whether to do a thing at all (``WHETHER``); nothing it says anywhere,
  its options' descriptions, background, evidence and cost too, is of ``NOT_SMALL`` or ``STAKES``; and it has no plan
  attached, in ``plan_url`` or as a link in its context (core/plan_link.py). Declaring ``decision`` was how a small choice
  went round this gate; a real one sent back costs more than a small one let through, so doubt lets it go.
- ``COST``: any other such choice that says nowhere what not taking its recommended option costs. It is read in one
  place, ``stated_cost``: the question's own ``cost`` (``cost_field``: its ``decision_pack``'s, else its own, the first
  that is not too short to say one), or the recommended option's description with a phrase of a consequence
  (``described_cost``: ``CONSEQUENCE``); either counts, and the card and the page show the same (core/decision_pack.py
  ``extract``). The field needs no such phrase: it is named for what it says. A
  choice with no recommended option, or several, is another matter than a cost left out and is not sent back for one: a
  Harness's own form (an elicitation's enum) has none to mark, and which the turn would pick cannot be told from it.
- ``PLAN``: a card asked in a new session's turn (``first_turn``) when the request asks for a plan in so many words
  (``PLAN_ASKED``, not one saying the plan is settled, the change a small one or the plan attached: ``PLAN_SKIPPED``)
  while the reply gives none (``plan_given``). A plan is the whole card's matter: a card with a question that is the
  owner's goes without one, as it always did.
- ``Bounce.prompt``: what the turn is told; ``Bounce.note``: the line on the task card.

How long a reply is says nothing of whether it has a plan: a short one may say all four parts, the same sentence fifty
times says none. So the reply is read for the parts, not counted.

Callers keep it to once a turn (app/turns/runs.py for a checkpoint's card, app/questions/native_questions.py for a native
question, app/project/project_tools.py ``project_ask``) and record what they did; a card that comes back unchanged, or a
second run that fails, stops or never replies, goes to the owner as it is: a question is never dropped here. To take a
kind of question out of ``SMALL`` again, narrow ``SMALL_WORDS`` (or widen ``NOT_SMALL``; for a ``decision`` alone,
``LOCAL_THING`` and ``STAKES``): nothing is stored by it.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from covey.core import ask_kinds, night_auto_advance, project_gates
from covey.core.checkpoint import MULTIPLE_ALIASES
from covey.core.look import is_recommended, strip_recommended
from covey.core.plan_link import links, valid_plan_url
from covey.core.reply_check import DETAILS_RE, strip_code

PLAN, SMALL, COST, CONTEXT, PROVENANCE, PLAIN_ASK = "plan", "small", "cost", "context", "provenance", "plain_ask"
FIELD = "question_bounce"  # A job record's (and a job's): {"reasons": [...], "how": what came of it}.
CHECKPOINT, LEAD, NATIVE, BUTLER = "checkpoint", "lead", "native", "butler"  # How a card/reply was asked.
COST_MIN_CHARS = 6  # A description or a ``cost`` shorter than this, blanks left out, says no cost.
CONTEXT_MIN_CHARS = 15  # Effective non-whitespace chars required for a card summary or question background.
LABELS_SHOWN = 3
_STEM_TRIM = "？?。.！!：:；;，, "
# Phrases of a consequence or a reason: a description with none of them only says what the option does. Broad on purpose
# (a card that goes back for nothing costs a turn a rewrite, one that should have gone back costs the owner only a vaguer
# card), but never a lone character: 会 is in 会话 and 省 in 省份, so they let through a description that says no cost.
CONSEQUENCE = re.compile(
    r"否则|不然|不选|不做|不改|不补|不修|不动|不先|不等|不开|不加|不用|不同意|若不|若是|如果|要是|的话|一旦|代价|风险|成本"
    r"|坏处|缺点|好处|导致|容易|返工|白费|白做|浪费|麻烦|损失|丢失|丢掉|失去|错过|来不及|耽误|推迟|延后|延误|拖慢|拖到|拖延"
    r"|多等|多花|多跑|多做|多改|多一|晚一|晚两|无法|不能|没法|停在|卡在|还要|还得|只能|影响|一直|仍然|仍会|照旧|依然|避免"
    r"|防止|免得|以免|省掉|省下|省去|节省|能省|保住|会让|会导致|会多|会少|会慢|会丢|会卡|会漏|会被|会出|就会|将会|才能")
# What a question asks when it only picks among small, undoable things (core/checkpoint.py ASK_TIERS 三档): a name, a
# default, an order, the wording of a document or of the page, one of a few ways of writing the same code. Read in its
# header and its text only: its options say what each costs, which is no matter of what is asked. Words of a document or
# a place alone (文档, README, 放在哪) are not here: whether to write one, or where data goes, is more than its wording;
# nor 哪个库 (a dependency is chosen, not written). A bare choice between ways (哪种方式, 二选一, 先后) is small only beside
# a word of code written here (``CODE_CHOICE``): 熔断降级用哪种方式 picks how a service behaves, not how a line reads.
# Narrowing these lists is how a kind of question is taken out of SMALL again.
SMALL_WORDS = re.compile(
    r"命名|起名|取名|改名|重命名|叫什么|名字|名称|变量名|函数名|字段名|文件名|类名|目录名|分支名|键名"
    r"|默认|缺省|顺序|排序|排在|排第|排列"
    r"|文案|措辞|用词|字样|提示语|说明文字|标题|注释|提交说明|写法|说法|实现细节|代码组织|格式"
    r"|(?<![A-Za-z0-9_])(?:nam(?:e|es|ing)|renam(?:e|ing)|defaults?|ordering|sort\s+order|wording|docstrings?|comments?"
    r"|formatting)(?![A-Za-z0-9_])", re.IGNORECASE)
CHOICE_WORDS = re.compile(r"实现方式|哪种实现|哪种方式|哪种做法|几种做法|挑一种|选一种|二选一|三选一|先后")
CODE_CHOICE = re.compile(r"代码|函数|方法|变量|类型|循环|判断|分支语句|写法|实现|重构|单测|测试|脚本|正则|常量|参数"
                         r"|(?<![A-Za-z0-9_])(?:if|else|loop|helper|refactor|regex)(?![A-Za-z0-9_])", re.IGNORECASE)
# What makes such a question more than small, wherever it is said (its header, text, context or an option's label): the
# second tier's matters (资源规模、实验设计、耗时一天以上的路线、找谁、对外呈现, a scope, a policy, a dependency), what
# others come to build on and is hard to take back (an interface, a database's tables, a format kept on disk or handed to
# others, a migration, when work lands on the trunk: here a merge is a release), what guards people (permissions,
# security, privacy), and how a card or the page looks (the owner picks that from samples: docs/ui.md 第 12 节).
NOT_SMALL = re.compile(
    r"资源|规模|预算|实验|路线|架构|方向|选型|找谁|人选|呈现|工期|排期|里程碑|一天以上|几天|一周|长期|范围|策略|依赖|第三方"
    r"|迁移|兼容|协议|接口|数据结构|存储|持久化|数据库|表结构|数据表|(?<![列图报码发代课时日])表(?:里|中|结构|字段)"
    r"|报表|报告|财务|客户|下游|公开|撤不回|不可逆|合入|合并|合进|先合|主干|权限|安全|隐私"
    r"|外观|样子|样张|配色|颜色|布局|视觉|主题"
    r"|(?<![A-Za-z0-9_])(?:apis?|endpoints?|schemas?|databases?|db|tables?|migrat\w*|compat\w*|protocols?|interfaces?"
    r"|storage|persist\w*|public|dependenc(?:y|ies)|librar(?:y|ies)|permissions?|security|privacy|polic(?:y|ies)|scope"
    r"|architecture|milestones?|layouts?|colou?rs?|themes?|styles?|visual)(?![A-Za-z0-9_])", re.IGNORECASE)
# A ``decision`` is small only when what it asks names one of these: a part of the code, a value in it, or a part of a text.
# A product, a page, a flow or a list of work has a name, an order and a default too, and those are the owner's.
LOCAL_THING = re.compile(
    r"函数|方法名|变量|参数|字段|常量|枚举|类名|模块|文件名|目录名|分支名|键名|注释|代码|判断|循环|嵌套|正则|脚本|单测|测试"
    r"|提交说明|章节|小节|段落|标题|提示语|占位文字|按钮|列表|列名|表头|超时|重试|间隔|条数"
    r"|(?<![A-Za-z0-9_])(?:functions?|methods?|variables?|param(?:eter)?s?|constants?|flags?|helpers?|tests?|docstrings?"
    r"|comments?|headings?|timeouts?|retr(?:y|ies)|loops?|regex)(?![A-Za-z0-9_])", re.IGNORECASE)
# What makes a ``decision`` more than small besides NOT_SMALL, wherever it is said: a name others know it by, other people,
# how something works for them, a run or a measure to be done again, which model works at what effort, where a thing
# stands on a page, what other services and people take from it (a gateway, a pipeline, an export), work of days.
STAKES = re.compile(
    r"仓库|产品|品牌|开源|对外|域名|官网|同事|别人|他人|大家|全员|团队|老板|读者看到|核心改动|机制|流程|规则|口径|宗旨|提示词"
    r"|开关|关掉|关闭|开启|停掉|停用|停服|停机|中断|打断|作废|重跑|重新跑|评测|评审|消融|基线|对照|训练|并发|档位"
    r"|熔断|网关|失败率|上游|流水线|业务方|导出"
    r"|(?:用(?!户)|换|选|切|派|哪个|哪款|默认)[^，。；;？?\n]{0,6}模型|模型(?:选|切换|路由|配置)"
    r"|用户体验|交互|样式|排版|样稿|放哪|放在哪|放到哪|位置|难以回退|难回退|不好撤|难撤"
    r"|(?:[0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十几半])\s*(?:个)?\s*(?:天|周|月|人天|人日|人周|星期)|跨天|隔天|通宵"
    r"|(?<![A-Za-z0-9_])(?:brand|open[\s-]?source|repo(?:sitory)?|products?|teams?|colleagues?|benchmarks?|ci"
    r"|days?|weeks?|months?)(?![A-Za-z0-9_])", re.IGNORECASE)
_ASIDE = re.compile(r"（[^（）]{0,200}）|\([^()]{0,200}\)|“[^”]{0,200}”|「[^」]{0,200}」|『[^』]{0,200}』|《[^》]{0,200}》"
                    r"|\"[^\"\n]{0,200}\"|`[^`\n]{0,200}`")
_SENTENCE = re.compile(r"(?<=[。！!；;\n？?])")
# Whether to do a thing at all is more than what to call it or how to write it.
WHETHER = re.compile(r"要不要|需不需要|是否|能不能|可不可以|可以吗|行吗|好吗|同意吗|(?<![A-Za-z])(?:should\s+(?:we|i)|shall\s+(?:we|i))"
                     r"(?![A-Za-z])", re.IGNORECASE)
# The owner said he picks. Read one part of a sentence at a time (``_PART``), for one sentence often keeps a thing and gives
# the rest away (我选方案 A，剩下函数名你直接定); one that says not to ask him (``no``) keeps nothing.
_PART = re.compile(r"[，,。；;！!？?\n]")
_PICK = r"(?:选|挑|拍板|决定|过目|定(?![时期位义]))"
_ASK = r"问(?:过|一下|一声|问|下)?"
# 问我同事, 问我们老板 ask someone else.
_OTHERS = r"(?!们?的?(?:同事|同学|同组|朋友|老板|领导|主管|导师|组长|组里|团队|家|司))"
_END = r"(?:吧|哈|啊|哦|就行|就好|即可)?\s*$"


def _picks(he: str, *also: str) -> tuple[re.Pattern, re.Pattern]:
    """What says that he (``he``: the words for him) picks, ``also`` besides, and what says not to ask him."""
    own = r"(?:来|自己|亲自|本人|看着|要自己)"
    says = "|".join((
        rf"(?:让|等|由|找|跟|和|要|(?:交|留|发|丢|抛|拿|列|转|推)(?:出来|过来)?给)(?:一下)?{he}{own}*(?:{_PICK}|确认)(?!的)",
        rf"(?<![给帮替]){he}{own}+(?:{_PICK}|起名)(?![了过好的择出])",
        rf"(?<![给帮替]){he}(?:{_PICK}|起名){_END}",  # 名字我定; 我选方案 A and 我决定先不做 say what he has picked.
        rf"(?<!你)给{he}(?:选|挑){_END}",  # 起几个名字给我挑; 给我选个名字 asks for one picked.
        rf"请{_ASK}{he}{_END}",  # 不确定请问我; 请问我的任务跑完了吗 only asks politely.
        rf"(?:^\s*|先|就|要|再|都|得|记得|必须|务必|随时|直接|可以|(?:不确定|不清楚|不懂|拿不准|没把握|有疑问|有问题)的?)"
        rf"{_ASK}{he}{_OTHERS}",
        rf"{_ASK}{he}(?:定|就行|就好|即可|(?:之后|以后|后)?(?:再|才)(?:{_PICK}|改|动|说|做|写))", *also))
    no = (r"(?<![要用需])(?:不用|不要|不必|不需要|不许|无需|无须|用不着|没必要|(?<![特区个级分类差告])别|勿|甭)"
          r"(?:再|都|先|来|总|老|每次|事事|什么都|一直|反复|又|专门|特意|单独|逐个|一个个|直接|随时|去|事后|回头)*"
          rf"(?:问|让|等|由|找|跟|和|请|(?:交|留|发)给|{he})")
    return re.compile(says), re.compile(no)


OWNER_PICKS = _picks(r"(?<!自)我")  # In his own words, the request.
OWNER_PICKS_EN = re.compile(r"(?<![A-Za-z])(?<!n't )(?<!not )(?<!never )(?<!no need to )(?<!n't need to )(?<!n't have to )"
                            r"(?:let\s+me\s+(?:pick|choose|decide|name|confirm)"
                            r"|(?:ask|check\s+with)\s+me)(?![A-Za-z])", re.IGNORECASE)
# As a question tells it: 用户说过要他自己定, 你说过名字你来定. Who 你 is turns on whose words they are: 用户说小事你定 gives it away.
OWNER_TOLD = re.compile(r"(你|您|用户)(?:之前|上次|此前|刚才|已经|明确|特意|亲口)*(?:说|要求|点名|交代|强调|提过)([^。；;\n]{0,40})")
_HIMSELF = rf"(?<![你您我他她])(?:自己|亲自|本人)(?:来|看着)?{_PICK}(?![了过好的择出])"  # 用户说自己定, with no word for him.
OWNER_PICKS_TOLD = {"用户": _picks(r"(?:他|她|用户)", _HIMSELF), "你": _picks(r"(?:你|您)", _HIMSELF)}
# A request that asks for a plan in so many words, and one that says no plan is wanted: it is settled, the change is a
# small one, or the plan comes with the request.
PLAN_ASKED = re.compile(
    r"(?:给|出|要|写|拿|提|整理|想|做(?=个|一个|一版|一份|一套))(?:我|一下|出)?(?:个|一个|一版|一份|几个|两个|一套)?"
    r"[^，。；;？?！!\n]{0,12}?(?:方案|提案|设计稿|规划|选型)"
    r"|(?:方案|提案)(?:呢|是什么|有哪些)|什么方案|怎么做|怎么改|如何做|如何改|改进建议|给.{0,6}建议|设计一下|规划一下|出.{0,4}思路")
PLAN_SKIPPED = re.compile(
    r"方案(?:已经|已)?(?:定了|定好|敲定|拍板|确认|确定)|(?:定了|定好|拍板|确认|已定)的?方案|(?:按|照|就按|就照)(?:这个|这套|这版"
    r"|上面的?|之前的?|已定的?|定好的|附件的?|你的|我的)?方案|不用(?:出|给|写|做)?方案|方案(?:见|在)附件|附(?:上|了)方案"
    r"|只改|只修|小改|微调|顺手改|直接改|直接修")
# A plan's four parts (core/checkpoint.py PLAN_TIERS: 推荐做法、依据、代价和风险、备选), and a reply that says where the
# plan was written; a reply with PLAN_PARTS_MIN of the parts has given one, however short.
PLAN_PARTS = (re.compile(r"推荐|建议|我(?:打算|准备|倾向)|做法是"), re.compile(r"依据|因为|原因|理由|由于|根据|实测|查到"),
              re.compile(r"代价|风险|成本|副作用|缺点|坏处|取舍|影响"), re.compile(r"备选|另一种|另一个|或者|也可以|替代|退一步"))
PLAN_PARTS_MIN = 3
PLAN_ATTACHED = re.compile(r"方案(?:已经|已)?(?:写|放|整理|记)(?:在|进|到|成)|(?:完整|详细)方案(?:见|在)|方案(?:文件|文档)")


@dataclass(frozen=True)
class Bounce:
    """Why a card goes back (``PLAN``, ``SMALL``, ``COST``, ``CONTEXT``, ``PROVENANCE``, in that order), the
    recommended options without a cost (``labels``), the small choices to be done as recommended (``small``), and
    waking member topic labels (``woken``) for provenance nudges."""

    reasons: tuple[str, ...]
    labels: tuple[str, ...] = ()
    small: tuple[str, ...] = ()
    woken: tuple[str, ...] = ()

    def prompt(self, to: str = CHECKPOINT) -> str:
        """What the turn is told: ``to`` says how it asked (CHECKPOINT, a topic's checkpoint; LEAD, a project's lead's
        project_ask; BUTLER, the butler's checkpoint contract; NATIVE, the Harness's own question tool)."""
        if PLAIN_ASK in self.reasons:
            body = {
                CHECKPOINT: (
                    "确实需要用户拍板或确认的（高风险动作、错了代价高的路线或卡住才问），请用 covey checkpoint ask "
                    "写入检查点 questions（单选标一个“（推荐）”并写清不选的代价），再把这一轮最终回复完整写一遍；"
                    "如果是能撤回的小事或无需用户确认，请直接按推荐决定并改写回复，去掉向用户征询选择的语句。"
                ),
                LEAD: (
                    "确实需要用户拍板或确认的，请先调用 project_ask（写清 kind、summary、source_topics 和推荐项不选的代价），"
                    "再把这一轮最终回复完整写一遍；如果不需要用户现在拍板，请直接按推荐推进或改为客观说明，"
                    "去掉在正文里请用户选方案的语句。"
                ),
                BUTLER: (
                    "确实需要用户拍板或确认的，请按管家检查点约定把 requires_user、question 和 questions 写入本任务检查点文件"
                    "（单选标“（推荐）”并写清不选的代价），再把这一轮最终回复完整写一遍；如果不用问用户或能直接办，"
                    "请按规矩直接办完并直答，去掉在正文里请用户选方案的语句。"
                ),
                NATIVE: (
                    "确实需要用户拍板或确认的，请用提问工具发出结构化问题，否则请直接按推荐决定并改写回复，"
                    "去掉在正文里请用户选方案的语句。"
                ),
            }[to]
            return ("[Bridge 退回回复] 这条回复还没发给用户。你在正文里抛出了方案选项或高风险确认请用户拍板，"
                    "但没有发出结构化问题卡：" + body)
        fix = []
        if PLAN in self.reasons:
            fix.append("用户要的是方案，这一轮的回复还没给：先在回复里写出方案（推荐做法、依据、代价和风险、备选），"
                       f"缺的信息按合理假设写并标明；只把{ask_kinds.SHORT}和错了代价高的路线留给他定，其余按推荐写进方案。")
        if SMALL in self.reasons:
            fix.append(f"推荐项{_shown(self.small)}所在的题是能撤回的小事：只挑命名、文案、顺序、默认值或写法，标 decision 也一样。"
                       "直接按推荐做并从问题里拿掉，在最终回复里写明选了哪个、怎么改回；"
                       "真错了代价高的在 context 写清后果再留，用户明说要定的标 owner_asked。")
        if COST in self.reasons:
            fix.append(f"推荐项{_shown(self.labels)}没写不选它的代价：在它的 description 或这题的 cost 补上"
                       + ("。" if SMALL in self.reasons else "；能撤回的小事直接按推荐做，从问题里拿掉。"))
        if CONTEXT in self.reasons:
            fix.append("这张问题卡缺少背景与前因（整卡无有效 summary，且有题目缺有效 context 或 background，或仅复述题干）："
                       f"请补写前因与依据（至少 {CONTEXT_MIN_CHARS} 字），让用户不用翻聊天记录就能直接判断。")
        if PROVENANCE in self.reasons:
            if self.woken:
                more = f" 等 {len(self.woken)} 个话题" if len(self.woken) > 4 else ""
                who = "、".join(self.woken[:4]) + more
                fix.append(f"本轮由 {who} 叫醒，请填 source_topics（或高危题的 deploy.topics / approval.topics）和前文摘要。")
            else:
                fix.append("专项已有活跃成员话题，请填 source_topics（或高危题的 deploy.topics / approval.topics）说明依据出处。")
        emptied = SMALL in self.reasons
        checkpoint_tail = ("改好后更新检查点 questions" + ("（题都拿掉了就把 requires_user 写成 false）" if emptied else "")
                           + "，再把这一轮的最终回复完整写一遍：它会替换刚才那条发给用户。")
        where = {LEAD: "改好后重新调用 project_ask" + ("（题都拿掉了就不用再调）。" if emptied else "。"),
                 NATIVE: ("先把方案写进这一轮的回复，再用同一个提问工具问。" if PLAN in self.reasons
                          else "改好后用同一个提问工具重新问（题都拿掉了就不用再调）。" if emptied
                          else "改好后用同一个提问工具重新问，回复不用重写。"),
                 CHECKPOINT: checkpoint_tail,
                 BUTLER: checkpoint_tail}[to]
        return "[Bridge 退回问题卡] 这张问题卡还没发给用户。" + "".join(fix) + where

    @property
    def note(self) -> str:
        """The task card's line while the turn fixes it."""
        if self.reasons == (PLAIN_ASK,):
            return "回复先退回一次（正文抛了选项但未发问题卡），补好再发给你"
        names = {
            PLAN: "没给方案", SMALL: "能撤回的小事按推荐直接做", COST: "推荐项没写不选的代价",
            CONTEXT: "缺少背景说明", PROVENANCE: "缺少来源话题", PLAIN_ASK: "正文抛了选项但未发问题卡",
        }
        why = "、".join(names[reason] for reason in self.reasons)
        return f"问题卡先退回补齐一次（{why}），" + ("还要问的补好再发给你" if SMALL in self.reasons else "补好再发给你")


def _shown(labels: tuple[str, ...]) -> str:
    """``labels`` quoted as a prompt names them: LABELS_SHOWN at most, then how many there are."""
    more = f"等 {len(labels)} 个" if len(labels) > LABELS_SHOWN else ""
    return "、".join(f"“{label}”" for label in labels[:LABELS_SHOWN]) + more


def _recommended(question: Mapping) -> Mapping | None:
    """``question``'s recommended option when it is a single choice with exactly one, else None. A multiple choice is
    said as core/checkpoint.py MULTIPLE_ALIASES say it too: a native question is read here before it is shaped."""
    if any(question.get(name) is True for name in ("multiple", *MULTIPLE_ALIASES)):
        return None
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    recommended = [option for option in options if is_recommended(option)]
    return recommended[0] if len(recommended) == 1 else None


def _label(option: Mapping) -> str:
    label = str(option.get("label") or "")
    return strip_recommended(label).strip() or label


def cost_field(question: Mapping) -> str:
    """What ``question`` says in its own field for not taking the recommended option: its ``decision_pack``'s ``cost``, else
    its ``cost``, the first that is not too short to say one (低, 无); '' for neither."""
    for source in (question.get("decision_pack"), question):
        said = source.get("cost") if isinstance(source, Mapping) else None
        if isinstance(said, str) and len("".join(said.split())) >= COST_MIN_CHARS:
            return said.strip()
    return ""


def described_cost(question: Mapping) -> str:
    """The description of ``question``'s recommended option (a single choice with exactly one) when it says what not taking
    it costs, else ''."""
    words = str((_recommended(question) or {}).get("description") or "")
    return words if len("".join(words.split())) >= COST_MIN_CHARS and CONSEQUENCE.search(words) else ""


def stated_cost(question: Mapping) -> str:
    """What ``question`` says not taking its recommended option costs, wherever it says it: the one reading of it, for the
    gate, the card and the page (core/decision_pack.py) and scripts/question_stats.py's copy; '' when it says none."""
    return cost_field(question) or described_cost(question)


def missing_cost(question: Mapping) -> str:
    """The label of ``question``'s recommended option when it is a single choice with exactly one and it says no cost of not
    taking it (``stated_cost``), else ''."""
    recommended = _recommended(question)
    return "" if recommended is None or stated_cost(question) else _label(recommended)


def _says_he_picks(text: str, patterns: tuple[re.Pattern, re.Pattern]) -> bool:
    says, no = patterns
    return any(says.search(part) and not no.search(part) for part in _PART.split(text))


def owner_picks(question: Mapping, request: str = "") -> bool:
    """Whether the owner said he picks this himself: in ``request`` (his words), or as ``question`` tells it."""
    if OWNER_PICKS_EN.search(request) or _says_he_picks(request, OWNER_PICKS):
        return True
    told = "\n".join([*ask_kinds._texts(question), *ask_kinds._extra_field_texts(question, clip=False)])
    return any(_says_he_picks(said, OWNER_PICKS_TOLD["用户" if who == "用户" else "你"])
               for who, said in OWNER_TOLD.findall(told))


def _asks_small(asked: str) -> bool:
    return bool(SMALL_WORDS.search(asked) or (CHOICE_WORDS.search(asked) and CODE_CHOICE.search(asked)))


def _plainly_small(question: Mapping) -> bool:
    """Whether a small choice declared ``decision`` is one beyond doubt (this module's docstring)."""
    words = _ASIDE.sub(" ", str(question.get("question") or ""))
    asking = [sentence for sentence in _SENTENCE.split(words) if sentence.strip().endswith(("？", "?"))]
    asked = "\n".join([str(question.get("header") or ""), *(asking or [words])])
    if not (_asks_small(asked) and LOCAL_THING.search(asked)) or WHETHER.search(asked):
        return False
    context = question.get("context") if isinstance(question.get("context"), str) else ""
    if (any(url for _, _, url in links(context))
            or any(valid_plan_url(source.get("plan_url")) for source in (question, question.get("decision_pack"))
                   if isinstance(source, Mapping))):
        return False
    said = "\n".join([*ask_kinds._texts(question), *ask_kinds._extra_field_texts(question, clip=False)])
    return not (NOT_SMALL.search(said) or STAKES.search(said))


def small_choice(question: Mapping, request: str = "") -> str:
    """The label of ``question``'s recommended option when it is a small, undoable choice asked all the same (``SMALL``:
    this module's docstring), else ''. ``request``: the owner's words the turn answers."""
    kind = ask_kinds.declared(question)
    if (kind not in (ask_kinds.OTHER, ask_kinds.DECISION) or question.get(night_auto_advance.FLAG) is True
            or question.get("isSecret")):
        return ""
    recommended = _recommended(question)
    asked = "\n".join(text for text in (question.get("header"), question.get("question")) if isinstance(text, str))
    if recommended is None or not _asks_small(asked):
        return ""  # Before the scans below, which read every word of the question: most questions end here.
    if (ask_kinds.is_high_risk(question) or project_gates.hits([dict(question)])
            or night_auto_advance.unattended_gate_hits(question)):
        return ""
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    said = [asked, question.get("context"), *(option.get("label") for option in options if isinstance(option, Mapping))]
    if NOT_SMALL.search("\n".join(text for text in said if isinstance(text, str))):
        return ""
    if (kind == ask_kinds.DECISION and not _plainly_small(question)) or owner_picks(question, request):
        return ""
    return _label(recommended)


def plan_asked(request: str) -> bool:
    """Whether ``request`` asks for a plan in so many words and does not say it is settled, small or attached."""
    words = str(request or "")
    return bool(PLAN_ASKED.search(words)) and not PLAN_SKIPPED.search(words)


def plan_given(reply: str) -> bool:
    """Whether ``reply`` (fenced code left out) gives a plan: PLAN_PARTS_MIN of its parts, or where it was written."""
    prose = strip_code(str(reply or ""))
    return bool(PLAN_ATTACHED.search(prose)) or sum(bool(part.search(prose)) for part in PLAN_PARTS) >= PLAN_PARTS_MIN


def owner_decides(question: Mapping) -> bool:
    """Whether ``question`` is the owner's whatever it says: one of the five, an approval, or one he said he decides."""
    return ask_kinds.is_high_risk(question) or ask_kinds.question_kind(question) in ask_kinds.MUST_OWNER


def looked_at(question: Mapping) -> bool:
    """Whether ``check`` looks at ``question``: a choice of kind ``other`` or ``decision`` that is not the owner's (the
    owner's and a blocked one go as they are, whatever else the card asks)."""
    return not owner_decides(question) and ask_kinds.question_kind(question) in (ask_kinds.OTHER, ask_kinds.DECISION)


def _effective_background(text: object, stems: list[str]) -> bool:
    """Whether ``text`` carries real background (>= CONTEXT_MIN_CHARS non-whitespace chars and not merely restating a question stem)."""
    if not isinstance(text, str):
        return False
    compact = "".join(text.split())
    if len(compact) < CONTEXT_MIN_CHARS:
        return False
    norm = compact.strip(_STEM_TRIM)
    for stem in stems:
        stem_norm = "".join(stem.split()).strip(_STEM_TRIM)
        if not stem_norm:
            continue
        if norm == stem_norm or norm in stem_norm:
            return False
        if stem_norm in norm and len(norm) - len(stem_norm) < 8:
            return False
    return True


def missing_context(questions, summary: str = "") -> bool:
    """Whether a silent-turn card lacks effective background: card-level ``summary`` is missing/too short/restated AND
    at least one question lacks effective ``context``, ``background`` or ``decision_pack.background``."""
    items = [q for q in (questions or ()) if isinstance(q, Mapping)]
    if not items:
        return False
    all_stems = [str(q.get("question") or "") for q in items]
    if _effective_background(summary, all_stems):
        return False
    for q in items:
        q_stems = [str(q.get("question") or "")]
        pack = q.get("decision_pack") if isinstance(q.get("decision_pack"), Mapping) else {}
        candidates = (q.get("context"), q.get("background"), pack.get("background"))
        if not any(_effective_background(cand, q_stems) for cand in candidates):
            return True
    return False


def missing_provenance(questions, source_topics=()) -> bool:
    """Whether a lead card with member-topic context omits ``source_topics`` as well as ``deploy.topics`` / ``approval.topics``."""
    if any(isinstance(ref, str) and ref.strip() for ref in (source_topics or ())):
        return False
    for q in (questions or ()):
        if not isinstance(q, Mapping):
            continue
        for scope_key in ("deploy", "approval"):
            scope = q.get(scope_key)
            if isinstance(scope, Mapping) and any(
                isinstance(ref, str) and ref.strip() for ref in (scope.get("topics") or ())
            ):
                return False
    return True


def check(
    questions,
    *,
    reply: str = "",
    request: str = "",
    first_turn: bool = False,
    summary: str = "",
    source_topics=(),
    require_context: bool = False,
    require_provenance: bool = False,
    woken_labels=(),
) -> Bounce | None:
    """The Bounce of the card ``questions`` (dicts as a checkpoint or a native question has them), None when it goes as it is.
    ``require_context`` and ``require_provenance`` apply across all question kinds (including high-risk, ``owner_asked`` and
    ``blocked``) independently of ``looked_at``."""
    items = [question for question in questions or () if isinstance(question, Mapping)]
    if not items:
        return None
    choices = [question for question in items if looked_at(question)]
    small, labels = [], []
    for question in choices:
        if label := small_choice(question, request):
            small.append(label)
        elif label := missing_cost(question):
            labels.append(label)
    plan = bool(choices) and not any(map(owner_decides, items)) and first_turn and plan_asked(request) and not plan_given(reply)
    context = require_context and missing_context(items, summary)
    provenance = require_provenance and missing_provenance(items, source_topics)
    reasons = tuple(
        reason for reason, hit in (
            (PLAN, plan), (SMALL, small), (COST, labels), (CONTEXT, context), (PROVENANCE, provenance),
        ) if hit
    )
    woken = tuple(str(x).strip() for x in (woken_labels or ()) if str(x).strip()) if provenance else ()
    return Bounce(reasons, tuple(labels), tuple(small), woken) if reasons else None


# Plain-text dangling-question detection (check_plain_reply): catches replies that present concrete options and ask the
# owner to decide right now—or ask the owner to confirm a high-risk action—without issuing a structured question card.
_QUOTE_LINE_RE = re.compile(r"^[ \t]*>.*$", re.M)
_INLINE_QUOTE_RE = re.compile(r"“[^”\n]*”|「[^」\n]*」|『[^』\n]*』|\"[^\"\n]*\"")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|\n+")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[，,])")

_OPTION_TAG_RE = re.compile(
    r"(?:方案|路线|选项|方式|策略|做法|方向|路径|版本|计划)\s*([A-Da-d]|[1-6]|[二三四五六]|一(?![词句种般样直起致旦定下共个]))"
    r"|(?<![A-Za-z0-9_])(?:option|plan|approach|route)\s+([A-Da-d]|[1-6])(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_OPTION_PAIR_RE = re.compile(
    r"(?:二选一|三选一|选\s*[A-Da-d1-4]\s*(?:还是|或|/)\s*[A-Da-d1-4]|回复\s*[A-Da-d1-4]\s*(?:还是|或|/)\s*[A-Da-d1-4]"
    r"|\bpick\s+[A-Da-d1-4]\s+or\s+[A-Da-d1-4]\b)",
    re.IGNORECASE,
)
_LIST_ITEM_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.、)）]|[A-Da-d][.、)）])\s+\S")
_INLINE_NUM_LIST_RE = re.compile(r"(?:^|[\s：:])1[.、)）]\s*\S+.*?(?:^|[\s。；;])2[.、)）]\s*\S+", re.S)
_OPTION_LIST_CUE_RE = re.compile(
    r"方案|路线|选项|方式|做法|方向|策略|路径|思路|备选|选择|处理|对比|如下|有[两三几][个种条套]|选哪|\b(?:options?|plans?|approaches?)\b",
    re.IGNORECASE,
)
_CAN_ALSO_RE = re.compile(r"可以[^，。！？?\n]{2,36}[，,、；;]\s*也可以[^，。！？?\n]{2,36}")
_NATURAL_ALT_RE = re.compile(
    r"(?:(?:有|查到|提供|整理了?)[两三几][条种个套](?:路|路线|思路|方向|做法|方式|方案|选择|处理方向)"
    r"|前者[^，。！？?\n]{1,18}[，,]\s*后者[^，。！？?\n]{1,18})"
)
_NATURAL_OR_RE = re.compile(r"[^，。！？?\n]{2,24}[，,]?\s*或者\s*(?!不|先不|暂不|不用|不必|算了|否)[^，。！？?\n]{2,24}")
_NATURAL_OR_CUE_RE = re.compile(r"都可行|都可以|都能做|各有利弊|各有取舍")
_SUBSTANTIVE_OR_RE = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9、\s]{2,32}[，,]?\s*还是\s*(?!不|先不|暂不|不用|不必|算了|否|取消|放弃)[\u4e00-\u9fffA-Za-z0-9、\s]{2,32}"
)
_DIRECT_ALT_Q_RE = re.compile(
    r"(?:(?:要(?:继续|先|直接|走|用|按|保留|改)?|是|倾向|打算|准备|想)[^，。！？?\n]{2,30}[，,]?\s*还是\s*"
    r"(?!不|先不|暂不|不用|不必|算了|否|取消|放弃)[^，。！？?\n]{2,30}[？?]"
    r"|(?:需要|要)?我(?:来|先)?(?:帮你|替你|给你)?[^，。！？?\n]{2,32}[，,]?\s*还是\s*(?:你|您)(?:自己|亲自|先)?[^，。！？?\n]{2,24}[？?])"
)
# Hard route / scope / external-contact signals that disqualify an option choice from being treated as a small undoable preference.
_HARD_ROUTE_RE = re.compile(
    r"兼容|协议|接口|迁移|架构|重构|重写|新写|重新写|复用|入口|合并|数据库|持久化|缓存|灰度|切换"
    r"|方案\s*[A-Da-d1-4一二三四]|路线|策略|模型|集群|部署|上线|发布|删除"
    r"|配色|布局|视觉|外观|权限|安全|隐私|工期|排期|范围"
    r"|飞书|消息|联系|通知|发给|发到|邮件|找(?:他|她|对方|同事|某人|负责人)",
    re.IGNORECASE,
)
_LOCAL_FORMAT_CHOICE_RE = re.compile(
    r"按[^，。！？?\n]{1,6}分[，,、；;]\s*也可以按|整理成\s*(?:Markdown|表格|列表|纯文本|文档)|(?:自己|手动)复制|查日志|重跑(?:失败)?用例",
    re.IGNORECASE,
)
_NON_BLOCKING_CONT_RE = re.compile(r"我先(?:继续|保留|整理|完成|核对|按现有)|我接着(?:整理|查|核对)|当前代码未改")

_COURTESY_RE = re.compile(
    r"随时(?:说|告诉|叫我|联系|提|补充|调整|改|换|纠正|反馈)"
    r"|如需(?:调整|修改|更改|补充|改动|调整方案|上线|部署)"
    r"|有(?:其他|别的|任何)?(?:想法|意见|问题|疑问|建议|需要)[^，。！？?\n]{0,6}(?:随时|再|可以)(?:说|告诉|提|补充|叫我)"
    r"|不合适[^，。！？?\n]{0,4}(?:随时|再)(?:改|说|告诉|调整)"
    r"|看(?:你|您)方便"
)
_NO_NEED_RE = re.compile(
    r"(?:没有|无|不用|不需要|不必|无需|不再|不用再)[^，。；！？?\n]{0,8}?(?:你|您)?(?:定|选|拍板|决定|确认|批准|同意|选择)"
)
_PAST_RE = re.compile(
    r"上次|之前|先前|此前|刚才|昨天|前天|上周|上轮|上一轮|当时"
    r"|按(?:你|您)(?:刚才|上次|之前)?(?:定|选|拍板|确认)|照(?:你|您)(?:定|选|拍板|确认)|根据(?:你|您)(?:定|选|拍板|确认)"
    r"|已(?:经)?(?:定|选|拍板|确认|批准|同意|采纳)"
    r"|已选了"
)
_DEFERRED_RE = re.compile(
    r"交回负责人|由负责人|待负责人|交给负责人|转给负责人|(?:汇总|审查|验收(?:通过)?|评审)后[，,]?\s*再"
    r"|(?<!已经)(?<!已经刚)等[^，。！？?\n]{1,18}(?:后|完|好|出来|通过|结束|跑完|出结果)[，,]?\s*(?:再|再来|再去|再发|再请|再问|才)"
    r"|(?:后续|之后|以后|晚点|稍后|明天|后天|下周|下个月|下次|下轮|下一轮|下个版本|下一步"
    r"|结束后|完成后|改完后|跑完后|测完后|通过后|出结果后|验收后)[^，。！？?\n]{0,12}[，,]?\s*(?:再|才)(?:请|发|问|确认|批准|授权|拍板|决定|选|定|单独|另行)"
    r"|再(?:另行|单独)?发(?:问题卡|确认卡)"
    r"|(?:如果|若|要是)(?:后续|以后|之后|将来|后面)[^，。！？?\n]{0,18}[，,]?\s*(?:再|才)"
)
_RHETORICAL_RE = re.compile(
    r"为什么|为何|怎么会|凭什么|难道|岂不|何必|何苦|怎么可能|谁会|哪有|(?<![A-Za-z])(?:why|how\s+come)(?![A-Za-z])",
    re.IGNORECASE,
)
_SELF_ANSWER_START_RE = re.compile(
    r"^(?:因为|原因是|根因是|答案是|结论是|实际上|其实|结果是|查下来|排查发现|核心在于|也就是说|所以|换句话说|简单说"
    r"|不可以|不行|不能|不要|不是|不会|不需要|无需|先不|暂不|不建议|没必要|不(?=[，,。！!]))"
)

_DECISION_CALL_RE = re.compile(
    r"(?:请|麻烦|需要|要|得|等)(?:你|您)?(?:来|先)?(?:拍板|定夺|决定|定一下|选一下|选一个|选定|挑一个)"
    r"|(?:你|您)(?:来)?(?:拍板|定夺|定一下|选一下|选一个|挑一个)"
    r"|(?:由|看|请|等)?(?:你|您)(?:来)?拿个?主意"
    r"|(?:你|您)(?:来)?(?:挑|选)(?:一条|一个|一套|一种|一项)"
    r"|(?:你|您)看(?:看)?(?:怎么|咋|如何)(?:选|定|办|处理|走|挑)"
    r"|(?:你|您)看着办"
    r"|(?:由|看)(?:你|您)(?:来)?(?:拍板|定夺|决定|定|选)(?=[。！？!?，,\s]|$)"
    r"|(?:你|您)(?:定|选|挑|拍板|决定)(?:了|好|下来)(?:之?后)?[，,]?(?:我|再|就)"
    r"|(?:定|选|拍板|决定)(?:了|好|下来)(?:之?后)?[，,]?(?:告诉|回复|回|通知|说一声)"
    r"|定下来(?:我|再|就)"
    r"|(?:告诉我|回复|回我?一句|说一声|留言)(?:你|您)?(?:选|走|用|要|决定|采纳)\s*(?:哪|方案|路线|选项|[A-Da-d1-4一二三四]|还是)"
    r"|回复\s*[A-Da-d1-4]\s*(?:或|/|还是)\s*[A-Da-d1-4]"
    r"|(?:你|您)(?:看看?|觉得|打算|准备|想|更?倾向(?:于)?|偏好)?(?:选|走|用|采纳|采用|按)(?:哪|哪个|哪一个|哪套|哪种|哪条|哪版|哪项)"
    r"|(?:请问|请)?(?:走|选|用|采纳|采用|按)(?:哪条路线|哪个方案|哪套方案|哪种方案|哪种做法|哪种方式|哪一种|哪一个|哪项)[？?]"
    r"|(?:更?倾向(?:于)?|偏好)(?:哪|哪个|哪套|哪条|哪种|方案|路线)[^，。！？?\n]{0,12}[？?]"
    r"|请(?:从|在)(?:上面|以上|下面|以下|这[两三几][个套条种])?(?:方案|选项|路线|方式|做法)?(?:里|中)?(?:选|挑)"
    r"|\b(?:which\s+(?:option|plan|approach|route|one)|please\s+(?:pick|choose|decide)|pick\s+[A-Da-d1-4]\s+or\s+[A-Da-d1-4])\b",
    re.IGNORECASE,
)
_CHOICE_Q_RE = re.compile(
    r"(?:选|走|用|按|采纳|采用|偏向|倾向)?(?:方案|路线|选项|方式|做法|策略|方向)?\s*(?:[A-Da-d]|[1-4]|[一二三四])"
    r"\s*(?:还是|或|or)\s*(?:方案|路线|选项|方式|做法|策略|方向)?\s*(?:[A-Da-d]|[1-4]|[一二三四])[^，。！？?\n]{0,8}[？?]",
    re.IGNORECASE,
)

_CONFIRM_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*|(?:[一二三四五六七八九十]+|\d+)[、.．)）]\s*|\*\*|__)?\s*"
    r"(?:(?:以下|下面|最后|还有)?(?:有\s*\d+\s*(?:件|个|项))?)?"
    r"(?:待(?:你|您)?确认|需(?:要)?(?:你|您)?确认|待(?:你|您)?拍板|需(?:要)?(?:你|您)?拍板|请(?:你|您)?确认|请(?:你|您)?拍板)"
    r"(?:的?\s*\d*\s*(?:件|个|项)?(?:事|事项|问题|点|项|内容))?"
    r"\s*(?:\*\*|__)?\s*[：:]?\s*$"
)
_OTHER_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s+\S|[一二三四五六七八九十]+[、.．]\s*\S|\*\*[^*\n]{2,24}\*\*\s*[：:]?\s*$)"
)
_SECTION_FACT_CHECK_RE = re.compile(
    r"(?:日期|截图|版本号|链接|检查项|描述|结果|数据|说明|报告|公告|标题)[^，。！？?\n]{0,8}"
    r"(?:对吗|准确|清楚|能看清|是否完整|是否正常|是不是|补齐|符合预期|写对)"
    r"|收到[^，。！？?\n]{0,12}了吗|读起来清楚吗|能看清吗|对吗[？?]$"
)
_SECTION_ACTION_GATE_RE = re.compile(
    r"没问题(?:的话)?[，,][^。！？?\n]{0,36}我(?:就|现在|马上|直接|再)"
    r"|是否批准|批准吗|可以(?:开始|执行|开工|推进|切|改|动)"
    r"|(?:只改|仅改|范围|放在哪个|放到哪个|放哪|选哪个|走哪|用哪|按哪|谁来|找谁|怎么安排|什么时候|灰度|排期|窗口)"
)

_HIGH_RISK_DELETE_TARGET = (
    r"目录|文件|数据|库|表|记录|历史|备份|分支|线上|生产|远端|配置|产物|旧版|环境|实例|容器|磁盘|集群|全部|所有|永久|彻底"
)
_MR_PR_TOKEN = r"(?<![A-Za-z0-9_])(?:MR|PR)(?![A-Za-z0-9_])"
_MR_PR_MOD = r"[\u4e00-\u9fff]{0,4}\s*"
_HIGH_RISK_ACTION_RE = re.compile(
    r"部署|上线|发布|发版|合入主干|合并到\s*main|合进主干|推到远端|强推|force\s+push|回滚|切流"
    rf"|(?:提|提交|发起?)\s*{_MR_PR_MOD}{_MR_PR_TOKEN}"
    rf"|(?:永久|彻底)(?:删除|清理|清空)|(?:删除|删掉|清空|清理)(?:[^，。！？?\n]{{0,8}})(?:{_HIGH_RISK_DELETE_TARGET})"
    rf"|(?:{_HIGH_RISK_DELETE_TARGET})(?:[^，。！？?\n]{{0,12}})(?:永久|彻底)?(?:删除|删掉|清空)"
    r"|drop\s+table|覆盖线上"
    r"|付费|购买|采购|充值|花钱|扣费|计费扩容"
    r"|以(?:你|您)(?:本人)?(?:的)?身份发|对外发(?:送|布|消息)|发(?:到|给)(?:大群|群里|产品群|同事|客户|外部)|群发|发邮件给"
    r"|占用?\s*\d*\s*(?:张|块|卡)?\s*(?:GPU|显卡)|提交(?:集群|全量训练|长跑)|集群(?:抢)?跑"
    r"|在[^，。！？?\n]{0,8}集群[^，。！？?\n]{0,6}(?:跑|提交|训练|压测|冒烟)|起(?:常驻|长期运行)服务|占机器",
    re.IGNORECASE,
)
# Locally scrubbed from a sentence copy before matching _HIGH_RISK_ACTION_RE so background nouns or completed actions
# never suppress an actual pending authorization request in the same sentence, nor falsely mark a delivery check as pending.
_HIGH_RISK_NON_ACTION_RE = re.compile(
    rf"(?:提\s*{_MR_PR_MOD})?{_MR_PR_TOKEN}\s*的?(?:链接|模板|描述|流程|规范|文档|步骤|说明)"
    r"|(?:部署|上线|发布|清理|删除|回滚)(?:脚本|逻辑|流程|文档|说明|记录|日志|超时|失败|配置|清单|预案|手册|指南)"
    r"|集群(?:监控|状态|看板)",
    re.IGNORECASE,
)
_HIGH_RISK_DONE_RE = re.compile(
    r"(?:已(?:经)?|刚(?:刚)?)(?:完成|(?:把|将)[^，。！？?\n]{1,12})?(?:合入主干|合进主干|合并到\s*main|合入|合并|部署|上线|发布|发版|回滚|切流"
    rf"|永久删除|彻底删除|删除|删掉|清空|清理|发送|群发|提交|提\s*{_MR_PR_MOD}{_MR_PR_TOKEN}|付费|购买|采购|起(?:了)?常驻服务)"
    rf"|{_MR_PR_MOD}{_MR_PR_TOKEN}\s*(?:已(?:经)?|刚(?:刚)?)(?:提|提交|发起|合入|合并)(?:了|完成|完毕)?"
    r"|(?:已(?:经)?|刚(?:刚)?)(?:在[^，。！？?\n]{0,10})?集群[^，。！？?\n]{0,8}(?:跑完|运行完|完成|结束|提交完)"
    r"|集群(?:跑完|运行完|已完成)(?:的)?"
    r"|(?:部署|上线|发布|发版|合入|合并|删除|删掉|清理|清空|发送|提交|回滚)(?:完|完毕|完成|好了|结束)(?:了)?",
    re.IGNORECASE,
)
_HIGH_RISK_NEG_RE = re.compile(r"(?:未|没有|暂不|不打算|不会|不建议|先不|不要)(?:合入|部署|上线|发布|删除|清理|发送|提交)")
_FACT_CHECK_CONFIRM_RE = re.compile(
    r"(?:请|能否|麻烦|可以)?(?:你|您)?确认(?:一下)?(?:现在)?(?:结果|数据|访问|描述|公告|日期|标题|截图|文案|版本号|链接"
    r"|是否正常|是否准确|是否完整|是否符合预期|是否写对|是否拼写正确|有没有漏)"
)
_SMALL_DELETE_RE = re.compile(r"注释|空行|日志行|调试打印|临时变量|多余导入|无用导入")
_HIGH_RISK_CONFIRM_RE = re.compile(
    r"(?:请|麻烦|需要|要|等)(?:你|您)?(?:来)?(?:拍板)?(?:确认|批准|同意|点头|授权|拍板)"
    r"|(?:(?:你|您)(?:确认|同意|批准|点头|授权|拍板)|(?:没问题|可以|行|同意|OK)(?:的话)?)(?:了|后|的话)?[，,]?\s*"
    r"(?:我?(?:现在|马上|立刻|直接|就|再){1,2}|再)(?:来|去|开始)?"
    r"(?:执行|操作|部署|上线|发布|合入|合并|推送|删除|清理|发送|提交|启动|回滚|改|做|拉分支|提|跑|发)"
    r"|(?:回复|告诉我)(?:是否)?(?:确认|同意|批准|可以|行|继续执行)"
    r"|(?:要不要|是否|需不需要|能不能|可不可以|能否|可否|允许我|能让我|是否允许|确认(?:一下)?(?:现在)?)"
    r"[^，。！？?\n]{0,30}[？?]"
    rf"|可以(?:现在|直接|立刻|马上|帮(?:你|您)|先)?(?:部署|上线|发布|发版|合入|合并|推|强推|回滚|切流|删|清|付费|购买|采购|发|群发|提交|占|起|拉分支|提\s*{_MR_PR_MOD}{_MR_PR_TOKEN})"
    r"[^，。！？?\n]{0,20}[？?]"
    r"|(?:可以吗|行吗|行不行|好吗|好不好|能行吗|同意吗|确认吗|批准吗)\s*[？?]"
    r"|没问题(?:的话)?[，,][^。！？?\n]{0,40}[？?]",
    re.IGNORECASE,
)
_HIGH_RISK_FOLLOWUP_RE = re.compile(
    r"^(?:可以吗|行吗|行不行|好吗|好不好|确认吗|同意吗|批准吗|能否确认|请批准|请确认|请拍板|请授权)[。！？!?]*$"
    r"|(?:你|您)(?:确认|同意|批准|点头|授权|拍板)(?:了|后|的话)?[，,]?\s*(?:我?(?:现在|马上|立刻|直接|就|再){1,2}|我|再|就)"
    r"|(?:请|麻烦)(?:你|您)?(?:确认|批准|同意|点头|授权|拍板)(?:一下)?(?:是否|要不要)?(?:执行|操作|继续|开始|提交|部署|上线|删除|发送|合入|合并)?"
    r"|(?:回复|告诉我)(?:是否)?(?:确认|同意|批准|可以|行|继续执行)"
)
_PARA_SPLIT_RE = re.compile(r"\n[ \t]*\n+")


def _filter_sentences(p_chunk: str, u_chunk: str) -> list[tuple[str, str]]:
    """Split an aligned ``(prose, unquoted)`` chunk into active sentences, dropping whole-sentence courtesy, negation,
    deferred, and self-answered questions while filtering past/rhetorical text at the comma-clause level so a
    background prefix never suppresses an explicit present decision request later in the same sentence."""
    raw_pairs: list[tuple[str, str]] = []
    s_pos = 0
    for sep in (*_SENTENCE_SPLIT_RE.finditer(u_chunk), None):
        s_end = sep.start() if sep is not None else len(u_chunk)
        p_sent, u_sent = p_chunk[s_pos:s_end].strip(), u_chunk[s_pos:s_end].strip()
        s_pos = sep.end() if sep is not None else len(u_chunk)
        if u_sent:
            raw_pairs.append((p_sent, u_sent))
    kept: list[tuple[str, str]] = []
    for idx, (p_sent, u_sent) in enumerate(raw_pairs):
        if _COURTESY_RE.search(u_sent) or _NO_NEED_RE.search(u_sent) or _DEFERRED_RE.search(u_sent):
            continue
        if (u_sent.endswith(("？", "?")) and idx + 1 < len(raw_pairs)
                and _SELF_ANSWER_START_RE.match(raw_pairs[idx + 1][1])):
            continue
        p_clauses, u_clauses = [], []
        c_pos = 0
        for c_sep in (*_CLAUSE_SPLIT_RE.finditer(u_sent), None):
            c_end = c_sep.start() if c_sep is not None else len(u_sent)
            pc, uc = p_sent[c_pos:c_end].strip(), u_sent[c_pos:c_end].strip()
            c_pos = c_sep.end() if c_sep is not None else len(u_sent)
            if not uc:
                continue
            if _PAST_RE.search(uc) or "按推荐选" in uc or "已按推荐" in uc or _RHETORICAL_RE.search(uc):
                continue
            p_clauses.append(pc)
            u_clauses.append(uc)
        if u_clauses:
            kept.append(("".join(p_clauses).strip(), "".join(u_clauses).strip()))
    return kept


def _active_paragraphs(prose: str, unquoted: str) -> list[list[tuple[str, str]]]:
    """Split ``prose`` and equal-length quote-blanked ``unquoted`` into paragraphs of active ``(prose, unquoted)`` pairs."""
    paragraphs: list[list[tuple[str, str]]] = []
    pos = 0
    for para_match in (*_PARA_SPLIT_RE.finditer(unquoted), None):
        para_end = para_match.start() if para_match is not None else len(unquoted)
        p_chunk, u_chunk = prose[pos:para_end], unquoted[pos:para_end]
        pos = para_match.end() if para_match is not None else len(unquoted)
        if not u_chunk.strip():
            continue
        kept = _filter_sentences(p_chunk, u_chunk)
        if kept:
            paragraphs.append(kept)
    return paragraphs


def _pending_high_risk_text(sent: str) -> str:
    """Return ``sent`` with non-action background nouns and completed high-risk actions scrubbed out locally."""
    if _SMALL_DELETE_RE.search(sent) or _HIGH_RISK_NEG_RE.search(sent):
        return ""
    return _HIGH_RISK_DONE_RE.sub(" ", _HIGH_RISK_NON_ACTION_RE.sub(" ", sent))


def _is_low_cost_preference(active_unquoted: str) -> bool:
    """Whether an option-choice text only asks about small undoable details (naming, copy, local formatting, or
    non-blocking local checks) without touching substantive routes, external contacts, or pending high-risk actions."""
    if _HARD_ROUTE_RE.search(active_unquoted):
        return False
    if _HIGH_RISK_ACTION_RE.search(_pending_high_risk_text(active_unquoted)):
        return False
    return bool(SMALL_WORDS.search(active_unquoted) or _LOCAL_FORMAT_CHOICE_RE.search(active_unquoted)
                or _NON_BLOCKING_CONT_RE.search(active_unquoted))


def _has_option_choices(active_pairs: list[tuple[str, str]]) -> bool:
    """Whether active sentences present at least two concrete options/plans to pick from (excluding bare yes/no)."""
    active_prose = "\n".join(p_sent for p_sent, _ in active_pairs)
    active_unquoted = "\n".join(u_sent for _, u_sent in active_pairs)
    tags = {(m.group(1) or m.group(2)).upper() for m in _OPTION_TAG_RE.finditer(active_prose)}
    if len(tags) >= 2 or _OPTION_PAIR_RE.search(active_prose):
        return True
    if _CAN_ALSO_RE.search(active_unquoted) or _NATURAL_ALT_RE.search(active_unquoted):
        return True
    if _NATURAL_OR_RE.search(active_unquoted) and (
            _OPTION_LIST_CUE_RE.search(active_unquoted) or _HARD_ROUTE_RE.search(active_unquoted)
            or _NATURAL_OR_CUE_RE.search(active_unquoted)):
        return True
    if _INLINE_NUM_LIST_RE.search(active_prose) and _OPTION_LIST_CUE_RE.search(active_prose):
        return True
    list_run = 0
    for line in active_prose.splitlines():
        if _LIST_ITEM_LINE_RE.match(line):
            list_run += 1
            if list_run >= 2 and _OPTION_LIST_CUE_RE.search(active_prose):
                return True
        elif line.strip():
            list_run = 0
    return any(_SUBSTANTIVE_OR_RE.search(u_sent) for _, u_sent in active_pairs)


def _has_decision_call(active_pairs: list[tuple[str, str]]) -> bool:
    """Whether any active sentence explicitly asks the owner to pick or decide among options right now."""
    for p_sent, u_sent in active_pairs:
        if _DECISION_CALL_RE.search(u_sent) or _DIRECT_ALT_Q_RE.search(u_sent):
            return True
        if _CHOICE_Q_RE.search(p_sent) and ("？" in u_sent or "?" in u_sent):
            return True
    return False


def _has_confirm_section_questions(prose: str, unquoted: str) -> bool:
    """Whether an explicit '待确认 / 需确认 / 待拍板' section heading is followed by actionable numbered/bulleted
    questions (high-risk execution, substantive A-or-B choice, conditional proceed, or scope/placement decision—not
    pure fact/readability checks or small undoable wording/naming tweaks)."""
    p_lines, u_lines = prose.splitlines(), unquoted.splitlines()
    in_section = False
    for p_line, u_line in zip(p_lines, u_lines):
        stripped = u_line.strip()
        if not stripped:
            continue
        if _CONFIRM_HEADING_RE.match(stripped):
            in_section = True
            continue
        if in_section and _OTHER_HEADING_RE.match(stripped):
            in_section = False
            continue
        if in_section and _LIST_ITEM_LINE_RE.match(u_line):
            for _, u_sent in _filter_sentences(p_line, u_line):
                if not u_sent.endswith(("？", "?")) or _SECTION_FACT_CHECK_RE.search(u_sent):
                    continue
                pending = _pending_high_risk_text(u_sent)
                if _HIGH_RISK_ACTION_RE.search(pending):
                    return True
                if _is_low_cost_preference(u_sent):
                    continue
                if _SUBSTANTIVE_OR_RE.search(u_sent) or _SECTION_ACTION_GATE_RE.search(u_sent):
                    return True
    return False


def _has_high_risk_confirm(paragraphs: list[list[tuple[str, str]]]) -> bool:
    """Whether any active sentence (or adjacent pair within the same paragraph) asks to authorize a pending high-risk
    action, after locally scrubbing non-action background nouns and completed actions."""
    for para in paragraphs:
        sents = [u_sent for _, u_sent in para]
        for index, sent in enumerate(sents):
            pending = _pending_high_risk_text(sent)
            if not pending or not _HIGH_RISK_ACTION_RE.search(pending):
                continue
            if _HIGH_RISK_CONFIRM_RE.search(pending) and not _FACT_CHECK_CONFIRM_RE.search(sent):
                return True
            if (index + 1 < len(sents)
                    and _HIGH_RISK_FOLLOWUP_RE.search(sents[index + 1])
                    and not _FACT_CHECK_CONFIRM_RE.search(sents[index + 1])):
                return True
    return False


def check_plain_reply(reply: str, has_questions: bool = False) -> Bounce | None:
    """Single entry for plain-text dangling-question detection: returns ``Bounce((PLAIN_ASK,))`` when ``reply``
    explicitly throws options for the owner to decide (or asks to confirm a high-risk action, or lists active questions
    under a 待确认/待拍板 heading) while the turn issued no structured question card (``has_questions`` False); None
    otherwise. Strips ``<details>``, code/links via ``reply_check.strip_code``, and Markdown quote lines first."""
    if has_questions:
        return None
    raw = str(reply or "").strip()
    if not raw:
        return None
    no_details = DETAILS_RE.sub("\n", raw)
    stripped = strip_code(no_details)
    prose = _QUOTE_LINE_RE.sub("", stripped).strip()
    if not prose:
        return None
    unquoted = _INLINE_QUOTE_RE.sub(lambda match: " " * len(match.group(0)), prose)
    paragraphs = _active_paragraphs(prose, unquoted)
    active_pairs = [pair for para in paragraphs for pair in para]
    if not active_pairs:
        return None
    active_unquoted = "\n".join(u_sent for _, u_sent in active_pairs)
    if (_has_option_choices(active_pairs) and _has_decision_call(active_pairs)
            and not _is_low_cost_preference(active_unquoted)):
        return Bounce((PLAIN_ASK,))
    if _has_high_risk_confirm(paragraphs):
        return Bounce((PLAIN_ASK,))
    if _has_confirm_section_questions(prose, unquoted):
        return Bounce((PLAIN_ASK,))
    return None
