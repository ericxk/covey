"""topics_search, the butler's tool that finds which topic, and which turn of it, a clue came from
(docs/butler.md 按线索找话题): a Feishu link or its token, a path, a keyword. Only for the butler
(app/butler/butler_tools.py ButlerTools runs it; ButlerSearch's thread warms its reads).

Every turn of the owner's private chat's topics is searched, the butler's own excepted (a project's lead's search
leaves out every lead and the other projects' topics as well, ``scope``): the owner's words
(user_text; saved_user_answers in the checkpoint, the answers the Bridge keeps there, count as the owner's too), the
result (final_text), the status line and that turn's checkpoint, every field but the Bridge's own (core/turn_index.py
SKIPPED: bridge_preflight, updated_at, origin), a dict's or a list's values without their keys (artifacts, completed, phase,
topic_gist …; core/turn_index.py ``words``). The turns in jobs/ come from its cache, only the
fields in KEPT taken (turns_of: no copy of whole records); a checkpoint is read once and kept once its job has ended
(status in ENDED: an ended job's checkpoint is not written again, and a compressed one has a new path, read once more), and
ButlerSearch reads them all once in the background after the Bridge starts, so that part of a search is a scan in memory.
The turns 按月归档 put away come from the 老对话全文索引 (core/turn_index.py ``older``, kept up by ButlerSearch's other
thread): the turns whose words may hold a clue, with those words, checked here as the others are; when it cannot answer
(being built, or none on a network disk without COVEY_LOCK_ROOT) the reply says those turns were not searched. No record
lock, no Feishu call, nothing written.

A clue that is a Feishu link is matched by its token; a token also matches when written shortened (its first PREFIX
characters and "…"); a path that is not found whole matches by its last two parts. Both of those are partial. A
keyword matches case-insensitively. Each turn a clue is in says how: 第一次出现 (in its result or checkpoint and in no
earlier turn: most likely made in it), 结果里也有 (the first turn of its topic with it in the result or checkpoint, the
owner having given it or an earlier turn of another topic having had it), 后续沿用 (a later turn of a topic that
already had it there: a checkpoint carries a link along turn after turn), 只是提到 (only in the owner's words). Turns
rank by what they match (a token or path over a keyword, whole over partial, then by how it is there, added over the
clues), then the oldest first: the question is where a thing came from. The ones shown are listed by topic, in the
order of each topic's best, its turns in their order.
"""
from __future__ import annotations

import dataclasses
import re
import time
from pathlib import Path

from covey.app.access import group_label, readable_group_chats, speaker_label
from covey.app.butler.butler_env import reply
from covey.app.butler.butler_tools import hidden_topics, label, title, topic_starter, when
from covey.core.board_read import job_number
from covey.core import butler, butler_tracks, collab, limits, projects
from covey.core import job_archive, turn_index
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import job_file, jobs_dir, topic_turns
from covey.core.state import read_object
from covey.core.store import directory_store
from covey.core.statuses import ENDED
from covey.core.text import stamp
from covey.core.topics import topic_file

LIMIT, MAX_LIMIT = limits.TOPICS_SEARCH_DEFAULT, limits.TOPICS_SEARCH_MAX  # Turns shown.
MAX_CLUES = limits.TOPICS_SEARCH_CLUES_MAX
SNIPPET = 70  # Characters each side of a match.
TITLE_CHARS = 30
PREFIX = 8  # A token written shortened: at least its first 8 characters, then "…" or "...".
DOC_LINK = re.compile(r"/(?:wiki|docx|docs|doc|sheets|sheet|base|bitable|file|slides|mindnotes|minutes|drive/folder)"
                      r"/([A-Za-z0-9]{8,})")
TOKEN = re.compile(r"[A-Za-z0-9]{16,64}")
FIRST, ALSO, LATER, MENTIONED = "第一次出现", "结果里也有", "后续沿用", "只是提到"
CLASS_WEIGHT = {FIRST: 3, ALSO: 2, LATER: 1, MENTIONED: 1}
KEPT = ("key", "topic_id", "chat_id", "sender_id", "job_id", "status", "user_text", "final_text",
        "status_message", "checkpoint_path", "updated_at", "created_at", "workspace_name")  # Of a job record: what a search reads.
