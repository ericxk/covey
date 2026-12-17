"""负责人直连 (docs/projects.md#负责人直连): ``project_peer_send``, a project's lead handing an ask straight to another project's
lead, without the butler's hop (``projects_list`` gives a lead the others' id, name, state and goal line alone,
app/butler/butler_projects.py lead_directory).

- The call queues a new turn of the other lead at once (message id ``peer-<hash>``, core/message_ref.py), never a supplement to
  the turn it runs: its words are the asking lead's (轮次来源 ``relay`` through ``lead``, asserted by the lead, core/turn_source.py;
  the owner's words of the asking turn, when he is in it, quoted in its prompt), so it is not a turn the owner is in, and its
  handoff carries the ``cross_project_ask`` anchor, so neither that turn nor its continuations pass the ask on again
  (app/butler/butler_asks.py cross_project_ask_for_turn: one hop).
- One ``butler-asks`` record a call (``target`` peer, keyed ``<asking turn>:peer:<project id>``) whose one target is the
  other project: the state machine of the butler's project_send settles it (butler_asks answered, ``_downstream_answered``,
  reconcile_waiting), the receipts in both threads and on the web page are the same ones, and ``back`` brings the answer
  back: into the asking lead's inbox, or, when the asking turn took a member topic's ``ask_lead(back=True)``, into that topic
  as its 协作 hand-back (app/butler/butler_topics.py link_back with the record's key, butler_asks ``_deliver_back``).
- Guards: a one-way handover (``back`` false) only in a turn the owner is in; a turn he is not in may consult one project a
  turn and RATE_MAX a project in RATE_SECONDS; the same words to the same project go once in SAME_DAYS days; only a project
  on, or folded away for idleness (opened again), is reached. What a lead does not know the owner of, a new project, a
  topic of its own, a 周期任务 or the global memory stay the butler's (``project_ask_butler``)."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from covey.app.butler import butler_asks, butler_projects, butler_topics
from covey.app.butler.butler_env import reply
from covey.app.butler.butler_handoff import build_handoff
from covey.app.project import project_loop
from covey.core import projects, turn_source
from covey.core.history_storage import append_history, maybe_save_full_text
from covey.core.jobs import find_job_record
from covey.core.locks import resource_lock
from covey.core.state import read_for_write, read_object, write_json
from covey.core.text import cut
from covey.core.topics import topic_label

PREFIX = "peer-"  # The message id of the turn a call queues (core/message_ref.py BRIDGE_SYNTHETIC_PREFIXES).
RATE_SECONDS = 600  # A project's calls in turns the owner is not in: at most RATE_MAX in this long.
RATE_MAX = 2
HOP = ("这一轮是别的专项转来的（或它的续接），不能再直接找别的专项（只转一跳）：直接在本轮给出意见和依据，"
       "答完 Bridge 会自动处理交回。")
AWAY = ("单向移交（back=false）只能在用户在场的一轮用：叫醒轮里要对方给意见用 back=true，结论会自动交回；"
        "要把事交给对方，等用户在场时再移交，或用 project_note（report=true）告诉用户。")
HEAD = "[Bridge 直连] 专项「{name}」（id={pid}）的负责人直接找你，没有经过管家。"
BACK_WORDS = ("这是征询：在本轮直接给出明确结论和依据，不要用 project_ask_butler 或 project_peer_send 转出去（只转一跳）；"
              "这一轮答完，Bridge 会自动把结论交回{to}，你照常回复用户。")
HANDOVER_WORDS = ("这是单向移交：用户说这件事归你的专项，你的回复直接发给用户，不交回对方；按本专项的做法处理"
                  "（开话题、派活、记决定），不要再转出去。")
AWAY_WORDS = "用户不在场：这一轮是对方负责人自己发起的，别替用户拍板，要用户定的用 project_ask 问。"
SHOWN = "↪ 专项「{name}」负责人直接转来（{how}）：{ask}"


def send(env, request, pid, record, *, owner) -> dict:
    """project_peer_send of the lead of project ``pid`` (``record``), its arguments checked here; ``owner``: whether the
    owner is in the calling turn (app/project/project_tools.py owner_in). Raises ValueError with what to do instead."""
    if not butler_asks.enabled():
        raise ValueError("管家没有开：负责人直连的回执和交回记在管家的转交记录里，现在用不了。")
    ask = " ".join(str(request.args.get("ask") or "").split())
    raw_back = request.args.get("back")
    if raw_back is not None and not isinstance(raw_back, bool):
        raise ValueError("back 只能是布尔值 true 或 false")
    back = raw_back is True
    if not ask:
        raise ValueError("ask 不能为空：写清要对方答或办什么，背景一起写上。")
    state, chat = Path(env.state_dir), str(record.get("chat_id") or "")
    job = find_job_record(state, request.job_key) or {}
    topic = str(job.get("topic_id") or "")
    if butler_asks.cross_project_ask_for_turn(state, request.job_key, topic):
        raise ValueError(HOP)
    if not back and not owner:
        raise ValueError(AWAY)
    target = butler_projects.find_project(state, chat, request.args.get("pid"))
    if isinstance(target, str):
        raise ValueError(target)
    name = cut(" ".join(str(target.get("name") or "").split()), projects.NAME_CHARS) or "专项"
    if target["id"] == pid:
        raise ValueError("这是本专项自己，不用转：直接做。")
    if projects.state_of(target) != projects.ACTIVE and not projects.folded(target):
        said = butler_projects.STATE_WORDS.get(projects.state_of(target), projects.state_of(target))
        raise ValueError(f"专项「{name}」现在是{said}，负责人直连只找在做或收起的专项；要重开它，用 project_ask_butler 转管家。")
    key = f"{request.job_key}:peer:{target['id']}"
    path, now = butler_asks.record_path(state, key), time.time()
    sent = [row for row in peer_records(state) if row.get("state") == "sent"]
    words = butler_asks.same_words(ask)
    if any(row.get("topic_id") == topic and row.get("peer_project_id") == target["id"]
           and butler_asks.same_words(row.get("ask")) == words
           and now - float(row.get("at") or 0) < butler_asks.SAME_DAYS * 86400 for row in sent):
        return reply(True, f"同一件事 {butler_asks.SAME_DAYS} 天内已经直接转给专项「{name}」负责人了，这次不再重复转。",
                     duplicate=True, project_id=target["id"])
    if not owner:
        if any(row.get("lead_job") == request.job_key for row in sent):
            raise ValueError("用户不在场的一轮最多直接找一个专项：先等这一个的结论交回。")
        if sum(1 for row in sent if row.get("project_id") == pid and now - float(row.get("at") or 0) < RATE_SECONDS) >= RATE_MAX:
            raise ValueError(f"用户不在场时，本专项 {RATE_SECONDS // 60} 分钟内最多直接找别的专项 {RATE_MAX} 次：先等已转的结论交回。")
    found = butler_projects.lead_target(env, target)
    if found is None:
        raise ValueError(f"专项「{name}」的负责人话题读不到，这次没有转。")
    app, ctx = found
    own = cut(" ".join(str(record.get("name") or "").split()), projects.NAME_CHARS) or "专项"
    hand = butler_asks.back_of(state, request.job_key) if back else {}
    member = str(hand.get("topic") or "") if hand.get("via") == butler_asks.TARGET_LEAD else ""
    mid = PREFIX + hashlib.blake2b(key.encode(), digest_size=12).hexdigest()
    first = str(job.get("message_id") or "")
    # The words are the asking lead's, the owner there or not (his, when he is, are quoted in the prompt): the other lead's
    # turn is not one he is in, and the page shows the line as that lead's, never as his message handed on.
    source = turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_LEAD, via="lead")
    cross = {"ask_key": key, "source_project_id": pid, "source_project_name": own, "source_topic_id": topic,
             "back": back, "request_token": mid}
    to = f"话题 {topic_label(state, member) or member[:8]}" if member else f"专项「{own}」负责人"
    parts = [HEAD.format(name=own, pid=pid) + (BACK_WORDS.format(to=to) if back else HANDOVER_WORDS)
             + ("" if owner else AWAY_WORDS), "对方负责人的说明：\n" + ask]
    if owner and first:
        quoted = butler_asks.summarize_words(butler_asks.owner_words(state, topic, first, request.job_key))
        if quoted:
            parts.append(f"用户在专项「{own}」那一轮的原话（开头）：\n{quoted}")
    prompt = "\n\n".join(parts)
    shown = SHOWN.format(name=own, how="征询" if back else "移交", ask=ask)
    handoff = build_handoff("project_peer_send", by="lead", task_text=ask,
                            meta={"from_job_key": request.job_key, "project_id": str(target["id"]), "cross_project_ask": cross})
    mine = {"job_key": key, "lead_job": request.job_key, "job_id": job.get("job_id"), "topic_id": topic, "chat_id": chat,
            "ask": ask, "why": "负责人直连", "target": butler_asks.TARGET_PEER, "from_lead": True, "project_id": pid,
            "project_name": own, "peer_project_id": str(target["id"]), **({"back": True} if back else {}),
            **({"hand_back": {"topic": member}} if member else {}), "owner_present": bool(owner), "text": shown,
            "state": "sending", "at": now}
    with resource_lock("butler-ask", str(path)):
        if path.exists() and read_for_write(path):
            return reply(True, f"这一轮已经直接转给专项「{name}」负责人了，不再重复转。", duplicate=True, project_id=target["id"])
        write_json(path, mine, ensure_ascii=False, indent=2)
    queued, refused = find_job_record(state, mid), ""
    if not queued:
        refused = app.submission.precheck(ctx, chat, mid)
    if not queued and not refused:
        full_path = maybe_save_full_text(ctx.history_path, mid, shown, prompt)
        append_history(ctx.history_path, "user", shown, {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
        queued = app.submission.enqueue_chat_job(ctx, shown, chat, mid, prompt_content=prompt, title=name,
                                                 **({"source": source} if source else {}), handoff=handoff)
    if not queued:
        # Nothing reached the other lead: no record is left to say it went (the same words may go again later).
        with resource_lock("butler-ask", str(path)):
            path.unlink(missing_ok=True)
        raise ValueError(f"专项「{name}」负责人的下一轮没有提交：{refused or '模型配置无法确认'}。这次没有转。")
    if projects.folded(target):  # New work for a project folded away for idleness opens it (not the owner speaking to it).
        projects.update(state, target["id"], project_loop.reopen)
    line = butler_asks.forwarded_line(mine, name, butler_asks.asker_label(state, topic, chat))
    tp = {"project_id": str(target["id"]), "project_name": name, "lead_topic_id": str(target["lead_topic_id"]),
          "job_key": mid, "request_token": mid, "steered": False, "at": now, "phase": "queued"}
    with resource_lock("butler-ask", str(path)):
        current = read_for_write(path) if path.exists() else {}
        write_json(path, {**mine, **current, "state": "sent", "message_id": mid, "sent_at": now, "target_projects": [tp],
                          "lifecycle": "running", "lifecycle_at": now, "lifecycle_job": mid,
                          "status_receipts": [{"at": now, "lifecycle": "running", "job": mid, "line": line}]},
                   ensure_ascii=False, indent=2)
    env.runtime.log(f"peer send project={pid[:8]} to={str(target['id'])[:8]} back={back} owner={bool(owner)} message={mid[-8:]}")
    if not back:
        return reply(True, f"已直接移交给专项「{name}」负责人（它开了新的一轮）：它的回复直接发给用户，不交回这里，不用等。"
                     f"回复里一句话说已移交给专项「{name}」。", project_id=target["id"], back=False, job_key=mid)
    linked = butler_topics.link_back(env, request, ctx, str(target["lead_topic_id"]), text=ask, handover=key) if member else ""
    went = (f"{linked}。" if linked else
            "对方答完，Bridge 会把结论摘要和全文路径写进本专项收件箱并叫醒你，不用干等。")
    return reply(True, f"已直接转给专项「{name}」负责人（它开了新的一轮）：{went}回复里一句话说已直接找专项「{name}」负责人、"
                 "答完会自动交回。", project_id=target["id"], back=True, job_key=mid)


def peer_records(state) -> list:
    """The ``butler-asks`` records of 负责人直连 (``target`` peer), as saved."""
    try:
        paths = list((Path(state) / butler_asks.FOLDER).glob("*.json"))
    except OSError:
        return []
    return [record for record in map(read_object, paths) if record.get("target") == butler_asks.TARGET_PEER]
