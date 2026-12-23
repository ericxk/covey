"""Writing a turn's checkpoint for ``covey checkpoint`` (core/checkpoint_cli.py): what the model gives is merged into the
file, each field the Bridge reads is checked by the rules it reads it with, and the file is replaced whole.

The Bridge reads a checkpoint leniently (core/checkpoint.py checkpoint_steps and normalize_questions, core/revisits.py
wanted, app/turns/turn_images.py wanted): a second doing reads todo, a question without words is dropped, a check written
as a shell line falls back to the clock, and the model never hears of it. Here the same slips are told while the turn
can still fix them: whatever would make the Bridge do other than the model meant is an error and nothing is written; what
it only cuts or tidies is a note. The file stays the one contract (its path and its JSON shape): the Bridge's readers do
not know who wrote it, and one written by hand reads as before. The fields the Bridge writes itself (``BRIDGE_FIELDS``)
are kept as they are and may not be given.

Only the fields a call gives are checked (``checked``): a slip left in another field by an earlier hand-written file
does not stop the next write. ``card_errors`` is also how a lead's ``project_ask`` checks its questions
(app/project/project_tools.py), so a card is judged one way wherever it is asked.

Pure but for ``read`` and ``write``; standard library and core only, so another entry (an MCP tool) can use it too.
"""
from __future__ import annotations

import errno
import json
import math
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from covey.core import (ask_kinds, criteria, decision_pack, limits, night_auto_advance, question_gate, revisit_checks,
                        revisits, rework, shown_images, state_router, topic_gist, ui_samples)
from covey.core.checkpoint import (ACCEPTANCE_CHARS, ACCEPTANCE_FIELDS, DELIVERY_CHARS, DELIVERY_FIELDS, MAX_CHECKPOINT_BYTES,
                                   MAX_STEPS, STEP_STATES, STEP_TITLE_CHARS, checkpoint_steps, needs_owner, normalize_questions,
                                   shaped_option, step_words)
from covey.core.look import is_recommended
from covey.core.state import atomic_write_bytes, ensure_private_dir

# Written by the Bridge into a turn's checkpoint (core/turn_index.py reads them as the Bridge's): a model may not give
# them, and a write keeps them as they were.
BRIDGE_FIELDS = ("saved_user_answers", "origin", "bridge_preflight")
LISTS = ("completed", "artifacts", "external_tasks")  # What ``add`` appends to.
ASK_MAX = limits.ASK_MAX  # Questions on one card.
# The fields the Bridge reads and the JSON type each must have (a tuple: any of them). Any other field is kept and noted.
TYPES = {
    "phase": str, "next_step": str, "question": str, "updated_at": str, "collab_gap": str,
    "completed": list, "artifacts": list, "external_tasks": list, "steps": list, "questions": list, "show_images": list,
    "memory_used": list, "memory": list, "memory_void": list, "remember": list, "criteria": list, "send_as_owner": list,
    "requires_user": bool, "unchanged": bool, "no_reply": bool, "notify_user": bool,
    "delivery": dict, "acceptance": dict, "revisit": dict,
    "topic_gist": (dict, str), "ask_butler": (dict, str), "ask_lead": (dict, str),
    "collab_ask": (dict, list), "repo_purposes": (dict, list),
}
TYPE_WORDS = {str: "文字", list: "列表", bool: "布尔值（true 或 false）", dict: "对象"}