KIND_NAMES = {"token": "token", "path": "路径", "keyword": "关键词"}
NOTHING = ("没有命中：话题的记录（用户的话、结果、检查点）里没有这些线索。wiki 链接可先查出它对应的 docx token 再搜，"
           "也可以读文档，用标题或正文里的词再搜；还找不到就告诉用户没找到来源。")

_checkpoints = {}  # Checkpoint path -> its fields, kept once the job has ended.


@dataclasses.dataclass(frozen=True)
class Clue:
    given: str  # As the butler wrote it.
    kind: str  # "token", "path" or "keyword".
    needle: str  # What is looked for; a keyword's in lower case.
    tail: str = ""  # A path's last two parts, looked for when the whole path is not there.

    def needles(self):
        """What the 老对话全文索引 is asked for (core/turn_index.py ``older``): text ``find`` cannot match without."""
        if self.kind == "token":
            return [self.needle[:PREFIX]]  # Whole or written shortened.
        return [self.needle, self.tail] if self.tail else [self.needle]

    def find(self, text, lowered):
        """(start, end, whole) of the clue in ``text`` (``lowered``: its lower case), None when it is not there."""
        if self.kind == "keyword":
            at = lowered.find(self.needle)
            return (at, at + len(self.needle), True) if at >= 0 else None
        at = text.find(self.needle)
        if at >= 0:
            return at, at + len(self.needle), True
        if self.kind == "token":
            for match in re.finditer(re.escape(self.needle[:PREFIX]) + r"([A-Za-z0-9]*)(?:…|\.\.\.)", text):
                if self.needle.startswith(self.needle[:PREFIX] + match.group(1)):
                    return match.start(), match.end(), False
        elif self.tail:
            at = text.find(self.tail)
            if at >= 0:
                return at, at + len(self.tail), False
        return None

    def weight(self, whole):
        return 1 if self.kind == "keyword" else 3 if whole else 2


def clue(raw) -> Clue:
    """The clue ``raw`` names; ValueError for one too short to look for."""
    given = str(raw or "").strip().strip("<>\"'`“”‘’ ")
    link = DOC_LINK.search(given)
    if link:
        return Clue(given, "token", link.group(1))
    if TOKEN.fullmatch(given) and re.search("[A-Za-z]", given) and re.search("[0-9]", given):
        return Clue(given, "token", given)
    if "/" in given and not re.search(r"\s", given):
        whole = given.rstrip("/")
        parts = [part for part in whole.split("/") if part]
        if not parts:  # "/" or "//": an empty needle, found in every text.
            raise ValueError(f"线索“{given}”里没有路径：给一段文件路径，如 docs/report.md")
        return Clue(given, "path", whole, "/".join(parts[-2:]) if len(parts) >= 3 else "")
    if len(given) < 2:
        raise ValueError(f"线索“{given}”太短：给链接、token、路径，或至少两个字的关键词")
    return Clue(given, "keyword", given.lower())


def clues_of(args) -> tuple[list, list]:
    """(the clues searched, the words left out): the first MAX_CLUES different ones are searched and the rest only said back, so a
    model that gives six (Codex does) gets an answer instead of an error that costs it the turn. Different by what is looked
    for (kind and needle: ``ABC``, ``abc`` and ``“abc”`` are one), each said as first written. ValueError for none, or for
    one to search that cannot be (too short, a path of no part)."""
    raw = args.get("clues")
    raw = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    found, left, seen = [], [], set()
    for item in raw:
        text = item.strip() if isinstance(item, str) else ""
        if not text:
            continue
        searched = len(found) < MAX_CLUES
        try:
            one = clue(text)
        except ValueError:
            if searched:
                raise
            one = Clue(text, "keyword", text.lower())  # Only said back: as written.
        if (one.kind, one.needle) in seen:
            continue
        seen.add((one.kind, one.needle))
        if searched:
            found.append(one)
        else:
            left.append(text)
    if not found:
        raise ValueError("clues 要给 1 到 5 条线索：飞书链接或 token、文件路径、关键词")
    return found, left


