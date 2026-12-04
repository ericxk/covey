"""问题分流的记录和开关 (docs/projects.md 专项的问题分流, COVEY_PROJECT_TRIAGE=1): what a question record says about being held for a
project's lead, and the switch. A member topic's choice question can be kept from the owner for ``DEADLINE`` seconds while the
lead answers it from the project's memory or hands it back; the record's ``triage`` field is the whole of it, and nothing else
about the question changes (its ``status`` stays ``pending``, so nothing that reads questions sees a new state).

``triage`` = {state, at, deadline, project, receipt, why, by, answering}. ``state`` moves only along TRIAGE_TRANSITIONS
(AGENTS.md rule 4): held → answered_by_lead | escalated, both final. Pure; the questions' own file is written by
app/project/triage.py, under the question lock.

Switch off, no record has the field and every function here says "not held". With 话题优先 on (COVEY_TOPIC_FIRST=1) the
switch is off unless COVEY_PROJECT_TRIAGE is set on (``enabled``)."""
from __future__ import annotations

from covey.core import projects, topic_first
from covey.core.process_env import env_flag

ENV = "COVEY_PROJECT_TRIAGE"  # Off unset while 话题优先 is on (COVEY_TOPIC_FIRST); on unset when 话题优先 is off; 0/off/false/no: off.
DEADLINE = 60  # Seconds a question is held for the lead before it goes to the owner.
ANSWERING = 60  # Seconds an answer the lead is sending is left alone by the timeout.
HELD, ANSWERED, ESCALATED = "held", "answered_by_lead", "escalated"
TRIAGE_TRANSITIONS = {HELD: {ANSWERED, ESCALATED}, ANSWERED: set(), ESCALATED: set()}
STATES = frozenset(TRIAGE_TRANSITIONS)


def enabled() -> bool:
    """Whether 专项 and COVEY_PROJECT_TRIAGE are on (read on every call). Unset it is on, but off while 话题优先 is on
    (core/topic_first.py, T993: a member topic asks the owner itself); set, it says."""
    return projects.enabled() and env_flag(ENV, not topic_first.enabled())


def handed_value(environ=None) -> str:
    """What the Bridge hands a lead's MCP server as COVEY_PROJECT_TRIAGE (core/butler.py mcp_config), so that its tool list
    (core/butler_tool_specs.py lead_tools, which reads it with on as the default) says what ``enabled`` says: the value set,
    stripped; "0" when it is unset and 话题优先 is on; '' (not handed on) otherwise, as before."""
    from covey.core import env as cenv

    raw = cenv.get(ENV, None, environ)
    if raw is not None:
        return raw.strip()
    return "0" if topic_first.enabled(environ) else ""


def of(record) -> dict:
    """The record's ``triage`` field, {} when it has none (or an invalid one)."""
    found = record.get("triage") if isinstance(record, dict) else None
    return found if isinstance(found, dict) and found.get("state") in STATES else {}


def state(record) -> str:
    return of(record).get("state", "")


def held(record) -> bool:
    """Whether the question is kept from the owner for the lead: pending, and held."""
    return isinstance(record, dict) and record.get("status", "pending") == "pending" and state(record) == HELD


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