@dataclass
class Result:
    """A checkpoint after one call: ``data`` to write when there are no ``errors``; ``notes`` are told either way."""

    data: dict
    errors: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def question_error(raw, index, strict=False) -> str:
    """What is wrong with question ``index`` (from 1) of a card, '' when nothing. ``strict``: a lead's ``project_ask``, whose
    questions need an id and a kind and whose card it builds itself; else a checkpoint's, which the Bridge reads as
    core/checkpoint.py normalize_questions does (an id made when missing, a kind judged from the words when left out), so
    only what that drops or misreads is wrong."""
    where = f"第 {index} 题"
    if not isinstance(raw, dict):
        return f"{where}要是一个对象（id、question、kind…）"
    words = raw.get("question")
    worded = isinstance(words, str) and bool(words.strip())
    if strict and (not " ".join(str(raw.get("id") or "").split()) or not worded):
        return f"{where}要有 id 和 question"
    if not worded:
        return f"{where}要有 question（完整问题）"
    kind = raw.get("kind")
    if (strict or kind is not None) and kind not in ask_kinds.QUESTION_KINDS:
        return f"{where}的 kind 只能是 {'、'.join(ask_kinds.QUESTION_KINDS)} 之一"
    pack_errors = decision_pack.validate_fields(raw, where)
    if pack_errors:
        return pack_errors[0]
    options = raw.get("options")
    if strict:
        if isinstance(options, list):
            for number, option in enumerate(options, 1):
                if isinstance(option, dict) and ui_samples.FIELD in option:
                    bad_sample = ui_samples.option_sample_error(option.get(ui_samples.FIELD), f"{where}的第 {number} 个选项")
                    if bad_sample:
                        return bad_sample
        return ""
    if raw.get("isSecret"):
        return f"{where}要的是密钥：问题卡不收密钥，请用户自己配好"
    if raw.get("multiple") not in (None, True, False):
        return f"{where}的 multiple 要是 true 或 false"
    if options is None:
        return ""
    if not isinstance(options, list):
        return f"{where}的 options 要是列表"
    unlabelled = [str(number) for number, option in enumerate(options, 1) if shaped_option(option) is None]
    if unlabelled:
        return f"{where}的第 {'、'.join(unlabelled)} 个选项没有 label"
    for number, option in enumerate(options, 1):
        if isinstance(option, dict) and ui_samples.FIELD in option:
            bad_sample = ui_samples.option_sample_error(option.get(ui_samples.FIELD), f"{where}的第 {number} 个选项")
            if bad_sample:
                return bad_sample
    return ""


def card_errors(questions, strict=False) -> list[str]:
    """What is wrong with the questions of one card, each reason once, in the order a reader fixes them: none at all, more
    than ASK_MAX, each question's own (``question_error``), ids given twice. [] when nothing."""
    if not isinstance(questions, list) or not questions:
        return ["questions 不能为空：至少一题"]
    errors = [f"一次最多问 {ASK_MAX} 题：合并或删掉不急的"] if len(questions) > ASK_MAX else []
    errors += [why for why in (question_error(raw, index, strict=strict) for index, raw in enumerate(questions, 1)) if why]
    ids = [" ".join(str(raw["id"]).split()) for raw in questions if isinstance(raw, dict) and raw.get("id") is not None]
    ids = [given for given in ids if given]  # One left out (or only blanks) gets q<n> from the Bridge, never a repeat.
    if len(set(ids)) != len(ids):
        errors.append("这几题的 id 有重复")
    return errors