def checkpoint_of(record) -> dict:
    """The fields of the turn's checkpoint, {} without one; kept once the job has ended."""
    path = str(record.get("checkpoint_path") or "")
    if not path:
        return {}
    if path in _checkpoints:
        return _checkpoints[path]
    data = read_checkpoint(Path(path))
    if record.get("status") in ENDED:
        _checkpoints[path] = data
    return data


def fields(record):
    """(where, text, made) of a turn in jobs/: made is True for its result and checkpoint, False for the owner's words."""
    return turn_index.words(record, checkpoint_of(record))


def snippet(text, start, end):
    left, right = max(0, start - SNIPPET), min(len(text), end + SNIPPET)
    body = " ".join(text[left:right].split())
    return ("…" if left else "") + body + ("…" if right < len(text) else "")


@dataclasses.dataclass
class Hit:
    topic_id: str
    record: dict
    found: list  # (clue index, class, where, snippet, whole) per clue the turn has.
    score: int = 0


def scope(env, chat, lead=""):
    """(chats, keep): the chats searched, the owner's (``chat``) and the registered open groups' (read only), and whether a
    turn's topic is: not the butler's own slots nor a 咨询通道, a group's not a 代答 contact's; for the lead of project
    ``lead`` (the butler's search: '') no project's lead and no other project's topic (butler_tools.py ``hidden_topics``).
    A search reads it once for the turns in jobs/ and the archived ones (``search``)."""
    group_chats = readable_group_chats(env.state_dir, access=env.runtime.access) - {chat}
    allowed = frozenset({chat, *group_chats})
    hidden = hidden_topics(env.state_dir, chat, lead) if lead else frozenset()
    proxy_cache: dict[str, bool] = {}

    def keep(record):
        topic_id = record.get("topic_id")
        record_chat = str(record.get("chat_id") or "")
        if not (isinstance(topic_id, str) and topic_id and record_chat in allowed) or collab.is_channel(topic_id):
            return False
        if topic_id in hidden:
            return False
        if record_chat == chat:
            return (butler_tracks.track_of(topic_id, chat) is None
                    and not (lead and projects.is_lead_topic(env.state_dir, topic_id, chat)))
        if butler.is_butler_topic(topic_id, record_chat):
            return False
        if topic_id not in proxy_cache:
            proxy_cache[topic_id] = bool(read_object(topic_file(Path(env.state_dir), topic_id)).get("proxy"))
        return not proxy_cache[topic_id]
    return allowed, keep


def turns_of(env, chat, where=None, names=None):
    """Each turn in jobs/ of the topics ``scope`` searches (``where``: what it gave, the butler's by default), oldest
    first: its KEPT fields, taken from the jobs/ cache. ``names``, when given, gets the file name of every record of those
    chats there."""
    allowed, keep = where or scope(env, chat)
    kept = []

    def take(record):
        if names is not None:
            names.add(job_file(env.state_dir, str(record.get("key") or "")).name)
        if keep(record):
            kept.append({key: record.get(key) for key in KEPT})
        return False
    directory_store(jobs_dir(env.state_dir)).query(take, chat_id=allowed if len(allowed) > 1 else chat)
    return sorted(kept, key=job_number)


def older_turns(env, clues, hot, where):
    """(turns, why not): the 按月归档 turns of ``scope``'s topics (``where``: what it gave) whose words may hold one of
    ``clues``, each (KEPT fields of its record, its words), from the 老对话全文索引 (core/turn_index.py), those jobs/ has
    (``hot``: their file names) left out; why the index could not answer ('' when it did, or when nothing was ever
    archived)."""
    if not job_archive.max_job_id(env.state_dir):
        return [], ""
    allowed, keep = where
    found = turn_index.older(env.state_dir, [needle for one in clues for needle in one.needles()], allowed, skip=hot)
    return [(record, words) for record, words in found.turns if keep(record)], found.missing


