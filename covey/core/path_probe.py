"""What a path is, looked at with a bound on each look: a directory's one-line 用途 from its own guide (``describe``), the project a
path is in (``project_of``) and whether a directory is there (``exists``), each through a thread of its own given PROBE_SECONDS, so a
network disk that hangs holds up that look alone (core/path_memory.py, core/repomap.py ``asked_edit``).

``describe``: the title or the first sentence of the directory's README.md (then a sentence of its AGENTS.md or CLAUDE.md that says
what it is), at most GUIDE_BYTES read of each, nothing else of the directory, '' when it has none; never a line that looks like a
secret. ``project_of``: a git checkout's top at most UP_LEVELS above the path (a home under git is no project of its own), or a
directory with a guide of its own. Standard library and core/topic_repos.py, core/text.py only.
"""
from __future__ import annotations

import os
import re
import threading

from covey.core import topic_repos
from covey.core.text import redact

GUIDES = ("README.md", "AGENTS.md", "CLAUDE.md")
GUIDE_BYTES = 4096
NOTE_CHARS = 60  # A 用途 found in a guide, at most.
PROBE_SECONDS = 3.0
DESCRIBES = re.compile(r"(这是|本仓库|这个仓库|本项目|这个项目|这个库|本库|用于|负责|提供|this (?:repo|repository|project)\b|"
                       r"\bis an? \b|\bprovides\b)", re.IGNORECASE)
LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
TAGS = re.compile(r"<[^>]+>")
MARKS = re.compile(r"(\*\*|__|`|~~)")
SENTENCE = re.compile(r"(?<=[。！？!?；])|(?<=\.)\s")
TITLE_SPLIT = re.compile(r"\s*(?:：|:|——|—| - | – )\s*")


def _clean_line(line) -> str:
    text = LINK.sub(lambda m: m.group(1), line)
    text = TAGS.sub("", text)
    text = MARKS.sub("", text)
    return " ".join(text.replace("　", " ").split()).strip(" -*>#")


def _short(text) -> str:
    """The first sentence of ``text``, at most NOTE_CHARS (cut at a comma when longer, else with …)."""
    first = SENTENCE.split(text, maxsplit=1)[0].strip().rstrip("。.！!？?；;，,：:")
    if len(first) <= NOTE_CHARS:
        return first
    head = first[:NOTE_CHARS]
    cut = max(head.rfind("，"), head.rfind(", "), head.rfind("、"))
    return (head[:cut] if cut >= NOTE_CHARS // 2 else head[:NOTE_CHARS - 1] + "…").rstrip("，, 、")


def _guide_text(directory, name) -> str:
    try:
        with open(os.path.join(str(directory), name), "rb") as handle:
            data = handle.read(GUIDE_BYTES)
    except OSError:
        return ""
    return data.decode("utf-8", errors="ignore")


def _lines(text):
    """(kind, text) of each line worth reading of a guide: ``title`` an H1, ``prose`` a line of a paragraph."""
    fence, front = False, False
    for number, raw in enumerate(text.splitlines()):
        line = raw.strip()
        if number == 0 and line == "---":
            front = True
            continue
        if front:
            front = line != "---"
            continue
        if line.startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence or not line:
            continue
        if line.startswith("# "):
            yield "title", line[2:]
            continue
        if line.startswith(("#", "|", "<", "![", "[![", "- ", "* ", "+ ", "---", "===", "***")) or re.match(r"\d+\.\s", line):
            continue
        yield "prose", line.lstrip("> ")


def _secret(text) -> bool:
    return redact(text) != text


def describe(directory) -> str:
    """One short line of what ``directory`` is for, from its own guide (the module's docstring); '' when none says it."""
    for name in GUIDES:
        text = _guide_text(directory, name)
        if not text:
            continue
        for kind, line in _lines(text):
            clean = _clean_line(line)
            if not clean or _secret(clean):
                continue
            if kind == "title":
                parts = TITLE_SPLIT.split(clean, maxsplit=1)
                if name == "README.md" and len(parts) == 2 and parts[1].strip():
                    return _short(parts[1].strip())
                continue
            if name != "README.md" and not DESCRIBES.search(clean):
                continue
            found = _short(clean)
            if len(found) >= 4:
                return found
    return ""


def bounded(call, timeout):
    """``call()``'s value, or None when it did not answer within ``timeout`` (a slow disk holds up this look alone)."""
    found = {}

    def run():
        try:
            found["value"] = call()
        except (OSError, ValueError):
            found["value"] = None
    worker = threading.Thread(target=run, name="path-probe", daemon=True)
    worker.start()
    worker.join(timeout)
    return found.get("value")


UP_LEVELS = 3  # A checkout this many levels above a directory named is its project; one further up is not (a home under git).


def _project(where) -> dict | None:
    target = os.path.normpath(where)
    if os.path.isdir(target):
        directory = target
    elif os.path.isfile(target):
        directory = os.path.dirname(target)
    else:
        return None
    top, linked = topic_repos.checkout_of(directory)
    if top and directory.count("/") - top.count("/") <= UP_LEVELS and not (top == "/" or top.count("/") < 2):
        return {"path": top, "kind": "git", "linked": linked}
    if directory != target:
        return None  # A file of a plain directory: no project named.
    guide = any(os.path.isfile(os.path.join(directory, name)) for name in GUIDES)
    return {"path": directory, "kind": "dir", "linked": False} if guide else None


def project_of(where, *, timeout=PROBE_SECONDS) -> dict | None:
    """{path, kind, linked} of the project ``where`` (a directory or a file that is there) is in: its git checkout's top, at most
    UP_LEVELS above it (``linked`` a worktree of another), or the directory itself when it is one with a guide of its own (``kind``
    dir); None for none, or no answer within ``timeout``."""
    if not str(where or "").startswith("/"):
        return None
    return bounded(lambda: _project(str(where)), timeout)


def exists(where, *, timeout=PROBE_SECONDS) -> bool | None:
    """Whether the directory ``where`` is there; None when the disk did not answer within ``timeout``."""
    return bounded(lambda: os.path.isdir(str(where)), timeout)
