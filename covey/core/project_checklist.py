"""目标检查表 (docs/projects.md 目标检查表, COVEY_COLLAB=1): a project's done-when as a few items its lead keeps, and the
协作 gaps it has not dealt with yet, as plain functions of the project record and its inbox. Standard library and core only.

- An item (``items``) is {id, criterion, topic, needs, evidence, gap, state, at, job, title, waiting_on, done_at, topics,
  waiting_since, stage}:
  what is to be true (``criterion``), the member topic that delivers it (``topic``, a topic id; '' before one is named), the
  items it waits on (``needs``, their ids), where the proof is (``evidence``: a commit, a path, the check a topic's checkpoint
  said), what is still missing and who does it next (``gap``), and its state (``STATES``): ``open`` not met yet, ``done`` met,
  with its evidence (one that turns done, or whose evidence is rewritten while done, names something another reader can
  check: ``checkable``; one done before is left as it is), ``blocked`` held up (by ``needs`` or what ``gap`` says),
  ``dropped`` the owner let it go (``gap`` says why; an item turned dropped names in its ``evidence`` the owner's word for
  it, ``msg:<his message id>`` or ``ask:<a question he answered>``, which the lead's tool checks: ``bases``, W2-C; one
  dropped before is left as it is).
  Ids are ``c1``, ``c2`` … in the order written and never given again; MAX_ITEMS of them not met at most, MAX_TOTAL in all
  (past it ``apply`` moves the oldest done ones out to the archive: see below).
  ``title``: the short name the web page calls the item by (docs/web.md 专项条目), kept to TITLE characters; a new item the
  lead's tool writes must have one (``apply``'s ``titled``), SHORT characters at most (a longer one is taken, and the tool
  says to cut it: ``long_titles``); an item from before without one reads as before, and the pack marks it for the lead to
  give it one (app/project/project_lead.py checklist_block, ``untitled``). Optional, for the owner's 简报 and 进度表: ``waiting_on`` ``owner`` when the next step is the owner's
  ('' when the lead says it is not, writing ``none`` or ''; None when it never said: the gap's words are read then, ``owners``); ``done_at``, written
  by ``apply`` when the item turns done and cleared when it turns back (0 for one done before it was kept); ``topics``, the
  other topics (TOPICS at most) that took part in it beside ``topic`` (``topics_of`` is all of them); ``waiting_since``, written
  by ``apply`` when its next step turns the owner's (``owners``) and kept while it stays so, however often the lead rewrites
  it (the web page's 已等多久 counts from it), cleared once it is not; ``stage`` ``deployed`` while the work is live but not
  yet checked on the live service (``STAGE_WORDS``), cleared when the item turns done or dropped. A record from before has
  none of them and reads as before.
- The record keeps them in ``checklist``: {items, closed, next, at, job, archived, archiving}. ``closed`` is the 协作 gaps the
  lead dealt with (gap id -> {how, at, job}). Only the lead's tool writes it (app/project/project_tools.py project_checklist),
  under the record's lock (core/projects.py update), and ``apply`` is that change: it checks everything before it edits, so a
  refusal writes nothing.
- The archive (``ARCHIVE_FILE`` beside the record): a long project's checklist would reach MAX_TOTAL and refuse every new
  item. ``apply`` makes room instead: the oldest items done (by when they were done) that no item not met waits on and the
  call does not touch leave the record, counted in ``archived`` and held in ``archiving`` until ``flush_archive`` (after the
  record's write, out of its lock, under the archive's own lock) appends them to the file, never cut. Only ``done`` ones
  go: a ``dropped`` one stays, what the owner let go is named when the project finishes. Their ids are not given again;
  ``archived`` reads them back as ids (done when they went), so an action or a ``needs`` that names one still reads it as
  met, and an action with one is delivered (core/project_actions.py ``done_at``).
- A gap is a ``collab_gap`` receipt of the project's inbox (core/collab.py RECEIPT_GAP: what an integrator's continuation
  could not close). It stays open until the lead closes it with how (``gaps``), read or not: its id comes from the
  receipt's (``gap_id``).
- ``unmet``: the items not met (open, blocked) and the gaps not closed, what project_finish refuses on; ``conflicts``: an
  item marked met while one it waits on is not.

- The rework log (``REWORK_FILE`` beside the record, ``note_rework``): a line each time the lead hands a topic already at it
  more work (project_topic_send's ``reuse``) and each time the owner corrects something (core/rework.py says what a line
  holds), never cut. ``reworks`` are the lines that count as rework: not a ``routine`` one (a standing patrol going on as
  planned), not a ``review`` one (a change handed to its reviewer again), not the owner's; ``rework_counts`` (how often
  each item came back) is worked out from them when asked and kept nowhere else.

Not a project manager: no dates, no people but topics, no history but what the record keeps and the rework log."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import Counter
from pathlib import Path

from covey.core import collab, lead_only, limits, projects, rework, state_adapter
from covey.core.locks import resource_lock

_REWORK_SEQ_LOCK = threading.Lock()
_REWORK_LAST_MS = 0
_REWORK_SEQ = 0

FIELD = "checklist"
OPEN, DONE, BLOCKED, DROPPED = "open", "done", "blocked", "dropped"
STATES = (OPEN, DONE, BLOCKED, DROPPED)
MET = frozenset({DONE, DROPPED})  # What project_finish lets through; ``dropped`` only because the owner let it go.
STATE_WORDS = {OPEN: "没满足", DONE: "满足", BLOCKED: "卡住", DROPPED: "不做了"}
MAX_ITEMS = limits.CHECKLIST_OPEN_MAX  # Items not met (open, blocked) at once (W2-C: the met ones do not count against it).
MAX_TOTAL = limits.CHECKLIST_TOTAL_MAX  # Items in all, met or not: the record does not grow without end.
TEXT = limits.CHECKLIST_TEXT_CHARS  # Characters of a criterion, an evidence, a gap.
HOW = limits.CHECKLIST_HOW_CHARS  # Characters of how a gap was dealt with.
NEEDS = limits.CHECKLIST_NEEDS_MAX  # Items one item may wait on.
CLOSED_KEPT = limits.CHECKLIST_CLOSED_KEPT  # Closed gaps the record remembers.
TITLE = limits.CHECKLIST_TITLE_CHARS  # Characters of a short title the record keeps.
SHORT = limits.CHECKLIST_SHORT_TITLE_CHARS  # Characters a short title is to keep to: the lead is told to cut a longer one.
TOPICS = limits.CHECKLIST_TOPICS_MAX  # Topics besides ``topic`` that took part in one item.
OWNER = "owner"
WAITING_ON = (OWNER, "")  # What ``waiting_on`` may be: the owner does the next step, or not (None: the lead never said).
# What the lead may write for it: ``none`` is kept as "" (the web page and older releases read that), and "" itself as
# before. The tool says ``none`` (core/butler_tool_specs.py): Gemini refuses an empty enum value (T839).
WAITING_WRITTEN = {OWNER: OWNER, "none": "", "": ""}
# ``stage``: ``deployed`` says the item's work is merged and live but still waits for a check on the live service (已上线待核实),
# so the item stays not met; ``none`` (or "") clears it, and turning done or dropped clears it too. Kept only when set, so an
# older item and an older release read the same.
STAGE_DEPLOYED = "deployed"
STAGES = (STAGE_DEPLOYED, "")
STAGE_WRITTEN = {STAGE_DEPLOYED: STAGE_DEPLOYED, "none": "", "": ""}
STAGE_WORDS = {STAGE_DEPLOYED: "已上线待核实"}
# 等你 read off a gap's words where the lead wrote no ``waiting_on``: the lead now calls the owner 用户, and gaps written before
# the rename say 主人; both are read. The same pattern as the web page's progressData.ts OWNER_GAP.
OWNER_GAP = re.compile(r"(只差|等|要|需要)(?:用户|主人)")
DONE_COL, DOING_COL, NEXT_COL, OWNER_COL = "done", "doing", "next", "owner"  # ``column``: 做完, 正在做, 将要做, 等你.
ITEM_ID = re.compile(r"c([1-9][0-9]{0,3})")
GAP_ID = re.compile(r"g[0-9a-f]{6}")
GAP_KIND = collab.RECEIPT_GAP
# The owner's word an item turned ``dropped`` names in its ``evidence`` (W2-C): his message in the project (msg:<id>, the
# pack's 用户在专项里说过的话) or a question he answered himself (ask:<token>, the line the Bridge puts after his answer; the
# pause card's 收尾 too, app/project/project_loop.py pause_receipt). The lead's tool checks each (app/project/project_tools.py dropped_bases).
BASIS = re.compile(r"(?<![0-9A-Za-z_])((?:msg|ask):[0-9A-Za-z_\-]{4,128})")
TOPIC_REF = re.compile(r"(?<![0-9A-Za-z])T([1-9][0-9]{0,6})(?![0-9A-Za-z])")
NO_BASIS = ("{item} 标 dropped 要带用户的依据：evidence 写 msg:<消息 id>（用户在专项里说的话，专项状态“用户在专项里说过的话”里的）"
            "或 ask:<问题 token>（用户本人答过的题，Bridge 写在他的回答后面）；没有依据就用 project_ask 问用户哪些不做了，不要自己定")
# What the ``evidence`` of an item turned done must name, one at least: something a reader who did not watch the work (the
# owner, an independent reviewer, the lead's next session) can look up without asking. "改好了", "搞定了", "OK" name nothing,
# and an item met on them is how a project gets finished with its work not done. The forms are those leads write: every one
# of some 750 items done on a deployment in daily use names at least one. Loose on purpose: a refusal costs the lead a turn,
# a vague one let through costs no more than before; what it stops is a line that only says the work is done.
# Each form begins with a lookbehind so that it is tried only where a run of its characters begins: without one a run of
# 8,000 digits was tried from each of its digits again, and took seconds.
PROOF = re.compile("|".join((
    r"(?<![0-9A-Za-z])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z])",  # a commit: 1a2b3c4d (a digit in it, not a word)
    # a file: report.md, c8.json, 验收截图.png
    r"(?<![\u4e00-\u9fff0-9A-Za-z_\-])[\u4e00-\u9fff0-9A-Za-z_\-]+\.[A-Za-z][0-9A-Za-z]{1,7}(?![0-9A-Za-z])",
    # a path two levels deep with a letter in it: r1/mockups/, /absolute/runs (not a date: 2026/12/15)
    r"(?<![0-9A-Za-z_.~/\-])(?=[0-9A-Za-z_.~/\-]*[A-Za-z])[0-9A-Za-z_.~\-]*/[0-9A-Za-z_.~\-]+/",
    r"(?<![0-9A-Za-z])(?:T[0-9]{2,6}|[#!][0-9]{2,7})(?![0-9])",  # a topic T12, its turn #42, a merge request !12
    r"(?<![0-9A-Za-z_])(?:msg|ask):[0-9A-Za-z_\-]{4,128}|https?://[^\s]",  # the owner's word (``BASIS``), a link
    r"test_[0-9A-Za-z_]+|tests/",  # a test named
    r"(?:HTTP|status|状态码|返回) ?[1-5][0-9]{2}(?![0-9])",  # what a check got back: HTTP 200, 返回 200
    # Measured: 12/12, 8.5%, 全量 120 项过, 12 个用例全过, 0 告警, 120 passed, 0.4s, 312 KB, 第 12 代, 120 行. Not 100% (said of
    # anything done), not 3 个 or 3 条 alone (做了 3 个).
    r"(?<![0-9./])(?:[0-9]+ ?/ ?[0-9]+(?![0-9/])|[0-9]+\.[0-9]+ ?%|[0-9]+(?:\.[0-9]+)? ?(?:项|例|代|行|字节|秒|告警|报错"
    r"|[个条] ?(?:单测|测试|用例|回归|检查|告警|报错)|(?:ms|s|KB|MB|GB|(?i:passed|failed|errors?|tests?|cases?))(?![A-Za-z])))",
    r"(?<![0-9])[0-9]{1,2} ?[-/月] ?[0-9]{1,2} ?[日号]? ?[0-9]{1,2}:[0-9]{2}",  # when the owner said it: 用户 3-14 09:30 确认
)))
NO_PROOF = ("{item} 标 done 的 evidence 要带至少一项能核对的凭据：提交短号、产物或报告路径、交付或审查话题的 T 号、实测数字或测试结果"
            "（如“全量 5380 项过”“18/18 通过”）、ask:/msg: 依据或链接，或用户确认的时间；“改好了”“搞定了”“OK”这类话不算，"
            "没核对就先别标 done")


def clean(text, limit=TEXT) -> str:
    return " ".join(str(text or "").split())[:limit]


def _field(record) -> dict:
    found = record.get(FIELD) if isinstance(record, dict) else None
    return found if isinstance(found, dict) else {}


def _item(row) -> dict | None:
    """``row`` as an item, None for one that is not (no id of ours, no criterion)."""
    if not isinstance(row, dict) or not ITEM_ID.fullmatch(str(row.get("id") or "")) or not clean(row.get("criterion")):
        return None
    needs = [need for need in row.get("needs") or () if isinstance(need, str) and ITEM_ID.fullmatch(need)]
    at, done_at, since = row.get("at"), row.get("done_at"), row.get("waiting_since")
    return {"id": row["id"], "criterion": clean(row.get("criterion")), "topic": clean(row.get("topic"), 64),
            "needs": needs[:NEEDS], "evidence": clean(row.get("evidence")), "gap": clean(row.get("gap")),
            "state": row.get("state") if row.get("state") in STATES else OPEN,
            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0, "job": clean(row.get("job"), 120),
            "title": clean(row.get("title"), TITLE),
            "waiting_on": row["waiting_on"] if row.get("waiting_on") in WAITING_ON else None,
            "done_at": done_at if isinstance(done_at, (int, float)) and not isinstance(done_at, bool) else 0,
            "topics": list(dict.fromkeys(topic for topic in (clean(each, 64) for each in row.get("topics") or ()
                                                              if isinstance(each, str)) if topic))[:TOPICS],
            "waiting_since": since if isinstance(since, (int, float)) and not isinstance(since, bool) else 0,
            "stage": row["stage"] if row.get("stage") in STAGES else "",
            "verify_pending": row.get("verify_pending") is True,
            "deployed_topics": list(dict.fromkeys(
                topic for topic in (clean(each, 64) for each in row.get("deployed_topics") or ()
                                    if isinstance(each, str)) if topic
            ))[:TOPICS + 1]}


NO_TITLE = f"新加的条目要写 title（不超过 {SHORT} 字的短标题，网页上就用它叫这一条）"


def ask_line(question) -> str:
    """The line after the owner's own answer to a lead's question (``question``, its record: origin ``project_ask``, his
    ``answer_by``) that names it as the ground of a drop (``BASIS``); '' for any other. app/questions/questions.py adds it with 协作 on."""
    if not isinstance(question, dict):
        return ""
    by = question.get("answer_by") if isinstance(question.get("answer_by"), dict) else {}
    token = str(question.get("token") or "")
    if question.get("origin") != "project_ask" or by.get("party") != "owner" or not BASIS.fullmatch("ask:" + token):
        return ""
    return lead_only.CHECKLIST_DROP.format(token=token)


PAUSE_REF = "ask:pause-"  # + when the pause was put to the owner: his 收尾 on the pause card (``pause_ref``).


def pause_ref(ask) -> str:
    """The ref (``ask:pause-<n>``, ``BASIS``) of the owner's choice on the pause card ``ask`` (the record's ``pause_ask``,
    app/project/project_loop.py): what the 收尾 receipt names as the ground of the drops it asks for; '' for none."""
    at = ask.get("at") if isinstance(ask, dict) else None
    return f"{PAUSE_REF}{int(at)}" if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0 else ""


def checkable(text) -> bool:
    """Whether ``text`` (an item's ``evidence``) names something a reader can check (``PROOF``) rather than only saying the
    work is done."""
    return bool(PROOF.search(str(text or "")))


def bases_of(text) -> list:
    """The owner's words ``text`` (an item's ``evidence``) names as the ground of a drop (``BASIS``), each once, in order."""
    return list(dict.fromkeys(BASIS.findall(str(text or ""))))


def stored(item) -> dict:
    """``item`` as the record keeps it: the optional fields only when they say something (a record stays as before for an
    item that has none; an older release reads it the same)."""
    return {key: value for key, value in item.items()
            if not (key in ("title", "topics", "done_at", "waiting_since", "stage", "verify_pending", "deployed_topics")
                    and not value or key == "waiting_on" and value is None)}


def items(record) -> list:
    """The record's items, each well formed, in the order they were written; [] when the lead has written none."""
    rows = _field(record).get("items")
    return [item for item in map(_item, rows if isinstance(rows, list) else ()) if item is not None]


