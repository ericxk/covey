"""Checks that a memory write's proof is the owner's words (WAVE12 C8): the only maker of core/memory_gate.py ``Proven``
(tests/test_structure.py MemoryWriteTest), in the app layer, where who is served is known (app/access.py).

- ``by_click``: the owner's own click (a card's, the web page's) proves itself: app/access.py ``is_owner``.
- ``prove``: a Proof of a quote in a turn (T908 M3a: 记忆自己长, a checkpoint's memory, the butler's memory_save): a run of one
  message he said to it himself, whitespace aside (``owner_rows``). What was said is read of one place, the turn's and its
  supplements' ``spoken`` (core/spoken.py), written where each message came in; never out of a text the Bridge or a model
  worded (a forward, a quote, a question, a hand-on, an edit's heading). Anything else (no job, a quote that is not his)
  proves nothing: the write is then nobody's word but the writer's, never 你说的.

A record of a release before the field has only its text: ``old_words`` takes his words out of one where nothing else can be
in it, and gives none otherwise (a quote is then not proved, never somebody else's words taken for his).
"""
from __future__ import annotations

import re

from covey.core import spoken, turn_source
from covey.core.attachments import message_words
from covey.core.jobs import job_field, job_path, read_job_record
from covey.core.memory_gate import Proof, Proven, kept_to
from covey.core.message_ref import EDIT_HEAD, RECALL_HEAD

_SENTENCE = re.compile(r"[^。！？!?；;\n]*(?:[。！？!?；;]+|\n|$)")
# A line of a list: its mark (1. - （2） 一、 ①), or pushed in under the one above.
_LISTED = re.compile(r"\s+\S|[-*+]\s|[•·①-⑳]|[（(]?\d{1,2}[.、)）](?!\d)|[一二三四五六七八九十]+、")
# What a text with other people's words in it says of them: a merged forward's whole (feishu/forward.py; the short form
# 「[合并转发 3 条]」 has none), a group's messages taken as one (app/app.py), the message quoted outside Feishu
# (app/channels/plain_presenter.py).
_OTHERS_TOO = re.compile(r"合并转发消息，共 \d+ 条记录|收到一条合并转发消息|同话题串连续消息（合并判定）|\[引用消息\]")


def by_click(access, open_id: str, via: str, *, question: str = "") -> Proven | None:
    """A Proven of the owner's level for a click by ``open_id`` through ``via`` when it is the owner's (``access.is_owner``);
    None for anybody else's, or when it cannot be told. ``question``: the token of the question card the click answered
    (its proof names it, so what is written of it keeps where the owner said it)."""
    try:
        owner = bool(open_id) and bool(access.is_owner(open_id))
    except Exception:  # noqa: BLE001 - not known to be his
        owner = False
    return Proven(Proof(via=str(via or ""), question=str(question or "")), turn_source.LEVEL_OWNER) if owner else None


def _squash(text) -> str:
    return "".join(str(text or "").split())


def said_in(quote, said) -> bool:
    """Whether ``quote`` (not empty) is a run of ``said``, whitespace aside."""
    quote = _squash(quote)
    return bool(quote) and quote in _squash(said)


def _headed(lines, head):
    """The lines of ``lines`` that the one at ``head``, which ends in a colon, may be said of too, each with whether it plainly
    is: the line right under it, or those of the list right under it, each one marked. An ordinary line after the list ends
    it. Not plain: past an empty line, or in a list with no marks."""
    count, first, listed, unbroken = 0, False, True, True
    for number in range(head + 1, len(lines)):
        if not lines[number].strip():
            unbroken = False
            continue
        marked, count = bool(_LISTED.match(lines[number])), count + 1
        first, listed = marked if count == 1 else first, listed and marked
        if not (listed or count == 1) and (first or not unbroken):
            return
        yield number, unbroken and (listed or count == 1)


def sentences_of(quote, text) -> str:
    """The whole sentences of ``text`` the ``quote`` is in, everywhere it is, a line each; '' when it is in none. A line that
    heads a list ("本专项的规矩：") comes with the lines of it (``_headed``): what it says of them is said of each. Where it is not
    plain that it means them, it comes only when it keeps them to a place: in doubt a rule is not 全局, and waits for his click."""
    wanted, whole = _squash(quote), _squash(text)
    if not wanted:
        return ""
    lines, spans, at = str(text).split("\n"), [], 0  # Of each sentence: where it is in ``whole``, its line, its words.
    for number, line in enumerate(lines):
        for piece in filter(str.strip, _SENTENCE.findall(line)):
            spans.append((at, at + len(_squash(piece)), number, piece.strip()))
            at = spans[-1][1]
    taken, start = set(), whole.find(wanted)
    while start >= 0:
        taken |= {index for index, (first, last, *_) in enumerate(spans) if first < start + len(wanted) and start < last}
        start = whole.find(wanted, start + 1)
    under = {spans[index][2] for index in taken}
    heads = {index for index, (_, _, number, piece) in enumerate(spans) if piece.endswith(("：", ":"))
             and any(line in under and (plain or kept_to(piece)) for line, plain in _headed(lines, number))}
    return "\n".join(spans[index][3] for index in sorted(taken | heads))