def _card(questions) -> tuple[list, list]:
    """(errors, notes) of a checkpoint's ``questions``: ``card_errors``; then, on the card as the Bridge shapes it
    (core/checkpoint.py normalize_questions: a string option or one with ``text``/``title`` is a ``label`` one), what it
    would send back or ignore: a small choice whose recommended option says no cost (core/question_gate.py, which
    app/turns/question_bounce.py runs on the same shaped card); a ``night_auto`` the 托管 would not take
    (core/night_auto_advance.py refusal: each question marked, a blocked one only alone on its card). A single choice
    without exactly one recommended option first is a note, and so is a small, undoable one the turn should have done as
    recommended (core/question_gate.py ``small_choice``): only a note, so a turn that means to ask it still can (with its
    cost, as any low-risk choice), and the turn's end sends the card back for it once."""
    errors = card_errors(questions)
    if errors:
        return errors, []
    shaped = normalize_questions(questions, "")  # card_errors let through only questions it keeps, so none is dropped.
    notes = []
    # Each choice the gate looks at, in the card's order. A small one goes back at the turn's end to be taken off the card,
    # not for its cost; written here without one it is refused all the same, as it always was, so one the turn still keeps
    # says what not taking it costs.
    costs = [label for question in shaped if question_gate.looked_at(question)
             for label in (question_gate.missing_cost(question),) if label]
    if costs:
        shown = "、".join(f"“{label}”" for label in costs)
        errors.append(f"推荐项{shown}没写不选它的代价：在它的 description 或这题的 cost 补一句不选会怎样；"
                      "能撤回的小事直接按推荐做，从问题里拿掉")
    flags = [question.get(night_auto_advance.FLAG) for question in shaped]
    marked = [index for index, flag in enumerate(flags, 1) if flag is True]
    if marked and len(marked) < len(shaped):
        errors.append(f"只有第 {'、'.join(map(str, marked))} 题标了 night_auto：几道题的卡要每道都标才会自动推进，补齐或都去掉")
    for index, (question, flag) in enumerate(zip(shaped, flags), 1):
        if flag not in (None, False, True):
            errors.append(f"第 {index} 题的 night_auto 要是 true")
        elif flag is True:
            blocked = ask_kinds.declared(question) == ask_kinds.BLOCKED
            why = ("卡住才问的题只有单独一张卡时才能标" if blocked and len(shaped) > 1
                   else night_auto_advance.question_refusal(question, blocked))
            if why:
                errors.append(f"第 {index} 题标了 night_auto，但{why}，不会自动推进：改好或去掉 night_auto")
        if question_gate.small_choice(question):
            notes.append(f"第 {index} 题是能撤回的小事：直接按推荐做、从问题里拿掉，在最终回复里写一句选了哪个、怎么改回；"
                         "确实错了代价高的在 context 写清后果，用户明说要他定的 kind 写 owner_asked；留着的话这一轮结束时会先退回一次")
        options = question.get("options")
        if question.get("multiple") is True or not options:
            continue
        recommended = [number for number, option in enumerate(options) if is_recommended(option)]
        if len(recommended) != 1:
            notes.append(f"第 {index} 题是单选题，{'没有' if not recommended else '有几个'}推荐项：推荐项 label 末加“（推荐）”，一题只标一个")
        elif recommended[0] != 0:
            notes.append(f"第 {index} 题的推荐项不在第一个：推荐项排第一")
    return errors, notes


def _items(name, value) -> tuple[list, list]:
    """(errors, notes) of a list ``add`` appends to: completed and artifacts are lines of text, an artifact an absolute path
    (one not there is a note); an external task is text or an object."""
    errors, notes = [], []
    for index, item in enumerate(value, 1):
        if name == "external_tasks":
            if not isinstance(item, (str, dict)):
                errors.append(f"第 {index} 条要是文字或对象")
        elif not isinstance(item, str) or not item.strip():
            errors.append(f"第 {index} 条要是一行文字")
        elif name == "artifacts" and not os.path.isabs(item):
            errors.append(f"第 {index} 条（{item}）要是绝对路径")
        elif name == "artifacts" and not os.path.exists(item):
            notes.append(f"{item} 现在还不存在")
    return errors, notes