def untitled(entries) -> list:
    """The ids of the items among ``entries`` (``items``) with no short title, in order: the pack asks the lead to give each
    one the next time it edits the checklist (an item from before titles were asked for has none)."""
    return [item["id"] for item in entries if not item["title"]]


def long_titles(entries, ids=None) -> list:
    """The ids of the items among ``entries`` (``items``; only those in ``ids`` when given) whose short title is longer than
    SHORT characters, in order: taken, and the tool asks the lead to cut each."""
    return [item["id"] for item in entries if len(item["title"]) > SHORT and (ids is None or item["id"] in ids)]


def topics_of(item) -> list:
    """The topics of ``item``, each once: its ``topic`` first (the main one), then ``topics`` (those that took part)."""
    return list(dict.fromkeys(topic for topic in (item["topic"], *item["topics"]) if topic))


def kept(record) -> bool:
    """Whether the lead keeps a checklist for ``record``'s project (one item at least)."""
    return bool(items(record))


def closed(record) -> dict:
    """Gap id -> {how, at, job} of the 协作 gaps the lead dealt with."""
    found = _field(record).get("closed")
    return {key: value for key, value in found.items() if GAP_ID.fullmatch(str(key)) and isinstance(value, dict)} \
        if isinstance(found, dict) else {}