def search(env, chat, clues, lead=""):
    """The turns that have any of ``clues``, ranked, how many turns each clue is in, and why the archived ones were not
    searched ('' when they were). A turn that has none of them changes nothing of how the others rank: only the turns the
    index may hold a clue in are read of the archive."""
    seen, counts, hits = [False] * len(clues), [0] * len(clues), []
    had = [set() for _ in clues]  # Per clue: the topics with a turn that had it in its result or checkpoint.
    hot, where = set(), scope(env, chat, lead)
    turns = [(record, None) for record in turns_of(env, chat, where, names=hot)]
    archived, missing = older_turns(env, clues, hot, where)
    turns = sorted([*turns, *archived], key=lambda turn: job_number(turn[0]))
    for record, kept in turns:
        topic_id = record["topic_id"]
        texts = [(where, text, text.lower(), made) for where, text, made in (fields(record) if kept is None else kept)]
        found = []
        for index, one in enumerate(clues):
            best, made_in, owner_has = None, False, False
            for where, text, lowered, made in texts:
                match = one.find(text, lowered)
                if match is None:
                    continue
                made_in, owner_has = made_in or made, owner_has or not made
                if best is None or (match[2] and not best[3]):
                    best = (where, text, match, match[2])
            if best is None:
                continue
            if not made_in:
                kind = MENTIONED
            elif not owner_has and not seen[index]:
                kind = FIRST
            else:
                kind = LATER if topic_id in had[index] else ALSO
            if made_in:
                had[index].add(topic_id)
            seen[index] = True
            counts[index] += 1
            where, text, match, whole = best
            found.append((index, kind, where, snippet(text, match[0], match[1]), whole))
        if found:
            score = sum(clues[index].weight(whole) * CLASS_WEIGHT[kind] for index, kind, _, _, whole in found)
            hits.append(Hit(topic_id, record, found, score))
    hits.sort(key=lambda hit: (-hit.score, job_number(hit.record)))
    return hits, counts, missing


def hit_line(hit, many, speaker=""):
    parts = []
    for index, kind, where, text, whole in hit.found:
        mark = f"[{index + 1}] " if many else ""
        parts.append(f"{mark}{kind}{'' if whole else '（部分匹配）'} · {where}：{text}")
    who = f" · {speaker}" if speaker else ""
    return f"  #{hit.record.get('job_id')} · {stamp(when(hit.record))}{who} · " + "；".join(parts)


def _topic_heading(env, topic_id, *, chat="", topic_chat="", starter="") -> tuple[str, str]:
    """(heading prefix, short reference for topic_read) of ``topic_id``: project lead name + pid when it is a lead,
    or group label + starter + 只读 when it belongs to a registered open group."""
    found = projects.topic_project(env.state_dir, topic_id)
    if found is not None and found.role == projects.LEAD:
        rec = projects.read_record(env.state_dir, found.id) or {}
        name = str(rec.get("name") or "专项")[:TITLE_CHARS]
        return f"专项「{name}」负责人（{found.id}）", found.id
    ref = label(env, topic_id)
    if topic_chat and chat and topic_chat != chat:
        tag = f" · {group_label(env.state_dir, topic_chat)}" + (f" · 发起人 {starter}" if starter else "") + " · 只读"
        return f"{ref} · {title(env, topic_id)[:TITLE_CHARS]}{tag}", ref
    return f"{ref} · {title(env, topic_id)[:TITLE_CHARS]}", ref


