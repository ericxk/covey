"""What the read-only daily scans of a state directory share (core/health_scan.py, core/attention_scan.py): ``redact``,
which takes what may be private out of a text before it is kept; times and numbers as a record holds them; and records
read under one time limit (``Reads``), the job records found by jobs/.index and its journal (``job_names``)."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import ipaddress
import json
import math
import os
import re
import time
from pathlib import Path

from covey.core import state_adapter, state_router, text as core_text
from covey.core.quiet_hours import ZONE

READ_SECONDS = 60.0  # All job record reads together; a file stuck on a network disk is counted unread, not waited on.
READ_THREADS = 8  # core/store.py SCAN_THREADS: eight at a time read NFS records about three times faster than one.
LINE_CHARS = 4096  # Of one line before it is cleaned: a longer one is cut (at a space) and says by how much.

# -- cleaning ----------------------------------------------------------------------------------------------------------

HIDDEN = "[已隐藏]"  # core/text.py redact's mark: a secret's value is gone.
SECRET_WORD = (r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
               r"|credentials?|session[_-]?id|auth)(?:[_-]?(?:key|value|id|file))?s?")
VALUE = r"(\"[^\"\n]*\"?|'[^'\n]*'?|\\{1,2}[\"'][^\"'\\\n]*|[^\s,;&)}\]\"']+)"  # Quoted, escaped-quoted, or a run.
PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|\Z)")
URL = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{0,15}://[^\s<>\"'`]*")
# A query or a fragment left of a link a log line cut before its scheme.
CUT_QUERY = re.compile(r"(?<=[A-Za-z0-9_/.-])[?#][A-Za-z0-9_.%-]{1,64}=[^\s<>\"'`]*")
HEADER = re.compile(r"(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization|(?:set-)?cookie)((?:\\{0,2}[\"'])?\s*[=:]\s*)"
                    r"(\"[^\"\n]*\"?|'[^'\n]*'?|[^\n]*)")  # Every part of a cookie, a header's scheme and value.
SCHEME_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])([Bb]earer|BEARER|Basic|Digest)(\s+)[A-Za-z0-9._~+/=-]{8,}")
FLAG = re.compile(rf"(?i)(?<![A-Za-z0-9_-])(--?[A-Za-z0-9_-]*?{SECRET_WORD})(\s+)(?!-){VALUE}")
PAIR = re.compile(rf"(?i)(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]*?{SECRET_WORD})((?:\\{{0,2}}[\"'])?\s*[=:]\s*){VALUE}")
TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{16,}|github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}"
                   r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
                   r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|[tu]-[A-Za-z0-9_-]{20,})")
# Feishu's ids (core/channel_ids.py, open ids, chats, messages, threads, apps) and resource keys: the kind stays.
FEISHU_ID = re.compile(r"(?<![A-Za-z0-9])(ou|oc|om|on|omt|os|ot|cli|app)_(?=[A-Za-z0-9_-]{0,80}\d)[A-Za-z0-9_-]{6,}")
RESOURCE = re.compile(r"(?<![A-Za-z0-9])(img|file|media)_v\d+_[A-Za-z0-9_-]+")
DOC_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:dox|dok|doc|wik|bas|sht|fld|box|bmn|vcn)cn[A-Za-z0-9]{10,}")
CHANNEL = re.compile(r"(?<![A-Za-z0-9])(?:(?:ch_web|u_local)_[A-Za-z0-9_-]+|web-(?=[A-Za-z0-9_-]{0,80}\d)[A-Za-z0-9_-]{8,}"
                     r"|(?:ch|u|m)_[a-z][a-z0-9-]{0,23}__[A-Za-z0-9-]{1,16}__[A-Za-z0-9_-]{1,64})")
EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}"
                   r"\.[A-Za-z]{2,24}(?![A-Za-z0-9-])")
WINDOWS_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\(?:[^\\\s:*?\"<>|]+\\)*[^\\\s:*?\"<>|]*")
# A path in quotes, spaces and all ("/a b/c.py"); two parts at least.
QUOTED_PATH = re.compile(r"(?<=[\"'])~?/[^\"'\n/]{1,100}/[^\"'\n]{0,300}(?=[\"'])")
# A path under a person's folder (~, /home, /Users, /mnt, /root): a part followed by a slash may hold up to three words
# ("my private docs/plan.md"), none of them the start of a module of this repository's ("in covey/core/x.py").
HOME_PATH = re.compile(r"(?<![A-Za-z0-9_/.~-])(?:~|/(?:home|Users|mnt|root))(?=/)"
                       r"(?:/[\w.@+-]+(?: (?!covey/)[\w.@+-]+){0,2}(?=/))*(?:/[\w.@+-]*)?")
PATH = re.compile(r"(?<![A-Za-z0-9_/.~-])/(?=[\w.@+-]+/)(?:[\w.@+-]+/)*[\w.@+-]*")  # Two parts at least, no space.
API_PATHS = ("/open-apis/", "/api/")  # A request's path, not a file's.
FILE_SUFFIX = re.compile(r"\.(?:py|pyc|js|mjs|ts|tsx|json|jsonl|log|md|sh|txt|toml|ya?ml|html|css|sqlite|db|gz|lock|pid)\Z")
IPV4 = re.compile(r"(?<![A-Za-z0-9_.])(?:\d{1,3}\.){3}\d{1,3}(?![A-Za-z0-9_.])")
IPV6 = re.compile(r"(?<![A-Za-z0-9_:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![A-Za-z0-9_:.])")
PHONE = re.compile(r"(?<![0-9])1[3-9][0-9]{9}(?![0-9])")
BLOB = re.compile(r"(?<![A-Za-z0-9_+-])(?=[A-Za-z0-9_+-]{0,4096}\d)(?=[A-Za-z0-9_+-]{0,4096}[A-Za-z])"
                  r"[A-Za-z0-9_+-]{24,}={0,2}(?![A-Za-z0-9_+=-])")
BASE64 = re.compile(r"(?<![A-Za-z0-9+/])(?=[A-Za-z0-9+/]{0,4096}[a-z])(?=[A-Za-z0-9+/]{0,4096}[A-Z])"
                    r"(?=[A-Za-z0-9+/]{0,4096}\d)[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/=])")


def short_path(path: str) -> str:
    """An absolute path as it may be shown: a module of a package or of this repository from there, a file's name, and
    nothing of a folder (its name may be a person's)."""
    for mark in ("/site-packages/", "/covey/"):  # A module of a package or of this repository: the rest says which.
        at = path.rfind(mark)
        if at >= 0:
            return path[at + 1:] if mark == "/covey/" else path[at + len(mark):]
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return f"…/{name}" if FILE_SUFFIX.search(name) else "<路径>"


def _short_url(match: re.Match) -> str:
    url = match.group(0)
    scheme, rest = url.split("://", 1)
    if scheme.lower() == "file":
        return f"file://{short_path(rest)}"
    cut = min((at for at in (rest.find("?"), rest.find("#")) if at >= 0), default=len(rest))
    rest, tail = rest[:cut], rest[cut:]
    host, slash, path = rest.partition("/")
    host = host.rsplit("@", 1)[-1]  # user:password@host; a password may hold an @ of its own.
    return f"{scheme}://{host}{slash}{path}" + (f"{tail[0]}…" if tail else "")


def _ipv6(match: re.Match) -> str:
    text = match.group(0)
    if sum(ch != ":" for ch in text) < 2:  # "::", "::1", a slice: nothing private.
        return text
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return text
    return "<ip>"


def _cut_line(text: str) -> str:
    if len(text) <= LINE_CHARS:
        return text
    head = text[:LINE_CHARS]
    space = head.rfind(" ")
    head = head[:space] if space > LINE_CHARS // 2 else head  # A word cut in two could be half a key.
    return f"{head}…（后面还有 {len(text) - len(head)} 字）"


def redact(text) -> str:
    """``text`` with what may be private taken out: what core/text.py ``redact`` hides; private keys, a link's login,
    query and fragment (of a cut link too), authorization headers and cookies, keys and tokens by name (``X_SECRET=``,
    ``"token": "…"``, ``--app-secret …``) or by shape; Feishu ids and document tokens, chat ids, mail addresses,
    absolute paths (a repository module keeps its path in the repository, another file its name, a folder nothing), IP
    addresses, phone numbers and long opaque strings. A line past LINE_CHARS is cut first."""
    text = core_text.redact(_cut_line(str(text if text is not None else "")))
    text = PEM.sub("<私钥>", text)
    text = CUT_QUERY.sub(lambda match: f"{match.group(0)[0]}…", URL.sub(_short_url, text))
    text = HEADER.sub(rf"\1\2{HIDDEN}", text)
    text = SCHEME_TOKEN.sub(rf"\1\2{HIDDEN}", text)
    text = FLAG.sub(rf"\1\2{HIDDEN}", text)
    text = PAIR.sub(rf"\1\2{HIDDEN}", text)
    text = TOKEN.sub(HIDDEN, text)
    text = FEISHU_ID.sub(r"\1_…", text)
    text = RESOURCE.sub(r"\1_v…", text)
    text = DOC_TOKEN.sub("<文档>", text)
    text = CHANNEL.sub("<会话>", text)
    text = EMAIL.sub("<邮箱>", text)
    text = WINDOWS_PATH.sub(lambda match: short_path(match.group(0).replace("\\", "/")), text)
    for rule in (QUOTED_PATH, HOME_PATH, PATH):
        text = rule.sub(lambda match: match.group(0) if match.group(0).startswith(API_PATHS) else
                        short_path(match.group(0)), text)
    text = IPV6.sub(_ipv6, IPV4.sub("<ip>", text))
    text = PHONE.sub("<手机号>", text)
    return BASE64.sub("<长串>", BLOB.sub("<长串>", text))


# -- times and numbers -------------------------------------------------------------------------------------------------

def as_number(value) -> float:
    """A finite JSON number, or one written as text (the memory watchdog writes some so); 0 for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0.0
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def epoch(value) -> float | None:
    """Seconds since the epoch of an ISO time (``Z`` or an offset; none is China time) or a finite number; None else."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = as_number(value)
        return number if number or value == 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = dt.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=ZONE)).timestamp()