def gap_id(receipt_id) -> str:
    """The id a ``collab_gap`` receipt goes by: 'g' and six hex digits of its receipt id."""
    return "g" + hashlib.sha1(str(receipt_id).encode()).hexdigest()[:6]


def gaps(record, receipts) -> list:
    """The 协作 gaps not dealt with: of ``receipts`` (every receipt of the inbox, read or not, oldest first) the
    ``collab_gap`` ones the lead has not closed, as {id, receipt, thread, text, at}."""
    done = closed(record)
    found = []
    for item in receipts:
        if not isinstance(item, dict) or item.get("kind") != GAP_KIND or not item.get("id"):
            continue
        gap = gap_id(item["id"])
        if gap not in done and all(row["id"] != gap for row in found):
            found.append({"id": gap, "receipt": str(item["id"]), "thread": str(item.get("thread") or ""),
                          "text": clean(item.get("text"), 500), "at": float(item.get("at") or 0)})
    return found


def unmet(record, receipts) -> tuple:
    """(the items not met, the gaps not closed): what keeps ``record``'s project from being finished."""
    return [item for item in items(record) if item["state"] not in MET], gaps(record, receipts)


def owners(item) -> tuple:
    """(whether the next step of ``item`` is the owner's, whether that is read off its gap's words: the lead wrote no
    ``waiting_on``). An item met is nobody's."""
    if item["state"] in MET:
        return False, False
    if item["waiting_on"] is not None:
        return item["waiting_on"] == OWNER, False
    guessed = bool(OWNER_GAP.search(item["gap"]))
    return guessed, guessed


