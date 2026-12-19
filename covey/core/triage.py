"""问题分流的记录与状态机 (docs/projects.md 专项的问题分流): what a question record says about being held for a
project's lead. For a ``delegated`` member topic of an active managed project, a low-risk single-choice question is held
for ``DEADLINE`` seconds while the lead answers it from the project's memory or hands it back; the record's ``triage``
field is the whole of it, and nothing else about the question changes (its ``status`` stays ``pending``).

``triage`` = {state, at, deadline, project, receipt, why, by, answering}. ``state`` moves only along TRIAGE_TRANSITIONS
(AGENTS.md rule 4): held → answered_by_lead | escalated, both final. Pure; the questions' own file is written by
app/project/triage.py, under the question lock.

Always follows ``projects.enabled()`` with no separate feature switch.
"""
from __future__ import annotations

from covey.core import projects

DEADLINE = 120  # Seconds a question is held for the lead before it goes to the owner.
ANSWERING = 60  # Seconds an answer the lead is sending is left alone by the timeout.
HELD, ANSWERED, ESCALATED = "held", "answered_by_lead", "escalated"
# What the topic's model reads before a lead's answer (app/answers.py answer_message): the answer is headed 用户补充回答 as
# his own are, and the topic thanked him for a confirmation he never gave; the owner's card and the web page keep the
# 补充说明 (app/project/triage.py NOTE) and nothing of this.
LEAD_ANSWERED = ("这道题是专项负责人按专项记忆替用户答的，用户没有亲自点：这一轮由负责人推进，"
                 "收尾写明是负责人定的（如“负责人按专项规矩选了 B”），不对用户写“按你刚才的确认”。")
TRIAGE_TRANSITIONS = {HELD: {ANSWERED, ESCALATED}, ANSWERED: set(), ESCALATED: set()}
STATES = frozenset(TRIAGE_TRANSITIONS)


def enabled() -> bool:
    """问题分流随专项全员默认开启（无独立开关；仅对带负责人专项下 ``delegated`` 子话题的低危单选生效）。"""
    return projects.enabled()


def of(record) -> dict:
    """The record's ``triage`` field, {} when it has none (or an invalid one)."""
    found = record.get("triage") if isinstance(record, dict) else None
    return found if isinstance(found, dict) and found.get("state") in STATES else {}


def state(record) -> str:
    return of(record).get("state", "")


def held(record) -> bool:
    """Whether the question is kept from the owner for the lead: pending, and held."""
    return isinstance(record, dict) and record.get("status", "pending") == "pending" and state(record) == HELD


def answering(record, now) -> bool:
    """Whether the project's lead is currently submitting an answer to this held question."""
    found = of(record)
    stamp = float(found.get("answering") or 0)
    return found.get("state") == HELD and stamp > 0 and float(now) - stamp < ANSWERING


def expired(record, now) -> bool:
    """Whether a held question has waited past its deadline (and no answer of the lead's is on its way)."""
    found = of(record)
    if found.get("state") != HELD:
        return False
    if now - float(found.get("answering") or 0) < ANSWERING and found.get("answering"):
        return False
    return now >= float(found.get("deadline") or 0)


def moved(record, new, **fields) -> dict:
    """``record`` with its triage state ``new`` and ``fields`` added; ValueError for a move TRIAGE_TRANSITIONS does not have."""
    found = of(record)
    if new not in TRIAGE_TRANSITIONS.get(found.get("state", ""), ()):
        raise ValueError(f"无效的分流状态转换：{found.get('state')} → {new}")
    return {**record, "triage": {**found, **fields, "state": new}}