# -- reading -----------------------------------------------------------------------------------------------------------

def read_json(path: Path):
    """The JSON object in ``path`` (a 状态服务 row in DB mode, core/state_router.py); None when it is missing, not JSON or
    not an object."""
    try:
        data = json.loads(state_router.read_text(path))
    except (OSError, ValueError, *state_adapter.UNAVAILABLE):
        return None
    return data if isinstance(data, dict) else None


def _journal_tail(folder: Path, position) -> set | None:
    """The record names the journal noted after ``position`` (inode, offset) of jobs/.index; None when the journal is not
    the one the index read (replaced, cut) or a writer missed a note (core/store.py RELIST)."""
    try:
        inode, offset = int(position[0]), int(position[1])
        with open(folder / ".journal", "rb") as handle:
            stat = os.fstat(handle.fileno())
            if stat.st_ino != inode or stat.st_size < offset:
                return None
            handle.seek(offset)
            data = handle.read()
    except (OSError, TypeError, ValueError, IndexError):
        return None
    lines = data[:data.rfind(b"\n") + 1].decode("utf-8", "replace").splitlines()  # A note being written is not whole.
    if "!" in lines:
        return None
    return {line for line in lines if line.endswith(".json") and "/" not in line and not line.startswith(".")}


def _by_index(folder: Path, index: dict | None, since: float) -> list | None:
    """The names of the job records that may have changed since ``since`` by ``index`` (jobs/.index as read, core/store.py
    INDEX: each name's ``updated_at``; one with none is read to see) and the journal since it; None when they cannot say."""
    entries = index.get("entries") if index else None
    if not isinstance(entries, dict) or not entries:
        return None
    noted = _journal_tail(folder, index.get("journal") or ())
    if noted is None:
        return None
    names, dated = set(noted), 0
    for name, row in entries.items():
        fields = row[1] if isinstance(row, list) and len(row) == 2 and isinstance(row[1], dict) else {}
        at = epoch(fields.get("updated_at"))
        dated += at is not None
        if at is None or at >= since:
            names.add(name)
    return sorted(name for name in names if not name.startswith(".")) if dated else None  # A release that kept no times.