def column(item, by_id) -> str:
    """Where the 进度表 puts ``item`` (``by_id``: the checklist's items by id), the same rule as the web page's progressData.ts,
    in this order: met (done, dropped) 做完; the owner's next step (``owners``) 等你; waiting on an item not met, or blocked,
    将要做; a topic on it (``topics_of``) 正在做 (whether it still runs or has ended and waits for the lead to check it);
    else 将要做 (可开始)."""
    if item["state"] in MET:
        return DONE_COL
    if owners(item)[0]:
        return OWNER_COL
    if any(need in by_id and by_id[need]["state"] not in MET for need in item["needs"] if need != item["id"]):
        return NEXT_COL
    if item["state"] == BLOCKED:
        return NEXT_COL
    return DOING_COL if topics_of(item) else NEXT_COL


def rev(entries) -> dict:
    """Item id -> the ids of the items (of ``entries``, ``items``) that wait on it, in the order written."""
    found = {item["id"]: [] for item in entries}
    for item in entries:
        for need in item["needs"]:
            if need in found and need != item["id"]:
                found[need].append(item["id"])
    return found


def unlocks(entries, mine) -> list:
    """For each item not met that waits on any of ``mine`` (ids) directly: (its id, the ids it still waits on besides ``mine``);
    [] when it waits on nothing else (it can begin once ``mine`` is met). Only the next step, not what lies further on."""
    by_id = {item["id"]: item for item in entries}
    after = rev(entries)
    found = []
    for item_id in dict.fromkeys(x for each in mine for x in after.get(each, ())):
        if item_id in mine or by_id[item_id]["state"] in MET:
            continue
        found.append((item_id, [need for need in by_id[item_id]["needs"]
                                if need in by_id and need not in mine and by_id[need]["state"] not in MET and need != item_id]))
    return found


def conflicts(record) -> list:
    """(item, the ids of what it waits on that is not met) for each item marked met while something it needs is not."""
    by_id = {item["id"]: item for item in items(record)}
    found = []
    for item in by_id.values():
        if item["state"] not in MET:
            continue
        waiting = [need for need in item["needs"] if need in by_id and by_id[need]["state"] not in MET]
        if waiting:
            found.append((item, waiting))
    return found


def _number(item_id) -> int:
    found = ITEM_ID.fullmatch(str(item_id or ""))
    return int(found.group(1)) if found else 0


def archived_count(record) -> int:
    """How many items ``apply`` moved out to the archive in all (the record's ``archived``); 0 for a record that moved none."""
    count = _field(record).get("archived")
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def archived(record) -> frozenset:
    """The ids of the items ``apply`` moved out to the archive (all done when they went): given out before (below ``next``) and
    not in the record now. Empty for a record that archived none, so a record from before reads as it did."""
    if not archived_count(record):
        return frozenset()
    present = {item["id"] for item in items(record)}
    return frozenset(f"c{number}" for number in range(1, _number(_field(record).get("next"))) if f"c{number}" not in present)


def _room(by_id, order, wanted, keep) -> list:
    """The ids of the ``wanted`` items to move out to the archive, oldest done first (when it was done, else last written;
    then the order written): done (a dropped one stays in sight), not in ``keep`` (what the call touched), and waited on by no
    item not met. Fewer when there are not that many."""
    waited = {need for item_id in order if by_id[item_id]["state"] not in MET for need in by_id[item_id]["needs"]}
    spare = [item_id for item_id in order if by_id[item_id]["state"] == DONE and item_id not in keep and item_id not in waited]
    spare.sort(key=lambda item_id: (by_id[item_id]["done_at"] or by_id[item_id]["at"], _number(item_id)))
    return spare[:wanted]


def _resolve_topic_ref(state_dir: Path, ref: str, chat_id: str, topics_mod) -> tuple[str, str]:
    """Resolve a T-number or topic id to ``(topic_id, display_label)`` through unified state routing."""
    token = clean(ref, 64)
    if not token:
        return "", ""
    if TOPIC_REF.fullmatch(token):
        found = topics_mod.find_topic_by_number(state_dir, token, chat_id=chat_id)
        if not found:
            return "", token
        tid = str(found.get("topic_id") or "")
        return tid, topics_mod.topic_label(state_dir, tid) or token
    return token, topics_mod.topic_label(state_dir, token) or token[:8]


VERIFY_GUIDE = (
    "另开一个独立验收话题（用 project_topic_start，在任务说明里写明只看不改、实测通过后在最新检查点写 acceptance.passed=true）"
)


def _check_verifier_checkpoint(state_dir: Path, topic_id: str, label: str, jobs_mod, checkpoint_mod) -> str:
    """Return '' when ``topic_id``'s latest turn finished cleanly (``status == 'done'``) and its checkpoint explicitly
    records ``acceptance.passed is True``; else why not."""
    latest = next(jobs_mod.topic_turns(state_dir, topic_id), None)
    if latest is None:
        return f"{label} 尚无任务记录"
    turn_status = str(latest.get("status") or "").strip()
    if turn_status != "done":
        return f"{label} 最新轮次尚未正常完成（当前状态：{turn_status or '未知'}）"
    cp_raw = str(latest.get("checkpoint_path") or "").strip()
    if cp_raw:
        cp_path = Path(cp_raw)
    elif latest.get("key"):
        cp_path = jobs_mod.checkpoint_file(state_dir, str(latest["key"]))
    else:
        cp_path = None
    cp = checkpoint_mod.read_checkpoint(cp_path) if cp_path is not None else {}
    if checkpoint_mod.checkpoint_acceptance_passed(cp):
        return ""
    if not cp:
        return f"{label} 最新轮次没有检查点"
    raw_acc = cp.get("acceptance")
    if not isinstance(raw_acc, dict) or "passed" not in raw_acc:
        return f"{label} 最新检查点未写 acceptance.passed"
    if raw_acc.get("passed") is False:
        return f"{label} 最新检查点 acceptance.passed=false"
    return f"{label} 最新检查点 acceptance.passed 不是布尔值 true"


