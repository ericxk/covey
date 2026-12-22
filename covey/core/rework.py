"""返工和用户纠正的规则 (docs/projects.md 返工记录): what a line of a project's rework log says, the reasons it may name, when a
problem has come back often enough to ask for a check against it (防错), and what that check must name. Plain functions of
the lines; the log itself is read and written by core/project_checklist.py (``note_rework``, ``rework_log``).

- A line (``Rework``) is one of two, told apart by ``source``: a hand-on of the lead's to a topic already at it (LEAD, with
  project_topic_send's ``reuse``), or a correction of the owner's own words (OWNER, app/project/corrections.py). Both name a
  ``reason`` of REASONS and the ``entry`` it showed at. A line from before has neither and reads so (NOT_NOTED): nothing is
  worked out for it afterwards.
- ``reuse``: RETURNED (rework, fix) is work that came back and must say why; same_change goes on with work not landed yet;
  REVIEW hands a finished change to its reviewer again and ROUTINE goes on with a patrol, neither of them rework.
- 防错 (``guard_of``) is asked in three cases only, never at a reason's second time alone (in two weeks of one project's log
  every reason had come up twice within a day, so that one would always ring): a topic's THIRD return, one reason at one
  entry again, and the owner naming a problem fixed before. The topic's 完成标准 then get GUARD_LINE, whose evidence must name
  a test, a check, or why there is none (``guarded_by``). The words are not judged."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace

LEAD, OWNER = "lead", "owner"  # ``source``. A line from before has none and was the lead's.
REWORK, FIX, SAME_CHANGE, REVIEW, ROUTINE = "rework", "fix", "same_change", "review", "routine"
REUSE_WORDS = {REWORK: "返工", FIX: "纠偏", SAME_CHANGE: "续改没合入的改动", REVIEW: "请审查再看一轮（不算返工）",
               ROUTINE: "巡检、例行汇报按周期接着跑（不算返工）"}
REUSE = tuple(REUSE_WORDS)  # project_topic_send's ``reuse``.
RETURNED = frozenset({REWORK, FIX})
NOT_REWORK = frozenset({REVIEW, ROUTINE})
OTHER = "其他"
# The reasons and what each covers: ten found by reading two weeks of reviews and of the owner's corrections, and OTHER.
REASON_WORDS = {
    "漏边界": "判断条件漏了边界、状态或输入形态",
    "多处不一致": "同一规则多处各写一份，或只修了报错那处",
    "约定对不上": "前后端、新旧版本或跨仓库的约定对不上",
    "并发重启": "并发、先后顺序、重启或重试出的错",
    "吞错截断": "静默回退、吞掉错误或悄悄截断",
    "修出新错": "补修又带出新问题",
    "没真生效": "说做完了但没接上、没生效，状态或结果不对，或测试没走真实入口",
    "检查没跑全": "现成检查没跑全就交，或落后主干",
    "界面文案": "布局、交互、显示坏了，或文案看不懂",
    "没按约定": "说过、定过的没照做，该问的没问，用错模型或工具",
    OTHER: "以上都对不上，如响应慢",
}
REASONS = tuple(REASON_WORDS)
NOT_NOTED = "没记"  # What a line without a reason says.
ENTRY_CHARS = 40
NAMED_CHARS = 4
APPROACH_CHARS = 200
THIRD = 3  # A topic's returns from which each says what is done another way this time.
THIRD_RETURN, SAME_PLACE, FIXED_BEFORE = "third_return", "same_place", "fixed_before"  # ``guard_of``'s cases.
OWNER_DAYS = 7  # How long a problem the owner said was fixed before waits for the return that answers it.

GUARD_MARK = "防错："
GUARD_HOW = "“新加测试 test_…”“检查脚本 ….py”“不做，理由是……”"  # Each passes once filled in, none as it stands.
GUARD_LINE = GUARD_MARK + "依据照抄一种并填好：" + GUARD_HOW
GUARD_MISSING = "防错那条没认出测试、检查脚本或不做的理由，依据照抄一种并填好：" + GUARD_HOW
# What an evidence names a check by. A source file's name alone is none: that says what was changed, not what will catch it.
GUARD_NAMED = re.compile(r"""
    (?<![0-9A-Za-z_])test_[0-9A-Za-z_]+                                      # test_stop, test_stop.py
  | (?<![0-9A-Za-z_])(?:__)?tests?(?:__)?/[0-9A-Za-z_]                       # tests/stop, __tests__/stop.tsx
  | [0-9A-Za-z\-](?:_test|[.](?:test|spec))[.][a-z]+                         # stop_test.go, stop.spec.ts
  | (?<![0-9A-Za-z_])formal/[0-9A-Za-z_/\-]+[.]lean
  | (?<![0-9A-Za-z_])scripts/[0-9A-Za-z_/\-]*(?:check|verify|lint|smoke)[0-9A-Za-z_\-]*[.][a-z]+
  | [.](?:py|sh|[cm]?js|ts)\s+--(?:check|verify)\b                           # scripts/code_map.py --check
  | (?<![0-9A-Za-z_])(?:pytest|unittest)\s+[0-9A-Za-z_./\-]                  # The commands that run one.
  | (?<![0-9A-Za-z_])(?:go|cargo|npm|pnpm|yarn)\s+(?:run\s+)?(?:test|check|lint)\b
  | (?<![0-9A-Za-z_])test:[0-9A-Za-z_\-]+
    # "新加测试 StopTest", "检查脚本 tools/stop.py": any name written as one, when it is said to be a check.
  | (?:检查(?:脚本|命令)|(?:新?加|新增|补)了?(?:单元|回归)?测试)[\s：:`“"]*
    (?=[A-Za-z]*(?:[_./:0-9\-]|[a-z][A-Z]))[A-Za-z][0-9A-Za-z_./:\-]+[0-9A-Za-z](?![0-9A-Za-z_…])
""", re.VERBOSE)
# A refusal, and what says why beside it, before or after.
GUARD_REFUSED = re.compile(r"(?:不做|免做)(?=$|[\s，。；：、,.;:（(）)”\"的了])"
                           r"|(?:不|免|无需|没必要|不必|不用|不需要)(?:再|另外|额外|新|加|补|做|写){0,3}(?:防错|测试|检查|用例|单测)")
GUARD_WHY = re.compile(r"(?:理由|原因|因为|由于)\s*(?:是|在于|：|:)?\s*[^\s，。；：、,.;:…“”\"]{2,}"
                       r"|(?:纯|只|仅|上游|外部|没法|无法)[^\s，。；：、,.;:…“”\"]{2,}")


@dataclass(frozen=True)
class Rework:
    """One line of the log (the module's docstring). ``items``: the checklist items it is for (the one the call named, else
    those the topic is on); ``job``: the lead's turn, or the owner's; ``approach``: what is done another way this time;
    ``guard``: the ``guard_of`` case that asked for a check, '' none; ``again``: the owner says it was fixed or said before."""
    at: float
    topic: str
    items: tuple
    reuse: str
    job: str
    reason: str = ""
    entry: str = ""
    approach: str = ""
    source: str = LEAD
    again: bool = False
    guard: str = ""


def is_rework(row: Rework) -> bool:
    """Whether a line counts as rework: the lead's, for any ``reuse`` but NOT_REWORK, one from before with none too."""
    return row.source == LEAD and row.reuse not in NOT_REWORK


def reuse_words(before: int) -> str:
    """The values of ``reuse`` and what each is for, as a refusal of a send to a topic returned ``before`` times lists them,
    with all a return is to say, so that the next call is not refused for the rest."""
    needs = "reason、entry" + (f" 和 approach（这会是第 {before + 1} 次退回，写清这次换什么做法）" if before + 1 >= THIRD else "")
    return "；".join(f"{name} {words}" for name, words in REUSE_WORDS.items()) + f"。填 rework 或 fix 要同时写 {needs}"


def is_return(row: Rework) -> bool:
    return row.source == LEAD and row.reuse in RETURNED


def returns(rows, topic) -> int:
    """How many times ``topic``'s work came back, by the lines ``rows``."""
    return sum(1 for row in rows if row.topic == topic and is_return(row))


def entry_key(entry) -> str:
    """What two ``entry`` texts share when they name one place: letters and digits alone, folded."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", str(entry or "")).lower() if ch.isalnum())


def same_entry(one, other) -> bool:
    """Whether two ``entry`` texts name one place: the same, or one a part of the other when it says enough to
    (NAMED_CHARS: "停止按钮" and "网页的停止按钮", not "按钮")."""
    short, long = sorted((entry_key(one), entry_key(other)), key=len)
    return bool(short) and (short == long or len(short) >= NAMED_CHARS and short in long)


def same_place(row: Rework, other: Rework) -> bool:
    """Whether the two lines name one reason at one entry. OTHER names no cause, so two of it are not one problem."""
    return bool(row.reason) and row.reason != OTHER and row.reason == other.reason and same_entry(row.entry, other.entry)


def guard_of(rows, new: Rework) -> str:
    """Which case asks for a check against ``new`` coming back, '' for none; ``rows`` the lines before it. The owner's own
    line is not a time of its own for the lead's: the return that answers his complaint is the same event."""
    if new.source == OWNER:
        return FIXED_BEFORE if new.again or any(same_place(row, new) for row in rows) else ""
    if new.reuse not in RETURNED:
        return ""
    if returns(rows, new.topic) + 1 >= THIRD:
        return THIRD_RETURN
    if any(is_return(row) and same_place(row, new) for row in rows):
        return SAME_PLACE
    # The first return at the entry since the owner named it, within OWNER_DAYS (work on it may have gone to a new topic,
    # which is no return): that one answers him, a later one is counted as any.
    here = [row for row in rows if same_entry(row.entry, new.entry) and (is_return(row) or row.source == OWNER)]
    last = here[-1] if here else None
    waiting = last is not None and last.source == OWNER and last.guard and new.at - last.at <= OWNER_DAYS * 86400
    return FIXED_BEFORE if waiting else ""


def with_guard(row: Rework, case: str) -> Rework:
    return replace(row, guard=case)


def guard_words(case: str) -> str:
    """Why a check is asked, for the lead and the topic."""
    return {THIRD_RETURN: f"第 {THIRD} 次及以后被退回", SAME_PLACE: "同一原因在同一入口又出现",
            FIXED_BEFORE: "用户说的这个问题以前修过"}.get(case, "")


def guarded_by(evidence) -> bool:
    """Whether ``evidence`` names a test, a check or why there is none. What it says is not judged, and not every way to
    say it is known: GUARD_MISSING tells one that is."""
    said = str(evidence or "")
    return bool(GUARD_NAMED.search(said) or GUARD_REFUSED.search(said) and GUARD_WHY.search(said))


def is_guard(item) -> bool:
    return str(item or "").startswith(GUARD_MARK)


def top_reasons(rows, limit: int) -> tuple[list, int]:
    """([(reason, times)] of the returns among ``rows``, the most often first, ``limit`` at most; how many named none)."""
    counts = Counter(row.reason or NOT_NOTED for row in rows if is_return(row))
    missing = counts.pop(NOT_NOTED, 0)
    order = {reason: index for index, reason in enumerate(REASONS)}
    return sorted(counts.items(), key=lambda pair: (-pair[1], order.get(pair[0], len(order))))[:limit], missing