class Reads:
    """Reads under one time limit: what is not done by then is counted as unread and left to its threads; one that
    raised is counted as failed, with the first error's kind."""

    def __init__(self, seconds: float) -> None:
        self.until = time.monotonic() + seconds
        self.unread = 0
        self.failed = 0
        self.error = ""

    def run(self, items, work) -> list:
        items = list(items)
        if not items:
            return []
        pool = cf.ThreadPoolExecutor(READ_THREADS)
        futures = [pool.submit(work, item) for item in items]
        done, stuck = cf.wait(futures, timeout=max(0.0, self.until - time.monotonic()))
        pool.shutdown(wait=False, cancel_futures=True)
        self.unread += len(stuck)
        raised = [future.exception() for future in done if future.exception() is not None]
        self.failed += len(raised)
        self.error = self.error or (type(raised[0]).__name__ if raised else "")
        results = [future.result() for future in done if future.exception() is None]
        return [result for result in results if result is not None]


def jobs_index(state_dir: Path) -> dict | None:
    """jobs/.index as read (None: not there or not JSON); in DB mode the turns table's hot rows in its shape (``db``
    set), each with its topic, job number and last change: the table is whole, as the index is."""
    folder = Path(state_dir) / "jobs"
    routed = state_router.list_routed_directory(folder, columns="summary")
    if routed is None:
        return read_json(folder / ".index")
    return {"db": True, "entries": {path.name: [int(row.get("revision") or 0), {
        "topic_id": row.get("topic_id"), "job_id": row.get("job_id"), "updated_at": row.get("updated_at")}]
        for path, row in routed}}


