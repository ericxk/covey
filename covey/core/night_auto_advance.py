"""夜间自动推进 (docs/usage.md 夜间自动推进): a topic's question card nobody answers in the quiet hours goes on with its
recommended options once the owner's wait is over. Off unless he turns it on in web settings (main-thread.json
``night_auto_advance``, its minutes: core/butler_settings.py); the night is his 夜间免打扰 (core/quiet_hours.py), no second one.

An allow list, never a guess from the words: only a card whose every question the asking turn marked ``night_auto`` true
(core/checkpoint.py NIGHT_AUTO_RULE, given to a topic's turn while the setting is on) goes on, and only when each is safe to pick
for (``refusal``): its options mark exactly one 推荐 (``recommended`` true, or the label's “（推荐）”; a multiple choice may mark
several, all picked), it is none of the five kinds the owner is always asked, by its words or its kind, nor owner_asked or
blocked (core/ask_kinds.py ``question_kind`` is ``other``), and it carries no approval (``deploy``, ``approval``, an option's
``grants_approval``) and no secret. A card's extra question (app/questions/question_dedup.py) is left unanswered.

- ``stamp``: when the record is saved (app/questions/native_questions.py register) in the quiet hours, a card that may go on gets
  ``auto_advance`` {at, wait, until}: it goes on at ``at`` (saved + wait), and only before ``until``, the end of the quiet hours
  it was asked in. Not stamped then, it never goes on, whatever the settings say later.
- ``on_show``: a card first shown well after it was saved (handed on by a project's lead, sent again) gets its whole wait from then.
- ``verdict``: what the Bridge's watcher (app/panels/night_auto_advance.py) does with a stamped pending card now; it drops the
  stamp of a card that may no longer go on (the setting turned off, the quiet hours over) and paints the card again.
- The answer is the Bridge's (app/answers.py: party ``bridge``, channel ``auto``, response_kind KIND, its 补充说明 NOTE): never the
  owner's word, never noted as his decision, never an approval (core/device_access.py, app/project/project_approvals.py take his
  own answer only).

Standard library and core modules only."""
from __future__ import annotations

import datetime
import re
from collections.abc import Iterable, Mapping

from covey.core import ask_kinds, look, project_gates, quiet_hours, waiting
from covey.core.state import epoch_seconds

FLAG = "night_auto"  # A question's: the asking turn allows it to go on unanswered at night.
RECORD = "auto_advance"  # A question record's: {at, wait, until} (epoch seconds, seconds, epoch seconds) while it may go on.
KIND = "night_auto"  # The answered record's response_kind.
FIELD = "_night_auto"  # The form the Bridge submits: its recommended options, as the Bridge's (app/answers.py submitted_answer).
CHANNEL = "auto"  # app/answers.py AnswerBy.channel of that answer.
HELD = "night_auto_held"  # Owner clicked 「先等我」 on a pending card: never auto-advance this card.
OVERRIDE_OF = "night_auto_override_of"  # Token of an auto-answered card replaced by 「改选」.
CONTROL = "night_auto_control"  # {stopped_at?, overridden_at?, override_token?} on an auto-answered card.
MAX_PER_TOPIC_PER_WINDOW = 1  # Hard cap: at most one night auto-advance per topic inside one quiet-hours window.
SLACK = 60  # A card shown within this of when it was saved keeps its time (the card already says it).
DUE, WAIT = "due", "wait"  # ``verdict``'s words for a card that goes on now and one that waits; anything else is why not.
NOTE = ("（夜间自动推进：用户{wait}没回，Bridge 按推荐项替他选的。不是用户本人的回答，不算同意或授权，也不写进长期决定；"
        "后面碰到要用户定的事照常问。）")
NOTE_PREFIX = "（夜间自动推进："

# Additional unattended-only guardrails (kept out of project_gates so question_dedup / lead rules stay unaffected).
UNATTENDED_WORDS = ("批量换配置", "合入主干", "合进主干", "合并到主干", "合到主干", "推到远端", "推送到远端")
UNATTENDED_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"(?:合入|合进|合并到?|合到)[^，。,;；\n]{0,8}?(?:main|master)\b",
    r"\bcovey\s+device\b",
    r"\btopics_switch\b",
))


def unattended_gate_hits(question: Mapping) -> list[str]:
    """Words or patterns in ``question`` that unattended night auto-advance must never pick automatically."""
    found: list[str] = []
    for text in project_gates.texts([dict(question)]):
        found.extend(word for word in UNATTENDED_WORDS if word in text)
        found.extend(match.group(0) for pattern in UNATTENDED_PATTERNS for match in pattern.finditer(text))
    return list(dict.fromkeys(found))


