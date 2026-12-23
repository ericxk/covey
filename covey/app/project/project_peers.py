"""负责人直连 (docs/projects.md#负责人直连): ``project_peer_send``, a project's lead handing an ask straight to another project's
lead, without the butler's hop (``projects_list`` gives a lead the others' id, name, state and goal line alone,
app/butler/butler_projects.py lead_directory).

- The call queues a new turn of the other lead at once (message id ``peer-<hash>``, core/projects.py PEER_PREFIX), never a
  supplement to the turn it runs: its words are the asking lead's (轮次来源 ``relay`` through ``lead``, asserted by the lead,
  core/turn_source.py; the owner's own message of the asking turn, when he is in it, quoted in its prompt), so it is not a
  turn the owner is in, and its handoff carries the ``cross_project_ask`` anchor, so neither that turn nor its
  continuations pass the ask on again (app/butler/butler_asks.py cross_project_ask_for_turn: one hop).
- One ``butler-asks`` record a call (``target`` peer, keyed ``<asking turn>:peer:<project id>``) whose one target is the
  other project: the state machine of the butler's project_send settles it (butler_asks answered, ``_downstream_answered``,
  reconcile_waiting), the receipts in both threads and on the web page are the same ones, and ``back`` brings the answer
  back: into the asking lead's inbox, or, when the asking turn took one member topic's ``ask_lead(back=True)``, into that
  topic as its 协作 hand-back (app/butler/butler_topics.py link_back with the record's key, linked before the turn is
  queued so an answer never comes before the link; butler_asks ``_deliver_back``).
- The record is written ``sending`` (with the turn's message id and target) before the turn is queued and becomes ``sent``
  once it is (butler_asks peer_sent): a Bridge that stopped in between leaves it for reconcile_waiting, which makes it
  ``sent`` when the turn was queued and removes it when none was after butler_asks.SENDING_SECONDS; the same turn calling
  again finds the same: its turn queued (said once), still in that time (not sent twice), or past it (sent anew, onto
  the hand-back linked for it).
- Guards, under the asking project's lock so concurrent calls count each other: a one-way handover (``back`` false) only
  in a turn the owner is in; a turn he is not in may reach one project, and his absent turns RATE_MAX in RATE_SECONDS;
  the same words to the same project the same way (``back``) go once in SAME_DAYS days unless that one failed or was
  stopped; only a project on, or folded away for idleness (opened again), is reached. What a lead does not know the owner
  of, a new project, a topic of its own, a 周期任务 or the global memory stay the butler's (``project_ask_butler``)."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from covey.app.butler import butler_asks, butler_projects, butler_topics
from covey.app.butler.butler_env import reply
from covey.app.butler.butler_handoff import Asked, build_handoff, quote_block
from covey.app.project import project_loop
from covey.core import collab_records, projects, state_router, turn_source
from covey.core.channel_ids import is_owner_direct_message_id
from covey.core.history_storage import append_history, maybe_save_full_text
from covey.core.jobs import find_job_record
from covey.core.locks import resource_lock
from covey.core.state import write_json
from covey.core.text import cut
from covey.core.topics import topic_label

RATE_SECONDS = 600  # A project's calls in turns the owner is not in: at most RATE_MAX in this long.
RATE_MAX = 2
ASK_CHARS = 4000  # The other lead's turn reads an ask whole: a longer one goes as a file, its path in the ask.
HOP = ("这一轮是别的专项转来的（或它的续接），不能再直接找别的专项（只转一跳）：直接在本轮给出意见和依据，"
       "答完 Bridge 会自动处理交回。")
AWAY = ("单向移交（back=false）只能在用户在场的一轮用：叫醒轮里要对方给意见用 back=true，结论会自动交回；"
        "要把事交给对方，等用户在场时再移交，或用 project_note（report=true，kind=milestone）告诉用户。")
HEAD = "[Bridge 直连] 专项「{name}」（id={pid}）的负责人直接找你，没有经过管家。"
BACK_WORDS = ("这是征询：在本轮直接给出明确结论和依据，不要用 project_ask_butler 或 project_peer_send 转出去（只转一跳）；"
              "这一轮答完，Bridge 会把你的结论直接交回{to}，不向用户推送普通答复卡；只有确实需要用户拍板时才用 project_ask 问。")
HANDOVER_WORDS = ("这是单向移交：用户说这件事归你的专项，你的回复直接发给用户，不交回对方；按本专项的做法处理"
                  "（开话题、派活、记决定），不要再转出去。")
AWAY_WORDS = "用户不在场：这一轮是对方负责人自己发起的，别替用户拍板，要用户定的用 project_ask 问。"
SHOWN = "↪ 专项「{name}」负责人直接转来（{how}）：{ask}"
NOT_LINKED = "本轮接了几个成员话题的求助，分不清这次替谁问，不自动交回它们：结论写进本专项收件箱并叫醒你，你再转给对应话题。"
UNLINKED = "没能约好把结论直接交回话题 {label}：结论写进本专项收件箱并叫醒你，你再转给那个话题。"
INBOX = "对方答完，Bridge 会把结论摘要和全文路径写进本专项收件箱并叫醒你，不用干等。"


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
    if len(ask) > ASK_CHARS:
        raise ValueError(f"ask 最多 {ASK_CHARS} 字（这次 {len(ask)} 字）：写清要点，长材料写成文件、在 ask 里给路径。")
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
    found = butler_projects.lead_target(env, target)
    if found is None:
        raise ValueError(f"专项「{name}」的负责人话题读不到，这次没有转。")
    app, ctx = found
    lead_topic = str(target["lead_topic_id"])
    own = cut(" ".join(str(record.get("name") or "").split()), projects.NAME_CHARS) or "专项"
    key = f"{request.job_key}:peer:{target['id']}"
    path = butler_asks.record_path(state, key)
    mid = projects.PEER_PREFIX + hashlib.blake2b(key.encode(), digest_size=12).hexdigest()
    asked = butler_asks.member_backs(state, butler_asks.handover_chain(state, request.job_key)[2]) if back else []
    hand = asked[0] if len(asked) == 1 else {}  # As back_of: with two or more, none is linked.
    member = str(hand.get("topic") or "") if hand.get("via") == butler_asks.TARGET_LEAD else ""
    # The owner's words are quoted only from a message of his the turn has (his own, the one a wake-up's source names, or
    # those he wrote into a wake-up as it ran: butler_asks steered_in): a wake-up's own lines are the Bridge's.
    said = next((m for m in (str(job.get("message_id") or ""), str(turn_source.origin(job).get("message_id") or ""))
                 if is_owner_direct_message_id(m)), "")
    access = getattr(getattr(env, "runtime", None), "access", None)
    steered = butler_asks.steered_in(state, job, access) if owner else Asked()
    # The words are the asking lead's, the owner there or not (his, when he is, are quoted in the prompt): the other lead's
    # turn is not one he is in, and the page shows the line as that lead's, never as his message handed on.
    source = turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_LEAD, via="lead")
    cross = {"ask_key": key, "source_project_id": pid, "source_project_name": own, "source_topic_id": topic,
             "back": back, "request_token": mid, "owner_present": bool(owner)}
    to = f"话题 {topic_label(state, member) or member[:8]}" if member else f"专项「{own}」负责人"
    parts = [HEAD.format(name=own, pid=pid) + (BACK_WORDS.format(to=to) if back else HANDOVER_WORDS)
             + ("" if owner else AWAY_WORDS), "对方负责人的说明：\n" + ask]
    heard = Asked()
    if owner and projects.wake_turn(job):
        # Its text is the Bridge's and its supplements are not all his (the butler writes into one too): only what woke it,
        # when that was his (he opened the project, he asked for the lead in a member topic), and what ``steered_in`` told is his.
        heard = butler_topics.wake_heard(state, request.job_key, steered)
    elif owner:
        heard = butler_topics.lead_heard(state, request.job_key)
        words = butler_asks.owner_words(state, topic, said, request.job_key) if said and not heard.said else ""
        heard = Asked(said=((words, 0),)) if words else heard
    if heard.said:
        parts.append(f"用户在专项「{own}」那一轮的原话（全文，和上面的说明一起核对）：\n"
                     + quote_block(heard, (state, lead_topic, mid)))
    prompt = "\n\n".join(parts)
    shown = SHOWN.format(name=own, how="征询" if back else "移交", ask=ask)
    handoff = build_handoff("project_peer_send", by="lead", task_text=ask,
                            meta={"from_job_key": request.job_key, "project_id": str(target["id"]), "cross_project_ask": cross})
    now = time.time()
    tp = {"project_id": str(target["id"]), "project_name": name, "lead_topic_id": lead_topic, "job_key": mid,
          "request_token": mid, "steered": False, "at": now, "phase": "queued"}
    mine = {"job_key": key, "lead_job": request.job_key, "job_id": job.get("job_id"), "topic_id": topic, "chat_id": chat,
            "ask": ask, "why": "负责人直连", "target": butler_asks.TARGET_PEER, "from_lead": True, "project_id": pid,
            "project_name": own, "peer_project_id": str(target["id"]), **({"back": True} if back else {}),
            **({"hand_back": {"topic": member, "ask": str(hand.get("job_key") or "")}} if member else {}),
            "owner_present": bool(owner), "text": shown, "state": "sending", "message_id": mid,
            "target_projects": [tp], "at": now}
    # This project's calls one at a time: what each counts (its earlier records, ``sending`` ones too) and the record it
    # writes agree, so two at once do not both pass a limit. The turn is queued outside it.
    with resource_lock("peer-send", pid):
        outcome, current = butler_asks.peer_sent(state, path, now=now)
        if outcome == "sent":
            return reply(True, f"这一轮已经直接转给专项「{name}」负责人了，不再重复转。", duplicate=True, project_id=target["id"])
        if outcome != "expired" and current.get("state") == "sending":
            return reply(True, f"这一轮刚才直接转给专项「{name}」负责人的那次还在排对方那一轮，不再重复转；"
                         f"{butler_asks.SENDING_SECONDS // 60} 分钟后还没有回执再调一次。", duplicate=True, project_id=target["id"])
        # ``expired``: a Bridge that stopped left this call's record ``sending`` past SENDING_SECONDS with no turn queued, and
        # peer_sent removed it. This call sends it now, onto the hand-back linked for it then (hand_back's ``again``); one it
        # does not send ends that hand-back below, as reconcile_waiting would have.
        stale = outcome == "expired"
        rows = [row for row in butler_asks.peer_records(state) if row.get("state") in ("sending", "sent")]
        words = butler_asks.same_words(ask)
        refusal = ""
        duplicate = any(row.get("topic_id") == topic and row.get("peer_project_id") == target["id"]
                        and bool(row.get("back")) == back and row.get("lifecycle") not in ("failed", "skipped")
                        and butler_asks.same_words(row.get("ask")) == words
                        and now - float(row.get("at") or 0) < butler_asks.SAME_DAYS * 86400 for row in rows)
        if not duplicate and not owner and any(row.get("lead_job") == request.job_key for row in rows):
            refusal = "用户不在场的一轮最多直接找一个专项：先等这一个的结论交回。"
        elif not duplicate and not owner and sum(1 for row in rows if row.get("project_id") == pid and not row.get("owner_present")
                                                 and now - float(row.get("at") or 0) < RATE_SECONDS) >= RATE_MAX:
            refusal = f"用户不在场时，本专项 {RATE_SECONDS // 60} 分钟内最多直接找别的专项 {RATE_MAX} 次：先等已转的结论交回。"
        elif not duplicate:
            with resource_lock("butler-ask", str(path)):
                write_json(path, mine, ensure_ascii=False, indent=2)
    if duplicate or refusal:
        if stale and getattr(env, "collab", None) is not None:  # Outside the lock: it may tell the topic.
            env.collab.handover_settled(ctx, chat, handover=key, helper=lead_topic, reason="没有提交给对方")
        if refusal:
            raise ValueError(refusal)
        return reply(True, f"同一件事 {butler_asks.SAME_DAYS} 天内已经直接转给专项「{name}」负责人了，这次不再重复转。",
                     duplicate=True, project_id=target["id"])
    refused = app.submission.precheck(ctx, chat, mid)
    linked = ""
    if not refused and member:
        linked = butler_topics.link_back(env, request, ctx, lead_topic, text=ask, handover=key)
    # Whether the member topic's hand-back is linked is what the 协作 records say: link_back's words also come when it was
    # refused (an ended hand-back: an earlier call of this key that did not go, or reconcile_waiting ended it).
    handing = any(ask.get("handover") == key for rec in collab_records.records(state, chat=chat, open_only=True)
                  for ask in rec.get("asks") or ())
    if member and not handing:
        # Not linked: the answer comes to this project's inbox, never through the ended hand-back of this key (_deliver_back);
        # the record says so before the turn is queued, which may answer at once.
        with resource_lock("butler-ask", str(path)):
            write_json(path, {**mine, "hand_back": {**mine["hand_back"], "linked": False}}, ensure_ascii=False, indent=2)
    queued = None
    if not refused:
        try:
            full_path = maybe_save_full_text(ctx.history_path, mid, shown, prompt)
            append_history(ctx.history_path, "user", shown, {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
            queued = app.submission.enqueue_chat_job(ctx, shown, chat, mid, prompt_content=prompt, title=name,
                                                     **({"source": source} if source else {}), handoff=handoff)
        except Exception as exc:  # noqa: BLE001 - the tool's answer says it; the record goes below
            env.runtime.log(f"peer send not queued project={pid[:8]} to={str(target['id'])[:8]}: {type(exc).__name__}: {cut(str(exc), 160)}")
            refused = f"{type(exc).__name__}: {cut(str(exc), 120)}"
    if not queued:
        # Nothing reached the other lead: no record is left to say it went (the same words may go again later), and a
        # member topic's hand-back linked for it ends with why.
        with resource_lock("butler-ask", str(path)):
            state_router.unlink(path)  # In DB mode a row of the database.
        if (linked or stale) and getattr(env, "collab", None) is not None:
            env.collab.handover_settled(ctx, chat, handover=key, helper=lead_topic, reason="没有提交给对方")
        raise ValueError(f"专项「{name}」负责人的下一轮没有提交：{refused or '模型配置无法确认'}。这次没有转。")
    outcome, _ = butler_asks.peer_sent(state, path)
    if outcome != "sent":  # Its turn is queued: reconcile_waiting makes the record ``sent`` at the next turn's end.
        env.runtime.log(f"peer send record left sending project={pid[:8]} message={mid[-8:]}")
    if projects.folded(target):  # New work for a project folded away for idleness opens it (not the owner speaking to it).
        projects.update(state, target["id"], project_loop.reopen)
    env.runtime.log(f"peer send project={pid[:8]} to={str(target['id'])[:8]} back={back} owner={bool(owner)} message={mid[-8:]}")
    if not back:
        return reply(True, f"已直接移交给专项「{name}」负责人（它开了新的一轮）：它的回复直接发给用户，不交回这里，不用等。"
                     f"回复里一句话说已移交给专项「{name}」。", project_id=target["id"], back=False, job_key=mid)
    if handing:
        went = f"{linked}。"
    elif len(asked) > 1:
        went = NOT_LINKED
    elif member:
        went = UNLINKED.format(label=topic_label(state, member) or member[:8])
    else:
        went = INBOX
    told = "答完会自动交回。" if handing or not asked else "结论回来由你转给发起的话题。"
    return reply(True, f"已直接转给专项「{name}」负责人（它开了新的一轮）：{went}回复里一句话说已直接找专项「{name}」负责人、{told}",
                 project_id=target["id"], back=True, job_key=mid)