def deployed_verifications(state_dir, record, rows) -> dict[str, dict]:
    """Pre-check ``deployed -> done`` (and pending-verification) transitions against unified state routing (file and DB
    modes, read outside lock).

    Returns ``{item_id: {reason, verifier, delivery_topic}}`` for every item needing verification before ``done``:
    ``reason == ''`` when the item names a main delivery ``topic`` and THIS call's ``topics`` or ``evidence`` cites an
    in-project independent verification topic whose latest turn finished (``status == 'done'``) with
    ``acceptance.passed is True``; otherwise ``reason`` names what is missing and how to satisfy it.
    """
    from covey.core import checkpoint as checkpoint_mod, jobs as jobs_mod, topics as topics_mod

    state = Path(state_dir)
    prior = {item["id"]: item for item in items(record)}
    merged: dict[str, dict] = {}
    call_topics: dict[str, list[str]] = {}
    call_evidence: dict[str, str] = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        item_id = clean(row.get("id"), 8)
        if not item_id or item_id not in prior:
            continue
        eff = merged.setdefault(item_id, dict(prior[item_id]))
        if "topic" in row:
            eff["topic"] = clean(row.get("topic"), 64)
        if "topics" in row:
            given = row.get("topics") if isinstance(row.get("topics"), list) else [row.get("topics")] if row.get("topics") else []
            parsed = list(dict.fromkeys(clean(each, 64) for each in given if clean(each, 64)))
            eff["topics"] = parsed
            call_topics[item_id] = parsed
        if "evidence" in row:
            ev = clean(row.get("evidence"))
            eff["evidence"] = ev
            call_evidence[item_id] = ev
        if "state" in row and row.get("state") in STATES:
            eff["state"] = row["state"]

    lead_topic = str(record.get("lead_topic_id") or "").strip()
    project_threads = {t for t in (record.get("threads") or ()) if isinstance(t, str) and t}
    chat_id = str(record.get("chat_id") or "").strip()
    results: dict[str, dict] = {}
    for item_id, eff in merged.items():
        was = prior[item_id]
        needs_verify = was["stage"] == STAGE_DEPLOYED or was["verify_pending"]
        if not needs_verify or was["state"] == DONE or eff["state"] != DONE:
            continue
        delivery_topics = set()
        for raw_delivery in (was["topic"], eff["topic"], *was["deployed_topics"]):
            dtid, _ = _resolve_topic_ref(state, raw_delivery, chat_id, topics_mod)
            if dtid:
                delivery_topics.add(dtid)
        if not delivery_topics:
            results[item_id] = {
                "reason": (
                    f"{item_id} 从「已上线待核实」标 done 前须先写明主交付话题（topic），否则无法核对验收是否独立："
                    f"请先在 topic 里填清主交付话题，再{VERIFY_GUIDE}，在本次 topics 或 evidence 中引用该验收话题的 T 号标 done"
                ),
                "verifier": "",
                "delivery_topic": was["topic"],
            }
            continue
        raw_refs = list(call_topics.get(item_id, ())) + [f"T{num}" for num in TOPIC_REF.findall(call_evidence.get(item_id, ""))]
        candidates: list[tuple[str, str]] = []
        seen_ids: set[str] = set()
        self_refs, lead_refs, outside_refs, missing_refs = [], [], [], []
        for raw_ref in raw_refs:
            tid, label = _resolve_topic_ref(state, raw_ref, chat_id, topics_mod)
            if not tid:
                if label and label not in missing_refs:
                    missing_refs.append(label)
                continue
            if tid in delivery_topics:
                if label not in self_refs:
                    self_refs.append(label)
                continue
            if lead_topic and tid == lead_topic:
                if label not in lead_refs:
                    lead_refs.append(label)
                continue
            if tid not in project_threads:
                if label not in outside_refs:
                    outside_refs.append(label)
                continue
            if tid not in seen_ids:
                seen_ids.add(tid)
                candidates.append((tid, label))
        if not candidates:
            if outside_refs:
                reason = (
                    f"{item_id} 从「已上线待核实」标 done 引用的话题（{'、'.join(outside_refs)}）不在本专项里，"
                    f"不能作为独立验收话题：请在本专项内{VERIFY_GUIDE}，并在本次 topics 或 evidence 中引用该验收话题的 T 号"
                )
            elif missing_refs:
                reason = (
                    f"{item_id} 从「已上线待核实」标 done 引用的验收话题（{'、'.join(missing_refs)}）不存在："
                    f"请{VERIFY_GUIDE}，并在本次 topics 或 evidence 中引用该验收话题的 T 号再标 done"
                )
            elif self_refs:
                reason = (
                    f"{item_id} 从「已上线待核实」标 done 不能由主交付话题（{'、'.join(self_refs)}）自验："
                    f"请{VERIFY_GUIDE}，并在本次 topics 或 evidence 中引用该验收话题的 T 号再标 done"
                )
            elif lead_refs:
                reason = (
                    f"{item_id} 从「已上线待核实」标 done 不能由负责人话题自验："
                    f"请{VERIFY_GUIDE}，并在本次 topics 或 evidence 中引用该验收话题的 T 号再标 done"
                )
            else:
                reason = (
                    f"{item_id} 从「已上线待核实」标 done 须在本次调用中引用与主交付话题不同的独立验收话题："
                    f"请{VERIFY_GUIDE}，并在本次 topics 或 evidence 中写上该验收话题的 T 号"
                )
            results[item_id] = {"reason": reason, "verifier": "", "delivery_topic": was["topic"]}
            continue
        reasons = []
        passed_tid = ""
        for tid, label in candidates:
            why = _check_verifier_checkpoint(state, tid, label, jobs_mod, checkpoint_mod)
            if not why:
                passed_tid = tid
                break
            reasons.append(why)
        if passed_tid:
            results[item_id] = {"reason": "", "verifier": passed_tid, "delivery_topic": was["topic"]}
        else:
            results[item_id] = {
                "reason": (
                    f"{item_id} 从「已上线待核实」标 done 未通过独立验收校验（{'；'.join(reasons)}）："
                    '请让独立验收话题正常完成实测后用 covey checkpoint set \'{"acceptance":{"passed":true}}\' 写明，再标 done'
                ),
                "verifier": "",
                "delivery_topic": was["topic"],
            }
    return results