def job_names(folder: Path, since: float, reads: Reads, index: dict | None) -> tuple:
    """(the names of the job records in ``folder`` that may have changed since ``since``: by ``index`` (jobs/.index as
    read, None when it is not there or not JSON) and the journal since it, else by each file's mtime; how they were
    found: ``index``, ``mtime`` or ``none``; what kept the folder from being looked at, in words). core/attention_scan.py
    reads the same names and also the index's other entries, so the index is read once by the caller. In DB mode the
    turns table is the folder: each row's ``updated_at`` is when it last changed, as a file's mtime is."""
    if index is not None and index.get("db"):  # The turns table (jobs_index): no journal to follow, nothing guessed.
        return sorted(name for name, (_rev, fields) in index["entries"].items()
                      if (epoch(fields.get("updated_at")) or 0.0) >= since), "index", []
    routed = state_router.list_routed_directory(folder, columns="summary")
    if routed is not None:
        return sorted(path.name for path, row in routed if (epoch(row.get("updated_at")) or 0.0) >= since), "mtime", []
    try:
        os.stat(folder)
    except FileNotFoundError:
        return [], "none", ["没有 jobs 目录"]
    except OSError as exc:
        return [], "none", [f"jobs 目录读不了（{type(exc).__name__}）"]
    names = _by_index(folder, index, since)
    if names is not None:
        return names, "index", []
    try:
        listed = [name for name in os.listdir(folder) if name.endswith(".json") and not name.startswith(".")]
    except OSError as exc:
        return [], "mtime", [f"jobs 目录列不出（{type(exc).__name__}）"]

    def fresh(name):
        try:
            return name if os.stat(folder / name).st_mtime >= since else None
        except FileNotFoundError:  # Archived since it was listed.
            return None
    return reads.run(listed, fresh), "mtime", []
