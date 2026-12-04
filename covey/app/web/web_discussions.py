"""讨论组 and the leads' profiles on the web page (docs/web.md 数据约定 v66): what the page reads of them and what it may do.

What is pushed (``listing`` and ``view``, as settings items: app/web/web_sync.py push_discussions):
- ``discussions`` (core/web_sync.py DISCUSSIONS_KEY): whether 讨论组 and 接力 are on, the members the page may put in (the
  projects that are on, each with its lead's profile, and the butler), every discussion of the private chat, the latest
  changed first (its members, 牵头人, state, last line, 接力 now and the round's state), and the 大厅's 接力 now.
- ``discussion:<id>`` (core/web_sync.py DISCUSSION_KEY_RE): one discussion's timeline, the newest TIMELINE_ROWS (TIMELINE_BYTES) of
  messages.jsonl in order (the owner's and the other people's messages and each member's reply: core/discussions.py), each
  with its speaker's name and picture; a person's message with its 认领 (who took it, by which layer, why, how sure:
  core/discussion_claim.py) and the 接力 that answers it (core/baton.py: order, each leg's state); a member's reply with the
  leg it was. Then the round (core/discussion_rounds.py) with its limits, and the discussion's 接力 still kept.

What the page may do (``DiscussionOps``; app/web/web_ops.py ``Ops.run`` hands these kinds here):
- ``project_create``: a project the owner makes from the page, with its lead's profile (and 常驻) at once
  (app/project/projects.py ``Projects.open_custom``: the same steps as a direct start).
- ``lead_profile_set``: an existing project's lead's profile changed (core/projects.py save_lead_profile).
- ``discuss_create``, ``discuss_update`` (rename, members, 牵头人, 暂停 / 恢复), ``discuss_remove``: app/discussions/engine.py.
- ``discuss_say``: the owner's words in a discussion (@ members in order, a quote of a message, files), 认领 as a Feishu
  message's would be (app/discussions/engine.py ``hear``): no @ goes through the rules, the router, the 牵头人.
- ``discuss_reassign`` (一键改派) and ``discuss_stop`` (一键停止: a discussion's 接力, or with ``room`` the 大厅's).

The op names are at most 16 characters (the page's outbox ``kind`` column): hence ``discuss_`` for 讨论组.
"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path

from covey.app.collab import baton
from covey.app.discussions import engine
from covey.app.web import web_files
from covey.core import avatars, discussion_claim as claim, discussion_rounds as rounds, discussions, projects, web_sync
from covey.core import baton as chains
from covey.core.collab import BATON_MAX
from covey.core.text import cut

TIMELINE_ROWS = 200  # Of a discussion's messages in its item, the newest (the rest are counted: ``omitted``).
TIMELINE_BYTES = 200_000  # Of their words (UTF-8), the newest first: a settings item stays under the page's 256 KB a key.
LAST_CHARS = 80  # Of a discussion's last line in the list.
CHAINS_SHOWN = 10  # Of a scope's 接力, the newest.
NAME_CHARS = 40  # A project's name the page gives (the butler's topic_start's title).
TITLE_CHARS = 60  # A discussion's title (core/discussions.py create cuts it there).
GOAL_CHARS = 2000
SAY_CHARS = 20000  # As app/web/web_ops.py SAY_CHARS.
BUTLER_PICTURE = avatars.BUTLER
OFF = "讨论组没有打开（COVEY_DISCUSSIONS=1 打开）"


# What is pushed ---------------------------------------------------------------------------------------------------------

def picture(state, chat, key, profile) -> str:
    """The picture the page draws for ``key``: the butler's; a lead's own when its profile names one of core/avatars.py POOL,
    else the one the project has in ``chat`` (core/avatars.py lead_name: the Feishu cards' too). An image key is Feishu's,
    not the page's: the project's own then."""
    if key == discussions.BUTLER_KEY:
        return BUTLER_PICTURE
    if profile.avatar in avatars.POOL:
        return profile.avatar
    return avatars.lead_name(state, chat, key)


def profile_data(record) -> dict:
    """The project item's ``lead_profile`` (v66): the five fields as the owner gave them ('' and false: not given)."""
    return dataclasses.asdict(projects.lead_profile(record))


def member_data(state, chat, key, pictures) -> dict:
    """A member as the page shows it: its key and kind, name, picture, scope, whether it is standing, its project's name."""
    found = discussions.profile_of(state, key)
    if key not in pictures:
        pictures[key] = picture(state, chat, key, found)
    record = projects.read_record(state, key) if key != discussions.BUTLER_KEY else {}
    return {"key": key, "kind": discussions.kind_of(key), "name": found.name, "avatar": pictures[key], "scope": found.scope,
            "standing": found.standing, "project": str(record.get("name") or "")}


def candidates(state, chat, pictures) -> list:
    """The members the page may put into a discussion: the butler, then each project of ``chat`` that is on."""
    rows = [member_data(state, chat, discussions.BUTLER_KEY, pictures)]
    for record in projects.records(state, chat):
        if projects.state_of(record) in (projects.ACTIVE, projects.PAUSED):
            rows.append(member_data(state, chat, record["id"], pictures))
    return rows


def chain_data(chain) -> dict:
    return {"id": chain.id, "root": chain.root, "message_id": chain.message or chain.root, "state": chain.state,
            "reason": chain.reason, "order": list(chain.order), "at": chain.at,
            "legs": [{"member": leg.member, "state": leg.state, "hop": leg.hop, "queued_at": leg.queued_at,
                      "ended_at": leg.ended_at, "reason": leg.reason} for leg in chain.legs]}


def round_data(found) -> dict:
    return {"number": found.number, "root": found.root, "state": found.state, "hops": found.hops, "total": found.total,
            "speaks": [{"member": member, "times": times} for member, times in found.speaks], "reason": found.reason,
            "at": found.at, "limits": {"hops": rounds.MAX_HOPS, "per_member": rounds.PER_MEMBER,
                                       "per_round": rounds.PER_ROUND}}


def claim_data(decision) -> dict:
    """A message's 认领 as the page shows it: who takes it (``members``, in order; [] nobody), by which layer (``by``: rule,
    router, fallback, reassigned), the rule, why, how sure (None: no model was asked), why the router did not decide."""
    return {"message_id": decision.message_id, "members": list(decision.members), "by": decision.layer,
            "rule": decision.rule, "reason": decision.reason, "confidence": decision.confidence, "code": decision.code,
            "at": decision.at, "previous": [{"members": list(row.get("members") or ()), "by": str(row.get("layer") or ""),
                                             "reason": str(row.get("reason") or ""), "confidence": row.get("confidence"),
                                             "at": row.get("at") or 0} for row in decision.previous if isinstance(row, dict)]}


def leg_of(message_id, kept) -> dict | None:
    """The leg a member's reply was (its message id is the leg's ``-said``: app/discussions/seats.py heard), None for another."""
    if not message_id.endswith("-said") or not chains.own_message(message_id):
        return None
    leg_message = message_id[:-len("-said")]
    for chain in kept:
        for number, leg in enumerate(chain.legs):
            if leg.message_id == leg_message:
                return {"chain": chain.id, "index": number, "hop": leg.hop, "state": leg.state}
    return None


def summary(state, chat, current, pictures) -> dict:
    """A discussion's row in the list."""
    rows = discussions.messages(state, current.id)
    last = rows[-1] if rows else None
    head = chains.head(chains.read(state, current.id))
    return {"id": current.id, "title": current.title, "state": current.state, "host": current.host,
            "members": [member_data(state, chat, key, pictures) for key in current.keys],
            "created_at": current.created_at, "updated_at": current.updated_at,
            "last": {"name": last.name, "speaker": last.speaker, "text": cut(last.text, LAST_CHARS), "at": last.at}
            if last is not None else None,
            "baton": chain_data(head) if head is not None else None,
            "round": round_data(rounds.read(state, current.id))}


def listing(state, chat) -> dict:
    """The ``discussions`` item (module docstring)."""
    pictures: dict = {}
    room = chains.read(state, rounds.room_scope(chat)) if chat else []
    return {"on": discussions.enabled(), "baton": baton.enabled(),
            "candidates": candidates(state, chat, pictures) if discussions.enabled() else [],
            "items": [summary(state, chat, found, pictures) for found in discussions.listed(state, chat)],
            "room": {"chains": [chain_data(chain) for chain in room[-CHAINS_SHOWN:]],
                     "round": round_data(rounds.read(state, rounds.room_scope(chat))) if chat else None},
            "limits": {"members": discussions.MAX_MEMBERS, "title": TITLE_CHARS, "baton": BATON_MAX}}


def view(state, chat, current) -> dict:
    """The ``discussion:<id>`` item (module docstring)."""
    pictures: dict = {}
    rows = discussions.messages(state, current.id)
    kept = chains.read(state, current.id)
    answering = {chain.message or chain.root: chain.id for chain in kept}
    shown, used = [], 0
    for row in reversed(rows[-TIMELINE_ROWS:]):  # The newest that fit in TIMELINE_BYTES: the item stays well under the page's limit.
        used += len(row.text.encode("utf-8"))
        if shown and used > TIMELINE_BYTES:
            break
        shown.append(row)
    lines = []
    for row in reversed(shown):
        line = {"seq": row.seq, "message_id": row.message_id, "at": row.at, "speaker": row.speaker, "who": row.who,
                "name": row.name, "avatar": "", "text": row.text}
        if row.speaker == discussions.MEMBER and row.who:
            if row.who not in pictures:
                pictures[row.who] = picture(state, chat, row.who, discussions.profile_of(state, row.who))
            line["avatar"] = pictures[row.who]
            leg = leg_of(row.message_id, kept)
            if leg is not None:
                line["leg"] = leg
        elif row.speaker in (discussions.OWNER, discussions.PERSON):
            decision = claim.read(state, current.id, row.message_id)
            if decision is not None:
                line["claim"] = claim_data(decision)
            if row.message_id in answering:
                line["chain"] = answering[row.message_id]
        lines.append(line)
    return {"discussion": summary(state, chat, current, pictures),
            "timeline": lines, "omitted": len(rows) - len(shown),
            "chains": [chain_data(chain) for chain in kept[-CHAINS_SHOWN:]],
            "round": round_data(rounds.read(state, current.id))}


def built(state, chat) -> dict:
    """{settings key: data} of every discussion item now: the list, and each discussion of ``chat``'s timeline."""
    found = {web_sync.DISCUSSIONS_KEY: listing(state, chat)}
    for current in discussions.listed(state, chat):
        found[web_sync.DISCUSSION_PREFIX + current.id] = view(state, chat, current)
    return found


def stamps(state, chat) -> tuple:
    """What the items are built from, one stat a file: each discussion's record, messages, decisions and cursors, the
    接力 and round files (a discussion's and the 大厅's), and whether the switches are on. Projects' names and profiles
    are the pass's (``full``)."""
    seen = [discussions.enabled(), baton.enabled()]
    folders = [discussions.folder(state), chains.folder(state), Path(state) / discussions.FOLDER / "rounds"]
    for folder in folders:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            base = folder / name
            paths = [base] if base.is_file() else [base / part for part in ("discussion.json", "messages.jsonl",
                                                                             "claims.jsonl", "cursors.json")]
            for path in paths:
                try:
                    info = path.stat()
                except OSError:
                    continue
                seen.append((str(path), info.st_mtime_ns, info.st_size))
    return tuple(seen)


def switches(harnesses) -> dict:
    """The 设置 snapshot's ``discussions`` (v66): whether 讨论组, 接力 and 群里点名负责人 are on, and the 认领路由's light model:
    COVEY_CLAIM_MODEL as set ('' unset) and the model each of ``harnesses`` (names) would ask (app/assist.py light_model; '' its
    own). The model is the service's environment, not a setting: the page shows it and says where to change it."""
    from covey.app import assist
    from covey.app.project import lead_mentions
    return {"on": discussions.enabled(), "baton": baton.enabled(), "lead_mentions": lead_mentions.enabled(),
            "claim_model": {"env": assist.LIGHT_ENV, "set": cut(assist.light_named(), 200),
                            "models": {name: assist.light_model(name) for name in harnesses}, "editable": False}}


# What the page may do ---------------------------------------------------------------------------------------------------

def words(value, limit, what) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if len(text) > limit:
        raise ValueError(f"{what}最多 {limit} 个字")
    return text


def profile_changes(raw) -> dict:
    """The profile fields the page sent (core/projects.py PROFILE_FIELDS), each checked by core/projects.py checked_profile and a
    picture by core/avatars.py choosable: ValueError saying which and why."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("profile 要是对象")
    changes = dict(raw)
    projects.checked_profile(projects.NO_PROFILE, **changes)
    avatar = changes.get("avatar")
    if isinstance(avatar, str) and avatar.strip() and not avatars.choosable(avatar.strip()):
        raise ValueError("头像要是内置头像（G-1 这类名字）或飞书图片 key")
    return changes


def member_keys(raw) -> list:
    if not isinstance(raw, list) or not all(isinstance(key, str) and key for key in raw):
        raise ValueError("members 要是成员 key 的列表（专项 id 或 butler）")
    return list(dict.fromkeys(raw))


class DiscussionOps:
    """The page's operations of the module docstring. ``ops``: app/web/web_ops.py Ops (its env, the context the engine is called with,
    the page's files). What a discuss_* changed goes up before its ack (app/web/web_sync.py before_ack)."""

    def __init__(self, ops) -> None:
        self.ops = ops

    @property
    def env(self):
        return self.ops.env

    def owner_only(self, what) -> None:
        """ValueError unless the bot's user does it (app/access.py is_owner), as project_stop asks (app/web/web_ops.py owned_project)."""
        runtime = self.ops.runtime
        if runtime.access.is_owner(runtime.owner_open_id or "") is not True:
            raise ValueError(f"只有机器人的使用者能{what}")

    def engine(self):
        found = getattr(self.env, "discussions", None)
        if found is None:
            raise ValueError("当前服务没有讨论组部件（COVEY_DISCUSSIONS=1 打开后重启）")
        return found

    def ctx(self, state, chat):
        return self.ops.collab_ctx(state, chat)

    def discussion(self, state, chat, payload):
        """The discussion ``payload`` names, of ``chat``: ValueError for another chat's, one not found, or 讨论组 off."""
        if not discussions.enabled():
            raise ValueError(OFF)
        self.owner_only("用讨论组")
        key = payload.get("discussion")
        found = discussions.read(state, key) if isinstance(key, str) else None
        if found is None or found.chat_id != chat:
            raise ValueError("找不到这个讨论组，或它不在你的私聊里")
        return found

    def names(self, state, keys) -> str:
        return "、".join(discussions.profile_of(state, key).name for key in keys)

    # -- projects and profiles ------------------------------------------------------------------------------------------

    def project_create(self, state, chat, row, payload) -> str:
        """A project with its lead's profile, made as a direct start makes one (module docstring); the same operation twice finds it."""
        if not projects.enabled():
            raise ValueError("专项没有开")
        self.owner_only("建专项")
        builder = getattr(self.env, "projects", None)
        if builder is None:
            raise ValueError("当前服务没有专项部件")
        name = words(payload.get("name"), NAME_CHARS, "专项名")
        if not name:
            raise ValueError("专项要有名字")
        goal = payload.get("goal") if isinstance(payload.get("goal"), str) else ""
        if len(goal.strip()) > GOAL_CHARS:
            raise ValueError(f"目标最多 {GOAL_CHARS} 个字")
        profile = profile_changes(payload.get("profile"))
        pid = builder.open_custom(chat=chat, name=name, goal=goal.strip(), profile=profile, key=str(row.get("op_id") or ""))
        if not pid:
            raise ValueError(f"专项已经开满 {projects.MAX_ACTIVE} 个，又没有能收起的：先收起或结束一个再建")
        record = projects.read_record(state, pid)
        lead = projects.lead_profile(record).name
        return f"已建专项「{record.get('name') or name}」" + (f"，负责人「{lead}」" if lead else "") + "：专项卡发到私聊，负责人会接着办"

    def lead_profile_set(self, state, chat, row, payload) -> str:
        """The profile of the project ``row`` names (its ``project_key``), changed by ``payload.profile``; '' a text puts it back."""
        record = self.ops.owned_project(state, chat, row, "改")
        changes = profile_changes(payload.get("profile"))
        if not changes:
            raise ValueError("没有要改的负责人资料")
        projects.save_lead_profile(state, record["id"], **changes)
        return "已保存负责人资料"

    # -- discussions ----------------------------------------------------------------------------------------------------

    def discuss_create(self, state, chat, row, payload) -> str:
        if not discussions.enabled():
            raise ValueError(OFF)
        self.owner_only("建讨论组")
        title = words(payload.get("title"), TITLE_CHARS, "讨论组名")
        host = payload.get("host") if isinstance(payload.get("host"), str) else ""
        made = self.engine().create(self.ctx(state, chat), title=title, chat=chat, members=member_keys(payload.get("members")),
                                    host=host)
        return f"已建讨论组「{made.title}」：{self.names(state, made.keys)}，牵头人 {self.names(state, (made.host,))}"

    def discuss_update(self, state, chat, row, payload) -> str:
        """Each of ``members``, ``host``, ``title`` and ``state`` (active, stopped) the payload has, in that order, every one checked
        before the first is done: a refusal leaves the discussion as it was (a member that is no project on is the engine's to
        refuse, and it is the first done)."""
        current = self.discussion(state, chat, payload)
        hub, ctx = self.engine(), self.ctx(state, chat)
        members = member_keys(payload["members"]) if "members" in payload else None
        host = payload.get("host")
        if "host" in payload and (not isinstance(host, str) or host not in (members if members is not None else current.keys)):
            raise ValueError("牵头人要是这个讨论组的成员")
        title = words(payload["title"], TITLE_CHARS, "讨论组名") if "title" in payload else None
        moved = payload.get("state")
        if "state" in payload and moved not in (discussions.ACTIVE, discussions.STOPPED):
            raise ValueError("state 要是 active 或 stopped")
        done = []
        if members is not None:
            hub.set_members(ctx, current.id, members)
            done.append("改了成员")
        if "host" in payload:
            hub.set_host(ctx, current.id, host)
            done.append("换了牵头人")
        if title is not None:
            hub.rename(ctx, current.id, title)
            done.append("改了名")
        if moved == discussions.STOPPED:
            hub.stop(ctx, current.id)
            done.append("暂停了")
        elif moved == discussions.ACTIVE:
            hub.resume(ctx, current.id)
            done.append("恢复了")
        if not done:
            raise ValueError("没有要改的")
        return "讨论组" + "、".join(done)

    def discuss_remove(self, state, chat, row, payload) -> str:
        current = self.discussion(state, chat, payload)
        self.engine().remove(self.ctx(state, chat), current.id)
        return f"已删除讨论组「{current.title}」（记录挪到 discussions/.removed，可以找回）"

    def discuss_say(self, state, chat, row, payload) -> str:
        """The owner's words in a discussion: ``text``, ``mentions`` (member keys in the order picked), ``quote`` (a message id of
        the discussion: a member's reply goes to that member), ``files`` (taken into the discussion's folder and listed after the
        words). What came of it: who takes it, or that the router is deciding."""
        current = self.discussion(state, chat, payload)
        text = payload.get("text").strip() if isinstance(payload.get("text"), str) else ""
        files = web_files.listed(payload.get("files"))
        if not text and not files:
            raise ValueError("话是空的")
        if len(text) > SAY_CHARS:
            raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
        raw = payload.get("mentions") or []
        if not isinstance(raw, list) or not all(isinstance(key, str) for key in raw):
            raise ValueError("mentions 要是成员 key 的列表")
        mentions = tuple(dict.fromkeys(raw))
        strangers = [key for key in mentions if current.member(key) is None]
        if strangers:
            raise ValueError("点到的不是这个讨论组的成员：" + "、".join(cut(key, 12) for key in strangers))
        quote_of = ""
        quoted = payload.get("quote")
        if quoted is not None:
            wanted = quoted.get("message_id") if isinstance(quoted, dict) else None
            said = next((each for each in discussions.messages(state, current.id) if each.message_id == wanted), None)
            if said is None:
                raise ValueError("找不到被引用的那条消息")
            quote_of = said.who if said.speaker == discussions.MEMBER else ""
        if files:
            if self.ops.fetch is None:
                raise ValueError("Covey 现在取不到网页上的附件")
            taken = web_files.fetch(self.ops.fetch, discussions.home(state, current.id) / "incoming_media", files)
            text = web_files.with_files(text, taken)
        message_id = web_sync.PREFIX + str(row.get("op_id"))
        message = claim.Message(message_id, discussions.OWNER, sender=self.ops.runtime.owner_open_id or "", text=text,
                                mentions=mentions, quote_of=quote_of, name="用户")
        did = self.engine().hear(self.ctx(state, chat), current.id, message)
        if did == engine.OFF:
            raise ValueError(OFF)
        if did == engine.MISSING:
            raise ValueError("找不到这个讨论组")
        if current.state != discussions.ACTIVE:
            return "讨论组暂停着：话记下了，没有人接；恢复后再说一句"
        if did == engine.RESUMED:
            return "接着刚才暂停的那一轮"
        if did == engine.ROUTING:
            return "在判断由谁接"
        decision = claim.read(state, current.id, message_id)
        if decision is None or decision.silent:
            return "话记下了，这条不需要谁回"
        return "已交给 " + self.names(state, decision.members) + ("，依次接手" if len(decision.members) > 1 else "")

    def discuss_reassign(self, state, chat, row, payload) -> str:
        """一键改派: ``message_id`` of the discussion goes to ``member``, who speaks on it."""
        current = self.discussion(state, chat, payload)
        member, message_id = payload.get("member"), payload.get("message_id")
        if not isinstance(member, str) or current.member(member) is None:
            raise ValueError("改派要选这个讨论组里的一位成员")
        if not isinstance(message_id, str) or not message_id:
            raise ValueError("改派要说是哪条消息")
        try:
            self.engine().reassign(self.ctx(state, chat), current.id, message_id, member)
        except KeyError:
            raise ValueError("这条消息还没有认领记录，不能改派") from None
        return f"已改派给 {self.names(state, (member,))}"

    def discuss_stop(self, state, chat, row, payload) -> str:
        """一键停止: the 接力 of the discussion ``payload`` names, or with ``room`` true the 大厅's; the discussion stays on."""
        hub = self.engine()
        if payload.get("room") is True:
            count = hub.stop_chain(self.ctx(state, chat), rounds.room_scope(chat), chat=chat)
        else:
            current = self.discussion(state, chat, payload)
            count = hub.stop_chain(self.ctx(state, chat), current.id)
        return f"已停下 {count} 条接力" if count else "没有在接力的"