def _steps(value) -> tuple[list, list]:
    """(errors, notes) of ``steps`` as core/checkpoint.py checkpoint_steps reads them: more than MAX_STEPS, an item without a
    title, an unknown state and a second doing are errors (the card would show other than meant); a long title a note."""
    errors, notes, doing = [], [], []
    if len(value) > MAX_STEPS:
        errors.append(f"最多 {MAX_STEPS} 步，现在 {len(value)} 步")
    for index, item in enumerate(value, 1):
        if not isinstance(item, dict) or not isinstance(item.get("title"), str) or not item["title"].strip():
            errors.append(f'第 {index} 步要写成 {{"title":"短语","state":"todo"}}')
            continue
        state = item.get("state", "todo")
        if not isinstance(state, str) or state.strip().lower() not in STEP_STATES:
            errors.append(f"第 {index} 步的 state 只能是 {'、'.join(STEP_STATES)}")
        elif state.strip().lower() == "doing":
            doing.append(str(index))
        if len(" ".join(item["title"].split())) > STEP_TITLE_CHARS:
            notes.append(f"第 {index} 步的标题超过 {STEP_TITLE_CHARS} 字，卡片上会截短")
    if len(doing) > 1:
        errors.append(f"第 {'、'.join(doing)} 步都是 doing：同时只能有一个（改状态用 covey checkpoint step）")
    return errors, notes


def _delivery(value) -> tuple[list, list]:
    errors, notes = [], []
    for name, item in value.items():
        if name not in DELIVERY_FIELDS:
            notes.append(f"只认 {'、'.join(DELIVERY_FIELDS)}，{name} 不显示")
        elif name == "commit" and isinstance(item, list):
            if not all(isinstance(one, str) for one in item):
                errors.append("commit 写成列表时每一项要是提交号文字")
        elif isinstance(item, bool) or not isinstance(item, (str, int, float)):
            errors.append(f"{name} 要是文字")
        elif len(str(item)) > DELIVERY_CHARS:
            notes.append(f"{name} 超过 {DELIVERY_CHARS} 字，卡片上会截短")
    return errors, notes


def _acceptance(value) -> tuple[list, list]:
    errors, notes = [], []
    for name, item in value.items():
        if name not in ACCEPTANCE_FIELDS:
            notes.append(f"只认 {'、'.join(ACCEPTANCE_FIELDS)}，{name} 不显示")
        elif name == "passed":
            if not isinstance(item, bool):
                errors.append("passed 要是布尔值 true 或 false")
        elif not isinstance(item, str):
            errors.append(f"{name} 要是文字")
        elif len(" ".join(item.split())) > ACCEPTANCE_CHARS[name]:
            notes.append(f"{name} 超过 {ACCEPTANCE_CHARS[name]} 字，卡片上会截短")
    has_card = any(isinstance(value.get(name), str) and value[name].strip() for name in ("what", "how"))
    if not has_card and not isinstance(value.get("passed"), bool):
        notes.append("没写 what 也没写 how，卡片上不显示验收")
    return errors, notes


def _images(value) -> tuple[list, list]:
    """(errors, notes) of ``show_images``: each a path or {"path", "note", "urgent"} that core/shown_images.py ``problem``
    passes, ``urgent`` true or false, at most MOST of them."""
    errors = [f"一次最多 {shown_images.MOST} 张，现在 {len(value)} 张"] if len(value) > shown_images.MOST else []
    for index, entry in enumerate(value, 1):
        if isinstance(entry, dict):
            raw = entry.get("path")
            if entry.get("urgent") not in (None, True, False):
                errors.append(f"第 {index} 张的 urgent 要是 true 或 false")
        else:
            raw = entry
        why = shown_images.problem(raw)
        if why:
            errors.append(f"第 {index} 张（{raw}）{why}" if isinstance(raw, str) and raw.strip() else f"第 {index} 张{why}")
    return errors, []