def old_words(job, state_dir=None) -> str:
    """The words of who sent the turn of ``job`` (a job or its record) of a release before ``spoken``, out of its
    ``user_text``: of an answer's turn what he answered and added, once its question record (under ``state_dir``) tells them
    from the questions exactly; of a feedback the feedback and the notes he added. '' where his words cannot be told from the
    Bridge's or a model's: a hand-on, an edited or recalled message, a merged forward or quoted message, an answer the butler
    gave, or one whose questions are not found."""
    from covey.app.answers import ANSWER_START, DELEGATE_ANSWER, FEEDBACK_START, NOTE_SECTION, RELAYED_HEADS, SKIPPED, answer_parts
    from covey.app.turns.answer_cards import asked_questions

    said = str(job_field(job, "user_text"))
    if (turn_source.kind(job) == turn_source.HANDOVER or turn_source.via(job) == "butler" or _OTHERS_TOO.search(said)
            or said.lstrip().startswith((EDIT_HEAD, RECALL_HEAD))):
        return ""
    # What the butler or a lead sent on while it waited stands last (app/answers.py answer_message): theirs, to the end.
    said = re.split("|".join(rf"\n\n{head}" for head in RELAYED_HEADS.values()), said, maxsplit=1)[0]
    if said.startswith(FEEDBACK_START):
        first, *rest = NOTE_SECTION.split(said[len(FEEDBACK_START):])
        return "\n".join(filter(None, map(message_words, (first, *rest[1::2]))))
    if not said.lstrip().startswith(ANSWER_START):
        return message_words(said)  # Not an answer's: no question record to read (a topic's every turn is read when it is tidied).
    # A turn run again has an id of its own; its source still names the question.
    token = turn_source.origin(job).get("question", "")
    turn = "answer-" + token if token else str(job_field(job, "message_id"))
    asked = [text.replace("\r\n", "\n").strip() for text in asked_questions(state_dir, turn)] if state_dir is not None else []
    parts = answer_parts(said, asked)
    if not asked or [text for kind, text in parts if kind == "question"] != asked:
        return ""
    return "\n".join(text for kind, text in parts if kind in ("answer", "note") and text not in (SKIPPED, DELEGATE_ANSWER))


def turn_rows(state_dir, record) -> list:
    """Everything people said themselves to the turn of job ``record`` (core/spoken.py rows, whoever said them): what it began
    with, then the supplements its model took in (app/butler/butler_handoff.py ``took``). Not one it never read, which is
    a turn of its own or nobody's yet."""
    from covey.app.butler.butler_handoff import took

    rows = spoken.of(record)
    if rows is None:
        his = turn_source.level(record) == turn_source.LEVEL_OWNER and turn_source.behavior(record).owner_words
        rows = spoken.said(old_words(record, state_dir), str(record.get("sender_id") or ""),
                           str(record.get("message_id") or "")) if his else []
    return spoken.latest([*rows, *(row for delivery in took(state_dir, record) for row in delivery.get(spoken.FIELD) or ())])


def owner_rows(access, state_dir, record) -> list:
    """The rows of ``turn_rows`` the owner said (app/access.py ``owner_turn`` of who said each)."""
    chat, kept = str(record.get("chat_id") or ""), []
    for row in turn_rows(state_dir, record):
        try:
            if access.owner_turn(chat, str(row.get("by") or "")):
                kept.append(row)
        except Exception:  # noqa: BLE001 - not known to be his
            continue
    return kept


def prove(access, state_dir, proof: Proof, *, job_key: str = "") -> Proven | None:
    """The Proven of ``proof`` when the words it quotes are in one message the owner said to the turn of job ``job_key``
    (``owner_rows``): of his level, the job's message id its ``message_id`` (one ``proof`` names must be that one), the question
    the turn answered its ``question``, ``said`` the whole sentences the quote is in; None when there is no such job or
    ``proof.quote`` is not a run of his words."""
    record = read_job_record(job_path(state_dir, job_key)) if job_key and "/" not in job_key else None
    if record is None or not _squash(proof.quote):
        return None
    message = str(record.get("message_id") or "")
    if proof.message_id and proof.message_id != message:
        return None
    said = [found for row in owner_rows(access, state_dir, record) if (found := sentences_of(proof.quote, row["text"]))]
    if not said:
        return None
    question = turn_source.origin(record).get("question", "")  # The question the turn answered, as its source says.
    return Proven(Proof(message_id=message, question=question if proof.question in ("", question) else "", quote=proof.quote,
                        via=proof.via), turn_source.LEVEL_OWNER, said="\n".join(said))