def minutes(settings) -> int:
    """The wait the owner set (core/butler_settings.py Settings.night_auto_advance); 0 when off or never set."""
    return settings.night_auto_advance or 0


def recommended(question) -> list:
    """The indexes of ``question``'s options marked 推荐 that an answer picks: exactly one for a single choice, one or more
    for a multiple choice; [] when there is none to pick (no options, none marked, several marked on a single choice)."""
    options = question.get("options") if isinstance(question, Mapping) else None
    if not isinstance(options, (list, tuple)):
        return []
    marked = [index for index, option in enumerate(options) if isinstance(option, Mapping)
              and (option.get("recommended") is True or look.RECOMMENDED_MARK.search(str(option.get("label") or "")))]
    several = question.get("multiple") is True or question.get("multiSelect") is True
    return marked if marked and (several or len(marked) == 1) else []


def _question_refusal(question) -> str:
    if not isinstance(question, Mapping) or question.get(FLAG) is not True:
        return "提问时没写明允许夜间自动推进"
    if question.get("isSecret"):
        return "要密钥"
    if ask_kinds.question_kind(question) != ask_kinds.OTHER:
        return "要用户本人定"
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    if ask_kinds.is_high_risk(question) or any(isinstance(o, Mapping) and "grants_approval" in o for o in options):
        return "是授权题"
    if project_gates.hits([dict(question)]) or unattended_gate_hits(question):
        return "涉及需用户本人确认的操作"
    if not recommended(question):
        return "没有唯一的推荐项"
    return ""


def refusal(record) -> str:
    """Why the question card ``record`` may not go on by itself ('' when it may): each of its questions marked ``night_auto``
    by the asking turn and safe to pick for (this module's docstring)."""
    if not isinstance(record, Mapping):
        return "没有题目"
    if record.get(HELD) is True:
        return "用户已暂停本题自动推进"
    if record.get(OVERRIDE_OF):
        return "改选重发的问题卡不自动推进"
    questions = record.get("questions")
    if not isinstance(questions, (list, tuple)) or not questions:
        return "没有题目"
    return next((why for why in map(_question_refusal, questions) if why), "")


def picks(record) -> dict:
    """The form fields of ``record``'s recommended options, as a click on them sends (app/answers.py form_answers): one
    option's index per question, a list of them for a multiple choice. Only for a card ``refusal`` allows."""
    fields = {}
    for index, question in enumerate(record["questions"]):
        marked = [str(i) for i in recommended(question)]
        several = question.get("multiple") is True or question.get("multiSelect") is True
        fields[f"option_{index}"] = marked if several else marked[0]
    return fields


def stamp(record, settings, now, window_count: int = 0) -> dict:
    """{RECORD: {at, wait, until}} for a question card saved at ``now`` that may go on (``refusal``) while the setting is on and
    ``now`` is in the quiet hours (``settings``: the butler's, already read), with its wait over before they end and topic still
    under MAX_PER_TOPIC_PER_WINDOW; {} else."""
    wait = minutes(settings) * 60
    if not wait or window_count >= MAX_PER_TOPIC_PER_WINDOW or refusal(record):
        return {}
    until = quiet_hours.ends(now, settings=settings)
    if until is None or now + wait >= until:
        return {}
    return {RECORD: {"at": now + wait, "wait": wait, "until": until}}


def topic_window_count(records: Iterable[Mapping], topic_id: str, win_start: float, win_end: float) -> int:
    """How many times ``topic_id`` was already auto-answered inside quiet window ``[win_start, win_end)``."""
    if not topic_id:
        return 0
    count = 0
    for row in records:
        if not isinstance(row, Mapping) or row.get("topic_id") != topic_id or not auto_answered(row):
            continue
        at = epoch_seconds(row.get("answered_at"))
        if at is not None and win_start <= at < win_end:
            count += 1
            continue
        found = plan(row)
        if found is not None and (win_start <= found["at"] < win_end or abs(found["until"] - win_end) < 60.0):
            count += 1
    return count


def control(record) -> dict:
    """The post-auto-advance control metadata ({stopped_at?, overridden_at?, override_token?}) on ``record``."""
    found = record.get(CONTROL) if isinstance(record, Mapping) else None
    return dict(found) if isinstance(found, Mapping) else {}