def _revisit(value) -> tuple[list, list]:
    """(errors, notes) of ``revisit`` as core/revisits.py wanted reads it: minutes that are no number (the revisit would not
    be set) and a check core/revisit_checks.py parse refuses (it would wait by the clock) are errors, its words; minutes
    out of range are kept within it, a note."""
    errors, notes = [], []
    minutes = value.get("minutes")
    try:
        number = float(minutes) if not isinstance(minutes, bool) else math.nan
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        errors.append("minutes 要是分钟数")
    elif not revisits.MIN_MINUTES <= number <= revisits.MAX_MINUTES:
        bound = revisits.MIN_MINUTES if number < revisits.MIN_MINUTES else revisits.MAX_MINUTES
        notes.append(f"minutes 按 {bound} 算（{revisits.MIN_MINUTES} 到 {revisits.MAX_MINUTES} 分钟）")
    if not " ".join(str(value.get("look") or "").split()):
        notes.append("没写 look：回来时不知道看什么")
    if value.get("check") is not None:
        why = revisit_checks.parse(value["check"])
        if isinstance(why, str):
            errors.append(f"check 写错了，不会生效：{why}")
    return errors, notes


def _gist(value) -> tuple[list, list]:
    gist = topic_gist.parse(value)
    if not gist:
        return ["没有 essence（本质）"], []
    return ([] if gist.get("goal") else ["没有 goal（现在的目标）"]), []


def _ask(value) -> tuple[list, list]:
    """``ask_butler`` and ``ask_lead``: the thing to do in ``ask`` (app/butler/butler_asks.py drops one without)."""
    words = value if isinstance(value, str) else value.get("ask")
    return ([] if isinstance(words, str) and words.strip() else ["要写 ask（要办的事）"]), []


def _rows(*names):
    """A check that each entry of a field (one object, or a list of them) is an object with ``names`` filled in."""
    def check(value):
        rows = [value] if isinstance(value, dict) else value
        bad = [str(index) for index, row in enumerate(rows, 1)
               if not isinstance(row, dict) or any(row.get(name) in (None, "") for name in names)]
        return ([f"第 {'、'.join(bad)} 条要是对象" + (f"，写上 {'、'.join(names)}" if names else "")] if bad else []), []
    return check


CHECKS = {
    "completed": lambda value: _items("completed", value),
    "artifacts": lambda value: _items("artifacts", value),
    "external_tasks": lambda value: _items("external_tasks", value),
    "steps": _steps,
    "questions": _card,
    "delivery": _delivery,
    "acceptance": _acceptance,
    "show_images": _images,
    "revisit": _revisit,
    "topic_gist": _gist,
    "ask_butler": _ask,
    "ask_lead": _ask,
    "collab_ask": _rows("to", "question"),
    "send_as_owner": _rows(),
    "repo_purposes": _rows("path", "note"),
    "memory_used": lambda value: ([] if all(isinstance(item, str) for item in value) else ["每一项要是短码文字"], []),
}


def type_words(name) -> str:
    """The JSON type field ``name`` of TYPES must have, in words: "列表", "对象或列表"."""
    want = TYPES[name]
    return "或".join(TYPE_WORDS[kind] for kind in (want if isinstance(want, tuple) else (want,)))


def checked(data, touched, now, errors=()) -> Result:
    """``data`` (the merged checkpoint) with ``updated_at`` set to ``now``, its ``touched`` fields checked (``CHECKS``,
    ``TYPES``), whether it asks what it says it waits for (``requires_user``), and its size. ``errors``: found before."""
    found, notes = list(errors), []
    for name in touched:
        if name in BRIDGE_FIELDS or name == "updated_at" or name not in data:
            continue
        value = data[name]
        if name not in TYPES:
            notes.append(f"{name}：Bridge 不读这个字段，照写了")
            continue
        if not isinstance(value, TYPES[name]):
            found.append(f"{name}：要是{type_words(name)}")
            continue
        if name in CHECKS:
            more, said = CHECKS[name](value)
            found += [f"{name}：{why}" for why in more]
            notes += [f"{name}：{why}" for why in said]
    asked = data.get("questions") not in (None, [])
    if "questions" in touched and asked and data.get("requires_user") is not True:
        found.append("questions：写了题目但 requires_user 不是 true，Bridge 不会出卡：出问题卡用 covey checkpoint ask")
    if {"requires_user", "question", "questions"} & set(touched) and data.get("requires_user") is True \
            and not needs_owner(data) and not found:
        found.append("requires_user：写了 true 但没有要问的：出问题卡用 covey checkpoint ask")
    data = {**data, "updated_at": now}
    if not found:
        try:
            size = len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        except ValueError:  # NaN or Infinity, which no JSON reader but Python's takes.
            found.append("检查点里有 NaN 或 Infinity：JSON 里不能写，换成数字或文字")
        else:
            if size > MAX_CHECKPOINT_BYTES:
                found.append(f"整份检查点超过 {MAX_CHECKPOINT_BYTES // 1024} KB：长内容写进文件，登记进 artifacts")
    return Result(data, tuple(dict.fromkeys(found)), tuple(dict.fromkeys(notes)))