def apply(record, rows=(), close=(), *, receipts=(), job="", now=None, bases=None, titled=False,
          state_dir=None, verifications=None) -> list:
    """Edit ``record`` in place (core/projects.py update's ``change``): ``rows`` are items to add (no ``id``: a
    ``criterion`` at least) or to change (an ``id`` of one there: the keys given replace those it has; ``topic`` already a
    topic id or ''), ``close`` the gaps dealt with ({gap, how}; ``receipts`` the inbox, to know the open ones). Everything is
    checked first: ValueError says what does not fit and nothing is changed. The ids of the items added or changed and of the
    gaps closed, in order. ``bases``: the owner's words the Bridge found to be his (``BASIS`` refs; the lead's tool always
    gives them, app/project/project_tools.py): an item that turns ``dropped`` now must name one of them in its ``evidence``
    (``NO_BASIS``); None checks none (the record's own tests). An item that turns ``done``, or is done and gets a new
    ``evidence``, must name something checkable in it (``checkable``, ``NO_PROOF``). ``titled``: a new item must have a
    short ``title`` (the lead's tool always asks it, app/project/project_tools.py; False asks none, the record's own tests);
    its length is not refused (``long_titles``: the tool asks to cut one past SHORT), so a lead is not turned back again
    and again over it. Past MAX_TOTAL in all, the oldest done items no item not met waits on make room (``_room``): they go to
    ``archiving`` for ``flush_archive``, and a refusal only when there are not enough of them."""
    stamp = time.time() if now is None else now
    if verifications is None and state_dir is not None:
        verifications = deployed_verifications(state_dir, record, rows)
    current = items(record)
    before = {item["id"]: item["state"] for item in current}
    prior = {item["id"]: item for item in current}
    by_id = {item["id"]: dict(item) for item in current}
    order = [item["id"] for item in current]
    field = _field(record)
    gone = archived(record)
    number = max(0, _number(field.get("next")) - 1, *(_number(item_id) for item_id in order))
    touched, problems = [], []
    for row in rows:
        if not isinstance(row, dict):
            problems.append("每一条要是一个对象")
            continue
        item_id = clean(row.get("id"), 8)
        if item_id:
            if item_id not in by_id:
                problems.append(f"没有条目 {item_id}（专项状态“目标检查表”里每行开头的是 id）")
                continue
            item = by_id[item_id]
        else:
            if not clean(row.get("criterion")):
                problems.append("新加的条目要写 criterion（完成标准）")
                continue
            if titled and not clean(row.get("title"), TITLE):
                problems.append(NO_TITLE)
                continue
            number += 1
            item_id = f"c{number}"
            item = by_id[item_id] = {"id": item_id, "criterion": "", "topic": "", "needs": [], "evidence": "", "gap": "",
                                     "state": OPEN, "at": stamp, "job": clean(job, 120), "title": "", "waiting_on": None,
                                     "done_at": 0, "topics": [], "waiting_since": 0, "stage": "",
                                     "verify_pending": False, "deployed_topics": []}
            order.append(item_id)
        for key in ("criterion", "evidence", "gap"):
            if key in row:
                item[key] = clean(row.get(key))
        if "title" in row:
            if titled and not clean(row.get("title"), TITLE):
                problems.append(f"{item_id} 的 title 不能清空（不超过 {SHORT} 字的短标题）")
                continue
            item["title"] = clean(row.get("title"), TITLE)
        if "waiting_on" in row:
            written = row.get("waiting_on") if row.get("waiting_on") is not None else ""
            waiting = WAITING_WRITTEN.get(written) if isinstance(written, str) else None
            if waiting is None:
                problems.append(f"{item_id} 的 waiting_on 要是 owner（下一步在用户手上）或 none（不在用户手上）")
                continue
            item["waiting_on"] = waiting
        if "stage" in row:
            written = row.get("stage") if row.get("stage") is not None else ""
            stage = STAGE_WRITTEN.get(written) if isinstance(written, str) else None
            if stage is None:
                problems.append(f"{item_id} 的 stage 要是 deployed（已上线待核实）或 none（取消标记）")
                continue
            item["stage"] = stage
        if "topic" in row:
            item["topic"] = clean(row.get("topic"), 64)
        if "topics" in row:
            given = row.get("topics") if isinstance(row.get("topics"), list) else [row.get("topics")] if row.get("topics") else []
            item["topics"] = list(dict.fromkeys(clean(each, 64) for each in given if clean(each, 64)))
        if "needs" in row:
            given = row.get("needs") if isinstance(row.get("needs"), list) else [row.get("needs")] if row.get("needs") else []
            item["needs"] = list(dict.fromkeys(clean(need, 8) for need in given if clean(need, 8)))
        if "state" in row:
            if row.get("state") not in STATES:
                problems.append(f"{item_id} 的 state 要是 " + "、".join(STATES) + " 之一")
                continue
            item["state"] = row["state"]
        item["at"], item["job"] = stamp, clean(job, 120) or item.get("job", "")
        touched.append(item_id)
    for item_id in dict.fromkeys(touched):
        item = by_id[item_id]
        if not item["criterion"]:
            problems.append(f"{item_id} 的 criterion 不能为空")
        if len(item["needs"]) > NEEDS:
            problems.append(f"{item_id} 最多依赖 {NEEDS} 条")
        if len(item["topics"]) > TOPICS:
            problems.append(f"{item_id} 的 topics 最多 {TOPICS} 个（主要的那个写在 topic）")
        for need in item["needs"]:
            if need == item_id:
                problems.append(f"{item_id} 不能依赖自己")
            elif need not in by_id and need not in gone:
                problems.append(f"{item_id} 依赖的 {need} 不在检查表里")
        # An item done before keeps the evidence this call leaves as it was, checkable or not (as a drop from before is):
        # a lead retitling an old item is not sent back over words written before they were checked.
        kept_done = before.get(item_id) == DONE and item["evidence"] and item["evidence"] == prior[item_id]["evidence"]
        if item["state"] == DONE and not kept_done and not checkable(item["evidence"]):
            problems.append(NO_PROOF.format(item=item_id))
        was = prior.get(item_id)
        needs_verify = was is not None and (was["stage"] == STAGE_DEPLOYED or was["verify_pending"])
        if verifications is not None and needs_verify and before.get(item_id) != DONE and item["state"] == DONE:
            entry = verifications.get(item_id)
            if entry is None:
                problems.append(f"{item_id} 从「已上线待核实」标 done 缺少独立验收核验结果")
            elif isinstance(entry, str):
                if entry:
                    problems.append(entry)
            else:
                why = str(entry.get("reason") or "")
                if why:
                    problems.append(why)
                else:
                    verifier = str(entry.get("verifier") or "")
                    snapshot_topic = str(entry.get("delivery_topic") or "")
                    live_delivery = {t for t in (was["topic"], item["topic"], *was["deployed_topics"]) if t}
                    live_threads = {t for t in (record.get("threads") or ()) if isinstance(t, str) and t}
                    if not live_delivery:
                        problems.append(f"{item_id} 缺少主交付话题（topic），无法核对验收是否独立")
                    elif verifier in live_delivery:
                        problems.append(f"{item_id} 的主交付话题已变更为验收话题，不能自验，请重新核对后再标 done")
                    elif was["topic"] != snapshot_topic:
                        problems.append(f"{item_id} 的主交付话题在核验期间被并发修改，请重新调用一次 project_checklist 核验后再标 done")
                    elif verifier not in live_threads:
                        problems.append(f"{item_id} 引用的验收话题已不在本专项里，请重新核对后再标 done")
        if item["state"] == BLOCKED and not (item["needs"] or item["gap"]):
            problems.append(f"{item_id} 标 blocked 要写卡在哪（needs 或 gap）")
        if item["state"] == DROPPED and not item["gap"]:
            problems.append(f"{item_id} 标 dropped 要在 gap 里写为什么不做了（用户怎么说的）")
        if (item["state"] == DROPPED and bases is not None and before.get(item_id) != DROPPED
                and not any(ref in bases for ref in bases_of(item["evidence"]))):
            problems.append(NO_BASIS.format(item=item_id))
        if item["waiting_on"] == OWNER and item["state"] not in MET and not item["gap"]:
            problems.append(f"{item_id} 写了 waiting_on=owner，要在 gap 里写要用户做什么")
        # 已上线待核实 only means something while the item is not met: done or dropped ends it.
        if item["state"] in MET:
            item["stage"] = ""
            item["verify_pending"] = False
            item["deployed_topics"] = []
        else:
            was_deployed = was is not None and was["stage"] == STAGE_DEPLOYED
            was_pending = was is not None and was["verify_pending"]
            if item["stage"] == STAGE_DEPLOYED:
                item["verify_pending"] = False
            elif was_deployed or was_pending:
                item["verify_pending"] = True
            if item["stage"] == STAGE_DEPLOYED or item["verify_pending"]:
                tracked = list(item["deployed_topics"])
                for candidate_topic in (was["topic"] if was is not None else "", item["topic"]):
                    if candidate_topic and candidate_topic not in tracked:
                        tracked.append(candidate_topic)
                item["deployed_topics"] = tracked[:TOPICS + 1]
            else:
                item["deployed_topics"] = []
        # 完成时间: when it turns done (kept while it stays done), none once it turns back.
        if item["state"] == DONE:
            if before.get(item_id) != DONE:
                item["done_at"] = stamp
        else:
            item["done_at"] = 0
        # 等你的起点: when its next step turns the owner's, kept while it stays so (an item already the owner's from a release
        # that kept none starts from when it was last written before), none once it is not.
        if owners(item)[0]:
            if not item["waiting_since"]:
                item["waiting_since"] = (was["at"] or stamp) if was is not None and owners(was)[0] else stamp
        else:
            item["waiting_since"] = 0
    unmet_count = sum(1 for item_id in order if by_id[item_id]["state"] not in MET)
    if unmet_count > MAX_ITEMS:
        problems.append(f"目标检查表没满足的条目最多 {MAX_ITEMS} 条，这次会有 {unmet_count} 条：合并几条再加，或先核对证据把做完的标 done")
    # Past MAX_TOTAL the oldest done make room (the archive, ``flush_archive``): a long project is not turned back for its history.
    leaving = _room(by_id, order, len(order) - MAX_TOTAL, set(touched)) if len(order) > MAX_TOTAL else []
    if len(order) - len(leaving) > MAX_TOTAL:
        problems.append(f"目标检查表连满足的一共最多 {MAX_TOTAL} 条，这次会有 {len(order)} 条，做完了又没被等着的旧条目只能挪走 "
                        f"{len(leaving)} 条：合并几条再加")
    open_gaps = {gap["id"] for gap in gaps(record, receipts)}
    shut = []
    for row in close:
        row = row if isinstance(row, dict) else {"gap": row}
        gap, how = clean(row.get("gap"), 8), clean(row.get("how"), HOW)
        if gap not in open_gaps:
            problems.append(f"没有没处理的缺口 {gap or '（空）'}（专项状态“没处理的协作缺口”里每行开头的是 id）")
        elif not how:
            problems.append(f"关掉缺口 {gap} 要写 how（怎么处理的：谁补了、证据在哪，或用户说不用补）")
        else:
            shut.append((gap, how))
    if problems:
        raise ValueError("；".join(dict.fromkeys(problems)))
    done = closed(record)
    for gap, how in shut:
        done[gap] = {"how": how, "at": stamp, "job": clean(job, 120)}
    pending = [row for row in field.get("archiving") or () if isinstance(row, dict)]
    pending += [{**stored(by_id[item_id]), "archived_at": stamp} for item_id in leaving]
    count = archived_count(record) + len(leaving)
    record[FIELD] = {"items": [stored(by_id[item_id]) for item_id in order if item_id not in leaving],
                     "closed": dict(sorted(done.items(), key=lambda pair: pair[1].get("at") or 0)[-CLOSED_KEPT:]),
                     "next": f"c{number + 1}", "at": stamp, "job": clean(job, 120),
                     **({"archived": count} if count else {}), **({"archiving": pending} if pending else {})}
    return [*dict.fromkeys(touched), *(gap for gap, _ in shut)]


