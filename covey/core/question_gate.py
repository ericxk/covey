"""Whether a question card goes back to the model once before the owner sees it (问题卡退回): a card of small, undoable
choices whose recommended option does not say what not taking it costs, or a new session's card that asks about a plan
its reply has not given. The rules have said both for long (core/checkpoint.py ASK_TIERS, PLAN_TIERS); saying them a
fourth time did not make them kept, so the card is checked here and the turn told once what to fix.

- A card with any question of the five high-risk kinds, or one the owner said he decides (core/ask_kinds.py ``is_high_risk``,
  ``owner_asked``), always goes as it is: those are his whatever their wording.
- ``check``: the ``Bounce`` of a card, None when it goes as it is. Only questions of kind ``other`` are looked at (a
  ``blocked`` one says what is missing, not a choice). A single choice with a 推荐 option (core/look.py
  ``RECOMMENDED_MARK``) whose description says nothing of what not taking it costs (blank, a few characters, or no word of a
  consequence: ``CONSEQUENCE``) is ``COST``. A card asked in a new session's turn (``first_turn``) about a plan the owner
  asked for (``PLAN_ASKED``) while the reply's visible prose (outside code and ``<details>``) stays under
  ``PLAN_MIN_CHARS`` is ``PLAN``.
- ``Bounce.prompt``: what the turn is told; ``Bounce.note``: the line on the task card.

Callers keep it to once a turn (app/turns/runs.py for a checkpoint's card, app/questions/native_questions.py for a native
question, app/project/project_tools.py ``project_ask``) and record what they did; a card that comes back unchanged goes
to the owner as it is.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from covey.core import ask_kinds
from covey.core.look import RECOMMENDED_MARK, strip_recommended
from covey.core.reply_check import DETAILS_RE, strip_code

COST, PLAN = "cost", "plan"
FIELD = "question_bounce"  # A job record's (and a job's): {"reasons": [COST, PLAN], "how": what came of it}.
CHECKPOINT, LEAD, NATIVE = "checkpoint", "lead", "native"  # How a card was asked (``Bounce.prompt``).
COST_MIN_CHARS = 6  # A description shorter than this, blanks left out, says no cost.
PLAN_MIN_CHARS = 300  # A reply's visible prose under this has not given a plan.
LABELS_SHOWN = 3
# Words of a consequence or a reason: a description with none of them only says what the option does. Broad on purpose:
# a card that goes back for nothing costs a turn a rewrite, one that should have gone back costs the owner only a
# vaguer card.
CONSEQUENCE = re.compile(
    r"否则|不然|不选|不做|不改|不补|不修|不动|不先|不等|不开|不加|不用|不同意|若|如果|要是|的话|代价|风险|会|导致|容易|返工"
    r"|拖|白费|丢|失去|无法|不能|没法|停在|卡在|来不及|还要|还得|只能|影响|错过|浪费|麻烦|一直|仍|照旧|依然|避免|防止|免得"
    r"|以免|省|保住")
PLAN_ASKED = re.compile(r"方案|设计|提案|规划|思路|选型|架构|路线|怎么做|怎么改|如何做|如何改|改进建议|给.{0,6}建议")


@dataclass(frozen=True)
class Bounce:
    """Why a card goes back (``COST``, ``PLAN``, in that order) and the recommended options without a cost."""

    reasons: tuple[str, ...]
    labels: tuple[str, ...] = ()

    def prompt(self, to: str = CHECKPOINT) -> str:
        """What the turn is told: ``to`` says how it asked (CHECKPOINT, a topic's checkpoint; LEAD, a project's lead's
        project_ask; NATIVE, the Harness's own question tool, refused in the turn)."""
        fix = []
        if PLAN in self.reasons:
            fix.append("用户要的是方案，这一轮的回复还没给：先在回复里写出完整方案（推荐做法、依据、代价和风险、备选），"
                       f"缺的信息按合理假设写并标明；只把{ask_kinds.SHORT}这类要用户点头的事留给他定，其余按推荐写进方案。")
        if COST in self.reasons:
            shown = "、".join(f"“{label}”" for label in self.labels[:LABELS_SHOWN])
            more = f"等 {len(self.labels)} 个" if len(self.labels) > LABELS_SHOWN else ""
            fix.append(f"推荐项{shown}{more}的 description 没写不选它的代价：补一句不选它会怎样；"
                       "能撤回的小事直接按推荐做，从问题里拿掉。")
        where = {LEAD: "改好后重新调用 project_ask。", NATIVE: "改好后用同一个提问工具重新问，回复不用重写。",
                 CHECKPOINT: "改好后更新检查点 questions，再把这一轮的最终回复完整写一遍：它会替换刚才那条发给用户。"}[to]
        return "[Bridge 退回问题卡] 这张问题卡还没发给用户。" + "".join(fix) + where

    @property
    def note(self) -> str:
        """The task card's line while the turn fixes it."""
        why = "、".join(("没给方案" if reason == PLAN else "推荐项没写不选的代价") for reason in self.reasons)
        return f"问题卡先退回补齐一次（{why}），补好再发给你"


def missing_cost(question: Mapping) -> str:
    """The label of ``question``'s recommended option when it is a single choice whose description says no cost, else ''."""
    if question.get("multiple") is True or question.get("multiSelect") is True:
        return ""
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    recommended = [option for option in options
                   if isinstance(option, Mapping) and RECOMMENDED_MARK.search(str(option.get("label") or ""))]
    if len(recommended) != 1:
        return ""
    words = str(recommended[0].get("description") or "")
    if len("".join(words.split())) >= COST_MIN_CHARS and CONSEQUENCE.search(words):
        return ""
    return strip_recommended(recommended[0].get("label")).strip() or str(recommended[0].get("label") or "")


def visible_chars(reply: str) -> int:
    """The reply's prose a reader sees at once: without fenced code and ``<details>``, blanks left out."""
    return len("".join(DETAILS_RE.sub(" ", strip_code(str(reply or ""))).split()))


def check(questions, *, reply: str = "", request: str = "", first_turn: bool = False) -> Bounce | None:
    """The Bounce of the card ``questions`` (dicts as a checkpoint or a native question has them), None when it goes as it is."""
    items = [question for question in questions or () if isinstance(question, Mapping)]
    if not items or any(ask_kinds.is_high_risk(question) or ask_kinds.question_kind(question) == "owner_asked"
                        for question in items):
        return None
    choices = [question for question in items if ask_kinds.question_kind(question) == ask_kinds.OTHER]
    if not choices:
        return None
    reasons = []
    if first_turn and PLAN_ASKED.search(str(request or "")) and visible_chars(reply) < PLAN_MIN_CHARS:
        reasons.append(PLAN)
    labels = tuple(label for label in map(missing_cost, choices) if label)
    if labels:
        reasons.append(COST)
    return Bounce(tuple(reasons), labels) if reasons else None