def topics_search(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, "还不知道用户的私聊，没有话题可搜。")
    from covey.app.butler import butler_topics

    clues, left = clues_of(request.args)
    limit = request.args.get("limit") if type(request.args.get("limit")) is int else LIMIT
    limit = max(1, min(MAX_LIMIT, limit))
    caller_lead = butler_topics.lead_of(env, request)
    hits, counts, missing = search(env, chat, clues, lead=caller_lead[0] if caller_lead else "")
    many = len(clues) > 1
    heads = [f"{f'[{i + 1}] ' if many else ''}线索 {KIND_NAMES[one.kind]} "
             f"{one.needle if one.kind != 'keyword' else one.given}：{counts[i]} 轮" for i, one in enumerate(clues)]
    if left:
        shown_left = "、".join(left[:MAX_CLUES]) + (f" 等 {len(left)} 条" if len(left) > MAX_CLUES else "")
        heads.insert(0, f"线索一次最多 {MAX_CLUES} 条，只按前 {MAX_CLUES} 条搜了，没用上：{shown_left}（要搜它们再调一次）")
    if missing:
        heads.append(f"已按月归档的老轮次这次没搜：{missing}")
    lead_scope_note = (
        "（说明：专项负责人调用 topics_search 只搜本专项和没归专项的话题，不含其他无关专项的子话题，"
        "也不含其他无关专项负责人的对话轮次，查不到不代表跨专项转交落空；"
        "核对与本专项转交关联的对端轮次，请查看专项状态里的近期转交记录或用 topic_read 只读查看。）"
        if caller_lead else ""
    )
    if not hits:
        tail = [NOTHING, lead_scope_note] if lead_scope_note else [NOTHING]
        return reply(True, "\n".join([*heads, *tail]), total=0)
    shown = hits[:limit]
    order, by_topic = [], {}
    for hit in shown:
        if hit.topic_id not in by_topic:
            order.append(hit.topic_id)
        by_topic.setdefault(hit.topic_id, []).append(hit)
    access = env.runtime.access
    lines = [*heads]
    for topic_id in order:
        topic_chat = str(by_topic[topic_id][0].record.get("chat_id") or chat)
        is_group = bool(topic_chat and topic_chat != chat)
        starter = ""
        if is_group:  # Its first turn may be archived: read in order, only up to the first that says who sent it.
            turns = topic_turns(env.state_dir, topic_id, oldest_first=True, chat_id=topic_chat)
            starter = speaker_label(env.state_dir, topic_chat, topic_starter(turns), access=access)
        heading, _ = _topic_heading(env, topic_id, chat=chat, topic_chat=topic_chat, starter=starter)
        workspace = str(by_topic[topic_id][-1].record.get("workspace_name") or "—")
        lines.append(f"{heading} · {workspace} · {topic_id}")
        for hit in sorted(by_topic[topic_id], key=lambda item: job_number(item.record)):
            turn_speaker = (speaker_label(env.state_dir, topic_chat, hit.record.get("sender_id"), access=access)
                            if is_group else "")
            lines.append(hit_line(hit, many, speaker=turn_speaker))
    if len(hits) > len(shown):
        lines.append(f"（共 {len(hits)} 轮命中，只列了最可能的 {len(shown)} 轮；加线索或换更具体的词缩小）")
    lines.append("用 topic_read 的 job 读某一轮的全文。")
    if lead_scope_note:
        lines.append(lead_scope_note)
    best = shown[0]
    _, best_ref = _topic_heading(env, best.topic_id)
    return reply(True, "\n".join(lines), total=len(hits), shown=len(shown),
                 best={"topic": best_ref, "job": best.record.get("job_id"), "topic_id": best.topic_id})


class ButlerSearch:
    """Reads the checkpoints of the owner's ended turns once after the Bridge starts, so the first topics_search does
    not wait on the disk, and keeps the 老对话全文索引 up (core/turn_index.py Keeper) for the archived ones, unless the
    deployment rules the butler out (COVEY_BUTLER=0). ``env``: app/butler/butler_env.py ButlerEnv."""

    def __init__(self, env):
        self.env = env

    def threads(self):
        return (("main-search", self.run), ("turn-index", self.keep)) if butler.available() else ()

    def keep(self, ctx):
        turn_index.Keeper(self.env.state_dir, self.env.runtime.log).run(self.env.runtime.shutdown)

    def run(self, ctx):
        started = time.monotonic()
        try:
            count = self.warm()
            self.env.runtime.log(f"main search warm checkpoints={count} ms={int((time.monotonic() - started) * 1000)}")
        except Exception as exc:  # noqa: BLE001 - topics_search reads what is not kept itself.
            self.env.runtime.log(f"main search warm failed: {type(exc).__name__}: {exc}"[:300])
        self.env.runtime.shutdown.wait()  # Once: a target that returns is run again (core/loops.py supervised).

    def warm(self):
        """Read every checkpoint of the owner's turns not kept yet; how many checkpoints are kept."""
        chat = self.env.chat()
        for record in turns_of(self.env, chat) if chat else ():
            if self.env.runtime.shutdown.is_set():
                break
            checkpoint_of(record)
        return len(_checkpoints)


TOOLS = {"topics_search": topics_search}