def merged(current, patch, now) -> Result:
    """``covey checkpoint set``: ``patch`` (a JSON object) over ``current``, a null value taking its field away; the
    Bridge's own fields as they were. ``questions`` set to [] while ``requires_user`` is false takes the card away, its
    summary ``question`` with it: how a turn drops the last question it was told to do as recommended
    (core/question_gate.py SMALL). ``covey checkpoint ask`` still wants one question at least."""
    if not isinstance(patch, dict):
        return Result(current, ('要写成一个 JSON 对象，如 {"phase":"…"}',))
    errors = [f"{name}：这是 Bridge 写的字段，不能改" for name in patch if name in BRIDGE_FIELDS]
    data = dict(current)
    for name, value in patch.items():
        if name in BRIDGE_FIELDS:
            continue
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    if patch.get("questions") == [] and data.get("requires_user") is False:
        data.pop("questions")
        data.pop("question", None)
    return checked(data, tuple(patch), now, errors)


def added(current, name, item, now) -> Result:
    """``covey checkpoint add``: ``item`` (a line of text) at the end of list ``name`` (one of LISTS) unless it is there."""
    if name not in LISTS:
        return Result(current, (f"add 只能往 {'、'.join(LISTS)} 里加",))
    # A path keeps its inner spaces (a file may have two in a row); a line of text has its blanks folded.
    item = str(item or "").strip() if name == "artifacts" else " ".join(str(item or "").split())
    if not item:
        return Result(current, (f"{name}：要加的这一条是空的",))
    rows = current.get(name)
    rows = list(rows) if isinstance(rows, list) else ([rows] if isinstance(rows, str) and rows.strip() else [])
    if item in rows:
        return Result(checked(dict(current), (), now).data, (), (f"{name}：已有这一条，没再加",))
    return checked({**current, name: [*rows, item]}, (name,), now)


def stepped(current, which, state, now) -> Result:
    """``covey checkpoint step``: step ``which`` (its number from 1, or its title as written) set to ``state``; a doing
    takes any other doing back to todo."""
    state = str(state or "").strip().lower()
    if state not in STEP_STATES:
        return Result(current, (f"steps：状态只能是 {'、'.join(STEP_STATES)}",))
    steps = current.get("steps")
    if not isinstance(steps, list) or not steps:
        return Result(current, ('steps：还没有步骤，先 covey checkpoint set \'{"steps":[…]}\'',))
    titles = [" ".join(str(step.get("title") or "").split()) if isinstance(step, dict) else "" for step in steps]
    which = " ".join(str(which or "").split())
    at = int(which) - 1 if which.isascii() and which.isdigit() else (titles.index(which) if which in titles else -1)
    if not 0 <= at < len(steps) or not isinstance(steps[at], dict):
        listed = "；".join(f"{number} {title}" for number, title in enumerate(titles, 1))
        return Result(current, (f"steps：没有“{which}”这一步（现有：{listed}）",))
    notes = []
    made = []
    for index, step in enumerate(steps):
        if index == at:
            step = {**step, "state": state}
        elif state == "doing" and isinstance(step, dict) and str(step.get("state") or "").strip().lower() == "doing":
            step = {**step, "state": "todo"}
            notes.append(f"steps：第 {index + 1} 步从 doing 改回 todo")
        made.append(step)
    result = checked({**current, "steps": made}, ("steps",), now)
    return Result(result.data, result.errors, (*notes, *result.notes))