# The archive ----------------------------------------------------------------------------------------------------------

ARCHIVE_FILE = "checklist-archive.jsonl"  # projects/<id>/checklist-archive.jsonl, beside the record: an item a line, as it went.
# The archive file's own lock (this process's threads: the lead's tool calls run each in a thread of the Bridge): two flushes
# of one project appending at once could interleave their lines on a network disk. Never held with the record's lock.
ARCHIVE_LOCK = "checklist-archive"


def archive_path(state_dir, project_id) -> Path:
    if not projects.valid_id(project_id):
        raise ValueError(f"project id {project_id!r} is not 6 to 32 of 0-9a-z")
    return projects.folder(state_dir) / project_id / ARCHIVE_FILE


def flush_archive(state_dir, project_id, record) -> list:
    """Append the items ``apply`` moved out of ``record`` (its ``archiving``, the record as just written) to the project's
    archive, then take them out of ``archiving`` (the Bridge's bookkeeping: the project's time does not move); the ids
    appended, [] when none waited. Out of the record's lock (core/projects.py update does no I/O in a change), so a crash
    between the append and the write that takes them out leaves them waiting and the next call appends them again (a reader
    keeps the last line of an id; two calls at once may both append the same waiting ones, the same way). The append is
    under ARCHIVE_LOCK, let go before the record is written. OSError when the file cannot be written: they wait in the record
    for the next call."""
    rows = [row for row in _field(record).get("archiving") or () if isinstance(row, dict)]
    if not rows:
        return []
    if state_adapter.is_db_mode(state_dir):
        now = time.time()
        ops = []
        for idx, row in enumerate(rows):
            cid = str(row.get("id") or f"arch-{int(now * 1000)}-{idx}")
            aat = float(row.get("archived_at") or now)
            ops.append({
                "op": "upsert",
                "args": {
                    "table": "project_items",
                    "row": {
                        "project_id": project_id,
                        "kind": "checklist_archive",
                        "item_id": cid,
                        "status": str(row.get("state") or "done"),
                        "payload_json": json.dumps(row, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                        "revision": 1,
                        "created_at": aat,
                        "updated_at": aat,
                    },
                },
            })
        for start in range(0, len(ops), 200):
            state_adapter.tx_batch(state_dir, ops[start : start + 200])
    else:
        path = archive_path(state_dir, project_id)
        with resource_lock(ARCHIVE_LOCK, str(path)):
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as stream:
                stream.write("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows))
    written = {str(row.get("id") or "") for row in rows}

    def change(data):
        field = _field(data)
        if not field.get("archiving"):
            return
        left = [row for row in field["archiving"] if isinstance(row, dict) and str(row.get("id") or "") not in written]
        data[FIELD] = {key: value for key, value in field.items() if key != "archiving"} | ({"archiving": left} if left else {})
    projects.update(state_dir, project_id, change, stamp=False)
    return [str(row.get("id") or "") for row in rows]


# The rework log ------------------------------------------------------------------------------------------------------

REWORK_FILE = "rework.jsonl"  # projects/<id>/rework.jsonl, beside the record: one line a hand-on the lead marked as reuse.
ROUTINE_REUSE = rework.ROUTINE  # A standing patrol or routine report going on as planned: logged, not counted as rework.
Rework, is_rework = rework.Rework, rework.is_rework
_OPTIONAL = ("reason", "entry", "approach", "guard")  # Written only when they say something: an older line has none.


def rework_path(state_dir, project_id) -> Path:
    if not projects.valid_id(project_id):
        raise ValueError(f"project id {project_id!r} is not 6 to 32 of 0-9a-z")
    return projects.folder(state_dir) / project_id / REWORK_FILE


def note_rework(state_dir, project_id, new: Rework) -> None:
    """``new`` appended to the project's rework log: only ever appended, never cut (the record's ``acted`` keeps the
    last turns alone), so how often a project's work came back, and why, stays countable (``reworks``, ``rework_counts``)."""
    row = {"at": new.at, "topic": new.topic, "items": list(new.items), "reuse": new.reuse, "job": new.job,
           **{name: getattr(new, name) for name in _OPTIONAL if getattr(new, name)},
           **({"source": new.source} if new.source != rework.LEAD else {}), **({"again": True} if new.again else {})}
    if state_adapter.is_db_mode(state_dir):
        global _REWORK_LAST_MS, _REWORK_SEQ
        ms = int(float(new.at or time.time()) * 1000)
        with _REWORK_SEQ_LOCK:
            if ms == _REWORK_LAST_MS:
                _REWORK_SEQ += 1
            else:
                _REWORK_LAST_MS, _REWORK_SEQ = ms, 1
            # The pid keeps two processes writing in the same millisecond from taking one id (an upsert would merge them).
            item_id = f"rt-{ms:013d}-{os.getpid():07d}-{_REWORK_SEQ:06d}"
        state_adapter.upsert_project_item(state_dir, project_id, "rework", item_id, row, status=new.reuse)
        return
    path = rework_path(state_dir, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def _rework_rows(state_dir, project_id) -> list:
    """The log's lines as they were written, oldest first. One that is not a line (torn by a crash mid-write) is skipped."""
    if state_adapter.is_db_mode(state_dir):
        found = [json.loads(item.get("payload_json") or "{}") for item in state_adapter.list_all(
            state_dir, "project_items", where={"project_id": project_id, "kind": "rework"},
            order_by=["created_at ASC", "item_id ASC"])]
        return [row for row in found if isinstance(row, dict)]
    try:
        text = rework_path(state_dir, project_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    found = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            found.append(row)
    return found


def rework_log(state_dir, project_id, since=0.0) -> list:
    """Every line of the project's rework log (``Rework`` each, oldest first) from ``since`` (epoch seconds) on, the owner's
    corrections and the lines that are not rework among them; [] before the first."""
    return [Rework(at=float(row["at"]), topic=str(row.get("topic") or ""),
                   items=tuple(item for item in row.get("items") or () if isinstance(item, str)),
                   reuse=str(row.get("reuse") or ""), job=str(row.get("job") or ""),
                   source=str(row.get("source") or rework.LEAD), again=row.get("again") is True,
                   **{name: str(row.get(name) or "") for name in _OPTIONAL})
            for row in _rework_rows(state_dir, project_id)
            if isinstance(row.get("at"), (int, float)) and row["at"] >= since]


def reworks(state_dir, project_id, since=0.0, *, include_routine: bool = False) -> list:
    """The lines of ``rework_log`` that count as rework (core/rework.py is_rework). ``include_routine``: the routine
    continuations (``reuse == 'routine'``) too, left out by default so periodic patrols do not inflate rework metrics."""
    return [row for row in rework_log(state_dir, project_id, since)
            if is_rework(row) or include_routine and row.reuse == ROUTINE_REUSE]


def rework_counts(rows) -> dict:
    """Item id -> how many real rework rows among ``rows`` were for it, worked out from the log each time it is asked."""
    return dict(Counter(item for row in rows if is_rework(row) for item in dict.fromkeys(row.items)))