def override_notice() -> str:
    """Prefix added to the model prompt when the owner overrides an earlier night auto-advance pick."""
    return "原夜间自动推进的推荐项已撤回，请先核查上一步未完成或已落盘的改动，再按以下用户亲自选择的方案继续："


def plan(record) -> dict | None:
    """``record``'s {at, wait, until} while it may go on; None for none (never stamped, dropped, or written by hand wrong)."""
    found = record.get(RECORD) if isinstance(record, Mapping) else None
    if not isinstance(found, Mapping) or not all(isinstance(found.get(k), (int, float)) for k in ("at", "wait", "until")):
        return None
    return dict(found)


def dropped(record) -> dict:
    """``record`` without its stamp: the card no longer goes on by itself."""
    return {key: value for key, value in record.items() if key != RECORD}


def on_show(record, now) -> dict:
    """``record`` as it is shown at ``now``: a stamped card shown more than SLACK after it would have had its whole wait gets
    it from now (its ``at`` moved), or loses its stamp when that runs past its quiet hours; else ``record`` itself."""
    found = plan(record)
    if found is None or record.get("status", "pending") != "pending":
        return record
    at = now + found["wait"]
    if at <= found["at"] + SLACK:
        return record
    return {**record, RECORD: {**found, "at": at}} if at < found["until"] else dropped(record)


def verdict(record, settings, now) -> str:
    """What the watcher does with the stamped pending ``record`` at ``now`` (``settings``: the butler's): DUE, it goes on now; WAIT,
    not yet (its wait is not over, or the owner does not see it yet: held for a project's lead, its card not sent); else why it
    no longer may, and its stamp is dropped. "The owner sees it" is the 等你 test every reader takes (core/waiting.py
    ``asks_owner``: the web page shows it too)."""
    found = plan(record)
    if found is None or record.get("status", "pending") != "pending":
        return "没有待推进的安排"
    if not minutes(settings):
        return "夜间自动推进已关闭"
    if now >= found["until"] or not quiet_hours.quiet(now, settings=settings):
        return "夜间免打扰时段已过"
    why = refusal(record)
    if why:
        return why
    if not waiting.classify_question(record).asks_owner:
        return WAIT
    return DUE if now >= found["at"] else WAIT


def clock(at) -> str:
    """"03:20": the time ``at`` (epoch seconds) in the quiet hours' zone."""
    return datetime.datetime.fromtimestamp(at, quiet_hours.ZONE).strftime("%H:%M")


def wait_words(wait) -> str:
    """"10 分钟": a wait in seconds as the owner set it (whole minutes)."""
    return f"{max(1, round(int(wait) / 60))} 分钟"


def hint(record) -> str:
    """The open card's grey line while it may go on (or after the owner paused it); '' for none."""
    if not isinstance(record, Mapping) or record.get("status", "pending") != "pending":
        return ""
    if record.get(HELD) is True:
        return "已暂停本题夜间自动推进，会一直等你回复"
    found = plan(record)
    if found is None:
        return ""
    return f"夜间自动推进：{clock(found['at'])} 前没人回，就按推荐项继续"


SETTLED = "夜间已自动推进"  # A card it answered, in its title and the line under the question (cards/question_cards.py).


def settled_title_phrase(record) -> str:
    """Short title suffix on a card answered by night auto-advance (reflecting stop / override when acted on)."""
    state = control(record)
    if state.get("overridden_at"):
        return "原夜间自动推进已撤回，已发新卡改选"
    if state.get("stopped_at"):
        return "已停掉夜间自动推进"
    return SETTLED


def settled_words(record) -> str:
    """What a card it answered says to the owner of how."""
    state = control(record)
    if state.get("overridden_at"):
        return "原夜间自动推进的推荐项已撤回，请在新发的问题卡上重新选择"
    if state.get("stopped_at"):
        return "已停掉这次夜间自动推进的续跑；如需继续，直接在话题里说明"
    found = plan(record)
    waited = f"夜里 {wait_words(found['wait'])}没人回" if found else "夜里没人回"
    return waited + "，已按推荐项自动推进：不算你同意，也不写进长期决定"


def note(record) -> str:
    """The 补充说明 the Bridge's answer carries (NOTE): what the topic's next turn and the owner read of who answered."""
    found = plan(record)
    return NOTE.format(wait=" " + wait_words(found["wait"]) if found else "")


def auto_answered(record) -> bool:
    """Whether ``record`` was answered by 夜间自动推进."""
    return isinstance(record, Mapping) and record.get("response_kind") == KIND