def asked(current, payload, now) -> Result:
    """``covey checkpoint ask``: ``payload`` ({"questions": […], "question": "摘要"}, or the list alone) as the card the turn
    leaves for the owner: ``requires_user`` true and the summary ``question`` (the first question's words when it gives
    none)."""
    if isinstance(payload, list):
        payload = {"questions": payload}
    if not isinstance(payload, dict):
        return Result(current, ('ask 要写成 {"questions":[…]}',))
    other = [name for name in payload if name not in ("questions", "question")]
    if other:
        return Result(current, (f"ask 只收 questions 和 question，{'、'.join(other)} 用 covey checkpoint set 写",))
    questions = payload.get("questions")
    summary = payload.get("question")
    if summary is not None and not isinstance(summary, str):
        return Result(current, ("question：摘要要是文字",))
    first = questions[0].get("question") if isinstance(questions, list) and questions and isinstance(questions[0], dict) else ""
    summary = " ".join((summary or (first if isinstance(first, str) else "")).split())
    data = {**current, "questions": questions, "requires_user": True, "question": summary}
    return checked(data, ("questions", "requires_user", "question"), now)


def summary(data) -> str:
    """One line of what was written: the phase, the step being done, whether the turn waits for the owner, a revisit."""
    parts = []
    phase = data.get("phase")
    if isinstance(phase, str) and phase.strip():
        parts.append("阶段 " + " ".join(phase.split()))
    words = step_words(checkpoint_steps(data))
    if words:
        parts.append(words)
    if needs_owner(data):
        count = len(data["questions"]) if isinstance(data.get("questions"), list) and data["questions"] else 1
        parts.append(f"等用户（{count} 题，这一轮结束时出问题卡）")
    else:
        parts.append("不等用户")
    want = revisits.wanted(data)
    if want is not None:
        parts.append(f"{want['minutes']:g} 分钟后回来看")
    if criteria.guard_unproved(data):
        parts.append(rework.GUARD_MISSING)
    return "已写入：" + "；".join(parts)


def read(path) -> tuple[dict, str]:
    """The checkpoint at ``path`` as it stands, and a note when it could not be used as it is ({} and why: not JSON, not
    an object; ('', {}) when there is none yet). ValueError for one never to be replaced: a symlink, not a file, too large."""
    try:
        handled, found = state_router.read_routed_json(path)
    except FileNotFoundError:
        return {}, ""
    if handled:
        if not isinstance(found, dict):
            return {}, "原来的检查点不是 JSON 对象，这次从空的写起"
        return found, ""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return {}, ""
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("本轮检查点是符号链接，不改它") from exc
        raise ValueError(f"本轮检查点打不开：{type(exc).__name__}") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("本轮检查点不是普通文件，不改它")
        raw = handle.read(MAX_CHECKPOINT_BYTES + 1)
    if len(raw) > MAX_CHECKPOINT_BYTES:
        raise ValueError(f"本轮检查点超过 {MAX_CHECKPOINT_BYTES // 1024} KB，不改它")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}, "原来的检查点不是合法 JSON，这次从空的写起"
    if not isinstance(data, dict):
        return {}, "原来的检查点不是 JSON 对象，这次从空的写起"
    return data, ""


def write(path, data) -> None:
    """``data`` as the whole checkpoint at ``path``: a private temporary file next to it renamed over it, so a reader (the
    task monitor, the 本机实时通道's watch) sees the old file or the new one. Nobody is told: they read the file."""
    target = Path(path)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if state_router.write_routed_text(target, raw):
        return
    ensure_private_dir(target.parent)
    atomic_write_bytes(target, raw.encode("utf-8"), notify=False)
