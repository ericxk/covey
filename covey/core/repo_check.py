"""仓库出口检查: what a turn wrote into repositories that are not Covey's own, read for Covey's inside words.

COVEY_REPO_CHECK, off unless set (docs/configuration.md 仓库出口检查). Once a turn has ended, what it wrote into the
repositories it changed that are not Covey's own (``OWN``) is read. Only what the turn added is read: the added lines of its diff (core/diff.py ``DiffRepo``) and the messages of the
commits it made (core/diff.py ``new_commits``); a fenced code block, a quoted line (``>``) and the words in “…” 「…」 『…』
are left out, they quote what someone said or wrote.

What counts (``KINDS``), only what is hardly ever meant otherwise:

- in any file and any commit message: the old word for the bot's user followed by a date or a word of answering or
  approving (``OWNER``), a deploy grant's id (``GRANT``: 凭证 A12), the head of a Bridge note (``BRIDGE``);
- in a document (``is_doc``) and a commit message: a memory short code the store has (``MEMORY``);
- in a document and a commit's subject: a topic's T number (``TOPIC``, below the topics' counter; the ``Covey-Topic:``
  line of a commit is where it belongs);
- in a document: an absolute path of this machine (``PATH``: /mnt/<x> or /home/<x> that is here).

Nothing is blocked or rewritten. What was found (``after_turn``) is one line under the turn's answer
(app/turns/answer_cards.py notes, kept in the turn's diff.json for a redelivery; on a task card after the diff note), a
row for each place in ``LOG`` and one line in the Bridge log, and at the tail of the topic's next turn (``tail``, from
topic.json ``KEY``, replaced at the end of each turn with the switch on). A week of these says whether the patterns are
precise enough to stop a commit with. Standard library and core only; ``after_turn`` raises only what its caller logs."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import time
from pathlib import Path

from covey.core import memstore
from covey.core.diff import new_commits
from covey.core.jobs import job_key
from covey.core.logs import append_private_text
from covey.core.process_env import env_flag
from covey.core.state import Unreadable, read_object, update_json
from covey.core.topics import update_repos

SWITCH = "COVEY_REPO_CHECK"
OWN = frozenset({"covey", "covey-internal"})  # Covey's own repositories (core and extension): their words are its own.
LOG = "repo-checks.jsonl"  # <state>/repo-checks.jsonl: a row for each place found.
LOG_MAX_BYTES = 4 * 1024 * 1024  # Past it the log goes to repo-checks.jsonl.1 (one older file).
KEY = "repo_checks"  # topic.json: [{detail, job, at}] of the topic's last turn that found something, for its next turn.
DIFF_KEY = "repo_check"  # diff.json: {line} of the turn, for its answer card.
SHOWN = 3  # Places named for each repository in the line.
TEXT_CHARS = 160  # Of a line found, kept in the log.
DOC_SUFFIXES = (".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc")
DOC_NAMES = ("README", "CHANGELOG", "NOTES", "TODO", "BACKLOG")

# What the owner and a model read for each kind of words found.
KINDS = {
    "owner": "对使用者的旧称呼",
    "grant": "授权凭证号",
    "bridge": "Bridge 说明的开头",
    "memory": "记忆短码",
    "topic": "话题号",
    "path": "本机绝对路径",
}

_OLD = r"(?<![物女男])主人"  # The old word, not in 宠物主人, 女主人, 男主人.
_DATE = r"\d{4}[-/.年]\d{1,2}|\d{1,2}[-/月]\d{1,2}|\d{1,2}:\d{2}"
_SAID = r"答|定|批准|批复|同意|点头|授权|要求|拍板"
OWNER = re.compile(_OLD + r"\s*(?:已经|已|亲自|本人)?\s*(?:" + _DATE + "|" + _SAID + ")")
GRANT = re.compile(r"凭证\s*[:：]?\s*A\d{1,6}(?![0-9A-Za-z])")
BRIDGE = re.compile(r"\[Bridge (?:说明|唤醒)")
_NEAR = r"0-9A-Za-z_/\\\-#=?&@%$+~\"'"  # core/memory_words.py: what makes a code part of a path, an address or a name.
MEMORY = re.compile(rf"(?<![{_NEAR}.:])([RDN][0-9A-HJKMNP-TV-Z]{{4,6}})(?![{_NEAR}])(?!:\S)(?!\.[0-9A-Za-z])")
TOPIC = re.compile(r"(?<![0-9A-Za-z_/#.\-])T(\d{3,6})(?![0-9A-Za-z_])(?![·・.\-][0-9A-Za-z])")
PATH = re.compile(r"(?<![0-9A-Za-z_.~/\-])/(mnt|home)/([^\s/'\"`<>()（）\[\]{}，。；、]+)")
_QUOTED = re.compile(r"“[^”\n]*”|「[^」\n]*」|『[^』\n]*』")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_TRAILER = re.compile(r"^\s*(?:Covey-Topic|Co-Authored-By|Signed-off-by)\s*:", re.I)
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclasses.dataclass(frozen=True)
class Hit:
    repo: str
    where: str  # "docs/a.md:12", or "提交 1a2b3c4d 标题" / "提交 1a2b3c4d 说明".
    kinds: tuple
    text: str


def enabled() -> bool:
    """Whether 仓库出口检查 is on: COVEY_REPO_CHECK set to anything but 0/off/false/no (read on every call); off unset."""
    return env_flag(SWITCH, False)


def is_own(name: str, root=None) -> bool:
    """Whether the repository is Covey's own: its name (``OWN``), or its root holding Covey's core."""
    if str(name or "") in OWN:
        return True
    try:
        return root is not None and (Path(root) / "covey" / "core" / "diff.py").is_file()
    except OSError:
        return False


def is_doc(path: str) -> bool:
    """Whether ``path`` is a document: its words are read as prose (memory codes, T numbers, this machine's paths)."""
    name = os.path.basename(str(path or ""))
    return name.lower().endswith(DOC_SUFFIXES) or name.upper() in DOC_NAMES


def added_lines(diff_text: str) -> list[tuple[int, str]]:
    """(line number in the new file, its text) of each line a unified diff adds."""
    found, number, inside = [], 0, False
    for raw in str(diff_text or "").splitlines():
        head = _HUNK.match(raw)
        if head:
            number, inside = int(head.group(1)), True
            continue
        if not inside or raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            found.append((number, raw[1:]))
            number += 1
        elif raw.startswith(" ") or raw == "":
            number += 1
        elif not raw.startswith("-"):
            inside = False  # The header of what follows, not a line of this hunk.
    return found


def fenced(lines) -> set:
    """The 1-based numbers of ``lines`` inside a fenced code block, its fences too."""
    inside, mark, found = False, "", set()
    for number, text in enumerate(lines, 1):
        fence = _FENCE.match(text)
        if inside:
            found.add(number)
            if fence and fence.group(1)[0] == mark[0] and len(fence.group(1)) >= len(mark):
                inside = False
        elif fence:
            inside, mark = True, fence.group(1)
            found.add(number)
    return found


def _quote_line(text: str) -> bool:
    return text.lstrip().startswith(">")


class _Scan:
    """The kinds of words one line holds, with what the state says once read: the memory's codes and the topics' counter."""

    def __init__(self, state_dir):
        self.state_dir = Path(state_dir)
        self._codes = None
        self._next = None
        self._here = {}

    def codes(self) -> dict:
        if self._codes is None:
            try:
                found = memstore.codes(self.state_dir).get("codes")
            except Exception:  # noqa: BLE001 - an unreadable store names no code
                found = None
            self._codes = found if isinstance(found, dict) else {}
        return self._codes

    def next_number(self) -> int:
        if self._next is None:
            value = read_object(self.state_dir / "topics" / "counter.json").get("next")
            self._next = value if type(value) is int else 0
        return self._next

    def here(self, top: str, name: str) -> bool:
        key = f"/{top}/{name}"
        if key not in self._here:
            try:
                self._here[key] = os.path.isdir(key)
            except OSError:
                self._here[key] = False
        return self._here[key]

    def kinds(self, text: str, *, doc: bool = False, message: bool = False, subject: bool = False) -> tuple:
        text = _QUOTED.sub("", text)
        found = [kind for kind, pattern in (("owner", OWNER), ("grant", GRANT), ("bridge", BRIDGE)) if pattern.search(text)]
        prose = doc or message
        if prose and any(code in self.codes() for code in MEMORY.findall(text)):
            found.append("memory")
        if (doc or subject) and any(0 < int(number) < self.next_number() for number in TOPIC.findall(text)):
            found.append("topic")
        if doc and any(self.here(top, name) for top, name in PATH.findall(text)):
            found.append("path")
        return tuple(found)


def _file_hits(scan: _Scan, repo, rel: str, item) -> list[Hit]:
    if not item.diff_text or item.hidden_reason:
        return []
    doc = is_doc(rel)
    found = []
    for number, text in added_lines(item.diff_text):
        kinds = () if doc and _quote_line(text) else scan.kinds(text, doc=doc)
        if kinds:
            found.append((number, text, kinds))
    if found and doc:
        try:
            skip = fenced((Path(repo.root) / rel).read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            skip = set()
        found = [row for row in found if row[0] not in skip]
    return [Hit(repo.name, f"{rel}:{number}", kinds, text.strip()[:TEXT_CHARS]) for number, text, kinds in found]


def _message_hits(scan: _Scan, repo, oid: str, message: str) -> list[Hit]:
    lines = str(message or "").splitlines()
    skip = fenced(lines)
    hits = []
    for index, text in enumerate(lines):
        if index + 1 in skip or _quote_line(text) or _TRAILER.match(text):
            continue
        kinds = scan.kinds(text, message=True, subject=index == 0)
        if kinds:
            hits.append(Hit(repo.name, f"提交 {oid[:8]} {'标题' if index == 0 else '说明'}", kinds, text.strip()[:TEXT_CHARS]))
    return hits


def check(diff, state_dir) -> list[Hit]:
    """What ``diff`` (core/diff.py JobDiffResult) found in the repositories it read that are not Covey's own: one Hit for
    each line found, its kinds together."""
    scan, hits = _Scan(state_dir), []
    for repo in getattr(diff, "repos", None) or ():
        if is_own(repo.name, repo.root):
            continue
        for rel, item in repo.files:
            hits += _file_hits(scan, repo, rel, item)
        for oid, message in new_commits(repo):
            hits += _message_hits(scan, repo, oid, message)
    return hits


def detail(hits) -> str:
    """The repositories, how many places in each and the first SHOWN of them with what was found there."""
    by_repo: dict = {}
    for hit in hits:
        by_repo.setdefault(hit.repo, []).append(hit)
    parts = []
    for name, found in by_repo.items():
        shown = "、".join(f"{hit.where}（{'、'.join(KINDS[kind] for kind in hit.kinds)}）" for hit in found[:SHOWN])
        parts.append(f"{name} {len(found)} 处：{shown}{'等' if len(found) > SHOWN else ''}")
    return "；".join(parts)


def line(hits) -> str:
    """The line under the turn's answer; '' without hits."""
    return f"写进仓库的内容里有 Covey 的内部说法，{detail(hits)}。只提示，没有拦。" if hits else ""


TAIL = ("上一轮写进仓库的内容里查到 Covey 的内部说法（仓库出口检查，只提示、没有拦）：{detail}。"
        "写进仓库的东西是给仓库里的其他人看的：确实写进去了的，这一轮改成名字或中性说法（已推送的提交说明不改历史）；是误报就不用管。")


def tail(data) -> str:
    """The line of the topic's last turn that found something (topic.json ``data``), for the tail of its next turn's
    prompt; '' with the switch off or nothing found."""
    if not enabled() or not isinstance(data, dict):
        return ""
    rows = [row for row in data.get(KEY) or () if isinstance(row, dict) and row.get("detail")]
    return TAIL.format(detail=str(rows[-1]["detail"])) if rows else ""


def _record(state_dir, hits, *, topic: str, job: str, now: float) -> None:
    path = Path(state_dir) / LOG
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, f"{path}.1")
    except OSError:
        pass
    rows = "".join(json.dumps({"at": round(now, 3), "topic": topic, "job": job, "repo": hit.repo, "where": hit.where,
                               "kinds": list(hit.kinds), "text": hit.text}, ensure_ascii=False) + "\n" for hit in hits)
    append_private_text(path, rows)


def _keep(json_path: str, text: str) -> None:
    """``text`` into the turn's diff.json (``DIFF_KEY``), for its answer card and a redelivery of it; one that is not
    there or cannot be read is left as it is."""
    path = Path(json_path) if json_path else None
    if path is None or not path.is_file():
        return

    def change(data):
        data[DIFF_KEY] = {"line": text}
    try:
        update_json(path, change, ensure_ascii=False, indent=2)
    except Unreadable:
        pass


def kept(json_path) -> str:
    """The line ``_keep`` put in a turn's diff.json; '' without one."""
    if not json_path:
        return ""
    found = read_object(Path(json_path)).get(DIFF_KEY)
    return str(found.get("line") or "") if isinstance(found, dict) else ""


def after_turn(state_dir, job, diff, topic: str, *, log=None, now: float | None = None) -> str:
    """With the switch on, once a turn has ended and its diff (``diff``, None without one) is written: what it wrote is
    read (``check``); each place found goes into ``LOG`` and the Bridge's ``log``, the line into its diff.json, and the
    topic's next turn is given the line (topic.json ``KEY``, emptied when nothing was found). The line; '' when nothing
    was found."""
    now = time.time() if now is None else now
    hits = check(diff, state_dir) if diff is not None else []
    key = job_key(str(getattr(job, "message_id", "") or ""), getattr(job, "job_id", ""))
    text = line(hits)
    if hits:
        _record(state_dir, hits, topic=topic, job=key, now=now)
        if log is not None:
            repos = sorted({hit.repo for hit in hits})
            log(f"repo check job=#{getattr(job, 'job_id', '')}: {len(hits)} place(s) in {', '.join(repos)} ({LOG})")
        _keep(getattr(diff, "json_path", ""), text)
    if topic:
        rows = [{"detail": detail(hits), "job": key, "at": round(now, 3)}] if hits else []
        update_repos(Path(state_dir), topic, lambda before: rows, key=KEY)  # Written only when it changes.
    return text
