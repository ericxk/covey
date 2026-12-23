"""话题状态在主进程和直连服务各算一遍的地方，和给两边喂同样情形的矩阵。

目标是把主进程的那份纯函数挪进 covey/core 由两边共用，直连服务另写的那份删掉。挪之前先把差别钉住：``HOOKS`` 每条是一处双算，
``SITUATIONS`` 是要喂的情形，``KNOWN_DIFFERENCES`` 是现在就不一样的。清单只许变短：冒出新的不一样，或者已经一样了还留在清单里，
tests/test_web_contract.py 都不过。接上一处时把 ``hub`` 和 ``hub_says`` 填上，再从清单里删掉它的行。

都在批 2（``BATCH``）接上：批 1 的话题条目由主进程算好写进页面库，直连服务照给；批 2 起它要自己算在跑、在等这些热字段，那时改用共用的函数。
两边喂的都是任务记录和问题记录，直连服务那边先过一遍真正写页面库的函数（core/page_copy.py），再从库里的行读回来。
"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from typing import Callable
from unittest import mock

from covey.app.web import web_collect, web_pairing
from covey.core import board_read, desk_state, jobs, page_copy, projects, waiting
from covey.hub import read_views

BATCH = 2
TOPIC, CHAT, PROJECT = "topic-1", "chat-1", "p1a2b3c4d5e6"
NOWHERE = Path("/nonexistent")
TEN = 1796090400  # 2026-12-01 10:00（北京时间）。
NOW = TEN + 7200


@dataclasses.dataclass(frozen=True)
class Situation:
    """一个话题的一种情形：任务记录、问题记录，和主进程另外读来的几个事实。``seen`` 是用户看过它没有，``marked`` 是他又手动标成
    未读，``reported`` 是它是专项负责人的对话、负责人刚向他汇报过。"""

    id: str
    what: str
    records: tuple = ()
    questions: tuple = ()
    seen: bool = True
    marked: bool = False
    reported: bool = False
    maybe_stuck: bool = False
    launch_card: bool = False
    custody: str = ""


@dataclasses.dataclass(frozen=True)
class Hook:
    """一处双算。``main``、``hub`` 是两边的函数（``模块:名字``，或文件里的名字），``hub`` 空着是直连服务还没有；``shared`` 是
    收敛以后放哪。``main_says``、``hub_says`` 对同一个情形各给出一个值。``only`` 是只喂这几个情形（别的情形和它无关），空着是全喂。"""

    id: str
    what: str
    main: str
    hub: str
    shared: str
    main_says: Callable[[Situation], object] | None = None
    hub_says: Callable[[Situation], object] | None = None
    only: tuple[str, ...] = ()


def _job(number: int, status: str, **more: object) -> dict:
    """第 ``number`` 个任务，10 点 ``number`` 分开始，半分钟后结束。"""
    at = TEN + 60 * number
    waits = status in ("queued", "waiting_workspace")
    ends = {} if status in ("running", "cancel_requested") else {"execution_finished": at + 30.0}
    return {"key": f"job-{number}", "job_id": number, "topic_id": TOPIC, "chat_id": CHAT, "status": status, "revision": number,
            "card_message_id": f"om_card_{number}", "created_at": at, "updated_at": at + 30,
            **({} if waits else {"timings": {"backend_requested": at, "backend_started": at, **ends}}), **more}


def _question(status: str, **more: object) -> dict:
    return {"token": f"q-{status}", "topic_id": TOPIC, "job_key": "job-1", "status": status, "revision": 1, "question_message_id": "om_demo",
            "created_at": TEN + 90, "questions": [{"question": "发哪种？", "options": [{"label": "小图"}]}], **more}


def _stopped_by(who: str) -> tuple:
    return (_job(1, "cancelled", cancel_requested_by=who),)


ASKED = _job(1, "waiting_user")
SITUATIONS = (
    Situation("empty", "还没有任务"),
    Situation("running", "在跑", (_job(1, "running"),)),
    Situation("queued", "在排队", (_job(1, "queued"),)),
    Situation("launch-card", "开工卡等用户点开始", (_job(1, "waiting_workspace"),), launch_card=True),
    Situation("launch-card-gone", "等着开工，卡已经不能点了", (_job(1, "waiting_workspace"),)),
    Situation("stopping", "点了停止还没停下", (_job(1, "cancel_requested"),)),
    Situation("just-stopped", "点了停止，已经没有东西在跑，记录还没收尾", (_job(1, "cancel_requested", execution_status="cancelled", cancel_requested_by="web"),)),
    Situation("stuck", "在跑但很久没动静", (_job(1, "running"),), maybe_stuck=True),
    Situation("next-queued", "上一轮跑完，下一轮在排队", (_job(1, "done"), _job(2, "queued"))),
    Situation("renumbered", "后一个任务的开始时刻反而早", (_job(1, "done"), _job(2, "failed", created_at=TEN))),
    # 问题卡。
    Situation("asked", "问题卡等用户答", (ASKED,), (_question("pending"),)),
    Situation("asked-running", "问着问题又跑起来了", (ASKED, _job(2, "running")), (_question("pending"),)),
    Situation("running-then-wait", "前一个还在跑，后一个停下等回话", (_job(1, "running"), _job(2, "waiting_user"))),
    Situation("unconfirmed", "答案送出去了，没确认送到", (ASKED,), (_question("uncertain"),)),
    Situation("submitting", "答案正在送", (ASKED,), (_question("submitting"),)),
    Situation("held", "问题先交给负责人看", (ASKED,), (_question("pending", display_pending=True, triage={"state": "held"}),)),
    Situation("not-shown-yet", "问题还没到给用户看的时候，也没交给负责人", (ASKED,), (_question("pending", display_pending=True),)),
    Situation("card-unsent", "问题卡还没发出去", (ASKED,), (_question("pending", question_message_id=""),)),
    Situation("body-unconfirmed", "正文没确认送到，问题卡先不算", (ASKED,), (_question("pending", body_delivery_required=True),)),
    Situation("live-orphan", "跑的时候当场问的，那一轮已经结束了", (_job(1, "done"),), (_question("pending", native_live_question=True),)),
    Situation("answered", "答过了，接着跑完了", (_job(1, "done"),), (_question("answered"),)),
    Situation("superseded", "问题被新的一张顶掉了", (_job(1, "done"),), (_question("superseded"),)),
    Situation("set-aside", "问题用户点了不处理", (ASKED,), (_question("set_aside"),)),
    Situation("plain-wait", "停下等回话，没有问题卡", (ASKED,)),
    # 收尾。
    Situation("done-seen", "跑完，看过了", (_job(1, "done"),)),
    Situation("done-unseen", "跑完，还没看", (_job(1, "done"),), seen=False),
    Situation("marked-unseen", "看过了，又手动标成未读", (_job(1, "done"),), marked=True),
    Situation("lead-reported", "负责人向用户汇报过，还没看", (_job(1, "done"),), seen=False, reported=True),
    Situation("failed", "没跑成", (_job(1, "failed"),)),
    Situation("interrupted", "被打断", (_job(1, "interrupted"),)),
    Situation("cancelled-owner", "用户停的", _stopped_by("web")),
    Situation("cancelled-lead", "负责人停的", _stopped_by("lead")),
    Situation("cancelled-guard", "专项暂停时停的", _stopped_by("guard")),
    Situation("cancelled-member", "群里别人停的", _stopped_by("member")),
    Situation("cancelled-proxy", "代答停的", _stopped_by("proxy")),
    Situation("cancelled-unknown", "被停了，没记是谁停的", (_job(1, "cancelled"),)),
    Situation("never-started", "没开始就撤了", (_job(1, "cancelled", never_started=True, timings={}),)),
    Situation("done-then-withdrawn", "跑完后又排了一条，没开始就撤了", (_job(1, "done"), _job(2, "cancelled", never_started=True, timings={}))),
    Situation("done-then-untimed", "跑完后又停了一条，只看得出它没跑过", (_job(1, "done"), _job(2, "cancelled", timings={}))),
    Situation("done-then-quiet", "没跑成，后来一条判了不用回", (_job(1, "failed"), _job(2, "done", quiet_skip=True))),
    Situation("merged", "后发的一句并进了在跑的那轮", (_job(1, "running"), _job(2, "cancelled", merged_into_job_id=1, timings={}))),
    # 由下一轮接着做的：看它前面那一轮。
    Situation("continued", "前一轮跑完了", (_job(1, "done"), _job(2, "continued"))),
    Situation("continued-unseen", "前一轮跑完了，还没看", (_job(1, "done"), _job(2, "continued")), seen=False),
    Situation("continued-marked", "前一轮跑完了，又手动标成未读", (_job(1, "done"), _job(2, "continued")), marked=True),
    Situation("continued-failed", "前一轮没跑成", (_job(1, "failed"), _job(2, "continued"))),
    Situation("continued-wait", "前一轮停下等回话", (ASKED, _job(2, "continued"))),
    Situation("continued-alone", "前面没有别的", (_job(1, "continued"),)),
    # 谁在盯。
    Situation("delegated", "交给负责人盯", (_job(1, "done"),), custody="delegated"),
    Situation("owner-driven", "用户自己盯", (_job(1, "done"),), custody="owner_driven"),
)


def _records(case: Situation) -> list[dict]:
    """主进程看任务记录的样子：按任务号排，点了停止而已经没有东西在跑的就算停了。"""
    return [jobs.as_shown(record) for record in sorted(case.records, key=board_read.job_number)]


def _main_latest(case: Situation) -> dict | None:
    return next((record for record in reversed(_records(case)) if not board_read.unrun(record)), None)


def _main_marked(case: Situation) -> bool:
    entry = desk_state.DeskEntry(unseen_mark=desk_state.UnseenMark(at=NOW + 1)) if case.marked else None
    return desk_state.is_manual_unseen(TOPIC, {TOPIC: NOW}, entry)


def _main_unread(case: Situation) -> bool:
    """看板那一份读法认不认它有没看过的结果（board_read.unseen），或者他手动标了未读。"""
    told = {TOPIC: board_read.LeadAttention(at=NOW - 60, kind="report", job_key="job-1")} if case.reported else None
    found = board_read.groups(case.questions, _records(case), {TOPIC: NOW} if case.seen else {}, NOW, lead_attentions=told)
    return TOPIC in board_read.unseen(found) or _main_marked(case)


def _main_tone(case: Situation) -> str:
    return web_collect.Collector.tone(_records(case), _main_latest(case), list(case.questions), _main_unread(case) and not case.reported,
                                      {"maybe_stuck": case.maybe_stuck}, starts=case.launch_card)


def _main_unseen(case: Situation) -> bool:
    """同 Collector.topic_items 里就地算的那一行：专项负责人的对话照看板的读法，普通话题要它的状态正好是“有结果”，或者手动标过。"""
    return _main_unread(case) if case.reported else _main_tone(case) == "result" or _main_marked(case)


def _main_custody(case: Situation) -> str:
    entries = {TOPIC: desk_state.DeskEntry(custody=case.custody)} if case.custody else {}
    with mock.patch.dict(os.environ, {projects.ENV: "1"}):
        return desk_state.effective_custody(NOWHERE, TOPIC, entries=entries, member_of=PROJECT if case.custody else "")


def _hub_topic(case: Situation) -> dict:
    meta = {"topic_number": 1, "title": "", "retired": "", "project_id": "", "custody": _main_custody(case), "updated_at": NOW}
    copier = page_copy.PageCopier(NOWHERE, role="web", version="test", lock_root=str(NOWHERE))
    row, _ = copier._prepare_topic_row(TOPIC, meta, CHAT, remember=False, topic_doc={"chat_id": CHAT})
    return read_views.topic_object(row)


def _hub_turns(case: Situation) -> list[dict]:
    return [read_views.turn_object(page_copy.encode_turn_row(record["key"], record)[0]) for record in case.records]


def _hub_question_rows(case: Situation) -> list[dict | None]:
    return [page_copy.encode_question_row(NOWHERE, each["token"], each, exists_in_db=True)[0] for each in case.questions]


def _hub_summary(case: Situation) -> tuple[str, str | None]:
    return read_views.summarize_topic_turns(_hub_turns(case), [read_views.question_object(row) for row in _hub_question_rows(case) if row])


HOOKS = (
    Hook("tone", "话题的状态", "covey.app.web.web_collect:Collector.tone", "covey.hub.read_views:compute_topic_tone",
         "covey/core/topic_state.py", _main_tone, lambda case: _hub_summary(case)[0]),
    Hook("latest", "最新的一轮是哪一个（主进程按任务号，直连服务按开始时刻）", "covey.core.board_read:job_number", "covey.hub.read_views:_turn_sort_key",
         "covey/core/board_read.py（已经在 core，直连服务改成按任务号）",
         lambda case: (_main_latest(case) or {}).get("key"), lambda case: _hub_summary(case)[1]),
    Hook("ran", "哪几轮算数（没开始就撤的、并进别轮的、判了不用回的不算）", "covey.core.board_read:unrun", "covey.hub.read_views:_is_valid_turn",
         "covey/core/board_read.py（已经在 core，直连服务改成调它）",
         lambda case: [record["job_id"] for record in _records(case) if not board_read.unrun(record)],
         lambda case: [turn["job_id"] for turn in _hub_turns(case) if read_views._is_valid_turn(turn)]),
    Hook("asks", "算不算在等用户", "covey.core.waiting:waiting_on", "covey.hub.read_views:question_status",
         "covey/core/waiting.py（已经在 core，直连服务改成调它）",
         lambda case: waiting.waiting_on(_records(case), case.questions).kind == waiting.KIND_QUESTION,
         lambda case: any(read_views.question_status(row) in ("open", "uncertain") for row in _hub_question_rows(case) if row)),
    Hook("question", "问题卡的状态词（没有这一行是 None）", "covey.app.web.web_pairing:question_body", "covey.core.page_copy:encode_question_row",
         "covey/core/waiting.py（两张对照表合成一张）",
         lambda case: [(web_pairing.question_body(each, TOPIC, 1) or {}).get("state") for each in case.questions],
         lambda case: [row and read_views.question_status(row) for row in _hub_question_rows(case)]),
    Hook("custody", "谁在盯", "covey.core.desk_state:effective_custody", "covey.hub.read_views:normalize_custody",
         "covey/core/desk_state.py（已经在 core，直连服务照原词给页面，不另译）",
         _main_custody, lambda case: _hub_topic(case)["custody"], only=("done-seen", "delegated", "owner-driven")),
    Hook("unseen", "有结果没看", "covey.core.board_read:unseen", "covey.hub.read_views:topic_object",
         "covey/core/board_read.py（已经在 core；直连服务读得到这一列，缺的是主进程把它写进页面库）",
         _main_unseen, lambda case: _hub_topic(case)["unread"]),
    Hook("word", "旧页面用的状态词", "covey.app.web.web_collect:STATE_BY_TONE", "", "covey/core/topic_state.py",
         lambda case: web_collect.STATE_BY_TONE[_main_tone(case)]),
    Hook("view", "分组、要不要紧、在不在跑、排第几", "covey.app.web.web_collect:topic_view", "", "covey/core/topic_state.py",
         lambda case: web_collect.topic_view(_main_tone(case), unseen=_main_unseen(case))),
    Hook("counts", "专项里几个话题、几个等、几个在跑", "web/shared/topicView.ts:countProjectTopics", "", "covey/core/topic_state.py"),
)

# （哪一处，哪种情形）：（主进程算的，直连服务算的）。页面照主进程的显示，所以要改的都是直连服务这边。
KNOWN_DIFFERENCES: dict[tuple[str, str], tuple[object, object]] = {
    ("tone", "launch-card"): ("waiting", "queued"),
    ("tone", "launch-card-gone"): ("idle", "queued"),
    ("tone", "stuck"): ("stuck", "running"),
    ("tone", "renumbered"): ("stopped", "done"),
    ("tone", "running-then-wait"): ("running", "waiting"),
    ("tone", "unconfirmed"): ("running", "waiting"),
    ("tone", "submitting"): ("running", "waiting"),
    ("tone", "held"): ("running", "waiting"),
    ("tone", "not-shown-yet"): ("running", "waiting"),
    ("tone", "card-unsent"): ("running", "waiting"),
    ("tone", "body-unconfirmed"): ("running", "waiting"),
    ("tone", "live-orphan"): ("done", "waiting"),
    ("tone", "set-aside"): ("done", "waiting"),
    ("tone", "done-unseen"): ("result", "done"),
    ("tone", "marked-unseen"): ("result", "done"),
    ("tone", "cancelled-guard"): ("stopped", "cancelled"),
    ("tone", "cancelled-member"): ("stopped", "cancelled"),
    ("tone", "cancelled-proxy"): ("stopped", "cancelled"),
    ("tone", "cancelled-unknown"): ("stopped", "cancelled"),
    ("tone", "never-started"): ("cancelled", "idle"),
    ("tone", "done-then-untimed"): ("done", "cancelled"),
    ("tone", "done-then-quiet"): ("stopped", "done"),
    ("tone", "continued-marked"): ("result", "done"),
    ("tone", "continued-failed"): ("stopped", "done"),
    ("tone", "continued-wait"): ("waiting", "done"),
    ("tone", "continued-alone"): ("idle", "done"),
    ("latest", "renumbered"): ("job-2", "job-1"),
    ("latest", "done-then-untimed"): ("job-1", "job-2"),
    ("latest", "done-then-quiet"): ("job-1", "job-2"),
    ("ran", "done-then-untimed"): ([1], [1, 2]),
    ("ran", "done-then-quiet"): ([1], [1, 2]),
    ("asks", "unconfirmed"): (False, True),
    ("asks", "live-orphan"): (False, True),
    ("question", "unconfirmed"): (["answered"], ["uncertain"]),
    ("question", "submitting"): (["answered"], ["submitting"]),
    ("question", "held"): ([None], ["held"]),
    ("question", "set-aside"): (["answered"], ["cancelled"]),
    ("custody", "done-seen"): ("owner_driven", "owner"),
    ("custody", "delegated"): ("delegated", "lead"),
    ("custody", "owner-driven"): ("owner_driven", "owner"),
    ("unseen", "done-unseen"): (True, False),
    ("unseen", "marked-unseen"): (True, False),
    ("unseen", "lead-reported"): (True, False),
    ("unseen", "continued-marked"): (True, False),
}


def differences() -> dict[tuple[str, str], tuple[object, object]]:
    """两边都有的每一处，在每个情形下不一样的：（主进程的，直连服务的）。"""
    out = {}
    for hook in HOOKS:
        if hook.main_says is None or hook.hub_says is None:
            continue
        for case in SITUATIONS:
            if hook.only and case.id not in hook.only:
                continue
            main, hub = hook.main_says(case), hook.hub_says(case)
            if main != hub:
                out[hook.id, case.id] = (main, hub)
    return out
