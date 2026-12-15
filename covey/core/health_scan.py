"""每日健康巡检: what went wrong on a machine in the last hours, read only and without a model or the network, cleaned of
anything private (``redact``) before it is kept, and the daily briefing (日报) built from it with its 14-day proposal
cooldown and the guard rails of a hard bug fixed without asking.

What ``scan`` reads, each part on its own (a part that cannot be read says so in ``notes`` and the others go on):

- ``jobs``: the job records changed in the window, found by jobs/.index's ``updated_at`` and the journal written since
  it (core/store.py), or by each file's mtime when those cannot be used. Only their metadata is kept (``job_of``):
  status, error code, Harness, model, the stages' latency and 实查's counts; the owner's words and the reply
  (``prompt_text``, ``user_text``, ``final_text``…) are dropped as each record is parsed.
- ``log``: bridge.log and its rotated files changed in the window: error lines and tracebacks, each made one signature
  (numbers, ids, paths and quoted words out) and counted, with a cleaned sample and the traceback's last frames; and the
  slow disk operations core/storage_watch.py logged.
- ``checks``: 实查 (the ``fact_check`` of the job records, core/fact_check.py); 本机高危命令拦截 (core/danger_guard.py)
  keeps no record of what it stopped, which the report says.
- ``auto_release``: ``<data home>/auto-release/paused.json`` and a rollback in the window (a ``rollback.log`` of a
  ``deploy-runs/*-autorelease`` run, or the round's ``rollback`` step in current.json).
- ``memory_guard``: ``<data home>/bridge-services/memory-guard/events.jsonl`` in the window, by kind and rule, without
  command lines or capture paths.
- ``repos``: ``git log`` of each repository given, in the window: short commit, time and subject.

Standard library only and no Bridge, so the same scan runs for another machine's state directory. The briefing
(``briefing``) and ``<state>/daily-briefings/cooldown.json`` are shared with the card that shows the briefing and takes
the owner's picks: this module only reads the cooldown.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

VERSION = 1
HOURS = 24.0
BRIEFINGS = "daily-briefings"  # Under the state directory: cooldown.json and one briefing a day (BRIEFING_NAME).
COOLDOWN = "cooldown.json"
BRIEFING_NAME = "{date}.json"
COOLDOWN_DAYS = 14  # A proposal the owner skipped or approved is not proposed again for this long.
AUTO_FIX_PER_DAY = 2  # Hard bugs fixed without asking, at most, in a day.
READ_SECONDS = 60.0  # All job record reads together; a file stuck on a network disk is counted unread, not waited on.
READ_THREADS = 8  # core/store.py SCAN_THREADS: eight at a time read NFS records about three times faster than one.
GIT_SECONDS = 10
SAMPLE_CHARS = 160
SIGNATURE_CHARS = 120
TITLE_CHARS = 60
STACK_FRAMES = 3
ERRORS_SHOWN = 20
BUGS_SHOWN = 10
JOBS_SHOWN = 10
COMMITS_SHOWN = 20
HEAD_BYTES = 4096  # Of a rollback.log: its first lines say the command and its exit code.

# Error codes a turn ends with for a reason outside Covey (the model service, its quota, its policy): health, not a bug.
EXTERNAL_CODES = frozenset({"rate_limited", "server_fault", "quota_exhausted", "model_blocked", "authentication_error",
                            "model_unavailable", "policy_refusal", "policy_fallback", "policy", "read_only_refused"})
# A limit of the run was reached (core/failure.py LIMITS and the waits that time out).
TIMEOUT_CODES = frozenset({"timeout", "background_timeout", "settle_timeout", "request_hung", "workspace_routing_timeout",
                           "max_turns", "budget_exceeded"})
# Codes that name a fault of Covey's own machinery: a hard bug when they come up.
INTERNAL_CODES = frozenset({"protocol_error", "storage_failed", "output_missing", "cleanup_unconfirmed",
                            "identity_mismatch", "session_guard", "child_unknown", "workdir_missing", "runaway_loop"})
# A stage of a turn slower than this (ms) is slow. The run itself is left out: a long task takes long by design.
SLOW = {"queue_ms": (30 * 60_000, "排队"), "prepare_ms": (30_000, "准备"), "first_output_ms": (180_000, "首个输出"),
        "delivery_ms": (60_000, "投递")}
# What a hard bug fixed without asking must not touch: these go to the owner whatever the evidence.
NO_GO = (
    ("权限", re.compile(r"权限|授权|白名单|谁被服务|permission|access|admit|allows|is_owner|owner_only|auth", re.I)),
    ("删除", re.compile(r"删除|删掉|清理|归档|delete|remove|unlink|rmtree|purge|\brm\b", re.I)),
    ("对外发消息", re.compile(r"发消息|发送|群发|私聊|推送|投递|通知|send|deliver|outbox|lark-cli|reply|notify", re.I)),
    ("页面布局", re.compile(r"布局|三栏|骨架|改版|侧栏|样式|layout|sidebar|css|web/", re.I)),
)

# -- cleaning ----------------------------------------------------------------------------------------------------------

URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s<>\"'`]+", re.I)
QUERY = re.compile(r"(?<=[\w/.-])\?[\w.%-]+=[^\s<>\"'`]*")  # A query left of a link a log line cut before its scheme.
BEARER = re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", re.I)
SECRET_PAIR = re.compile(r"(?i)\b((?:[a-z]+[_-])?(?:pass(?:word|wd)?|pwd|secret|token|api[_-]?key|access[_-]?key|"
                         r"private[_-]?key|authorization|cookie|credential|session[_-]?id)s?)(\s*[=:]\s*)['\"]?[^\s'\",;&)]+")
TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
                   r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|[tu]-[A-Za-z0-9]{20,})")
FEISHU_ID = re.compile(r"\b(ou|oc|om|on|cli)_[0-9A-Za-z]{8,}")
EMAIL = re.compile(r"[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PATH = re.compile(r"(?<![\w/.~:-])(?:~/|/(?=[\w.@+-]+/))(?:[\w.@+-]+/)*[\w.@+-]*")  # Two parts at least, or under ~.
API_PATHS = ("/open-apis/", "/api/")  # A request's path, not a file's.
FILE_SUFFIX = re.compile(r"\.(?:py|pyc|js|mjs|ts|tsx|json|jsonl|log|md|sh|txt|toml|ya?ml|html|css|sqlite|db|gz|lock|pid)\Z")
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
IPV6 = re.compile(r"(?<![\w:])(?=[0-9a-f:]*[a-f])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])", re.I)
BLOB = re.compile(r"(?<![\w+-])(?=[\w+-]*\d)(?=[\w+-]*[A-Za-z])[\w+-]{24,}={0,2}(?![\w+-])")


def short_path(path: str) -> str:
    """An absolute path as it may be shown: a request's path as it is, a module of a package or of this repository from
    there, a file's name, and nothing of a folder (its name may be a person's)."""
    if path.startswith(API_PATHS):
        return path
    for mark in ("/site-packages/", "/covey/"):  # A module of a package or of this repository: the rest says which.
        at = path.rfind(mark)
        if at >= 0:
            return path[at + 1:] if mark == "/covey/" else path[at + len(mark):]
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return f"…/{name}" if FILE_SUFFIX.search(name) else "<路径>"


def _short_url(match: re.Match) -> str:
    url = match.group(0)
    scheme, rest = url.split("://", 1)
    rest = rest.split("@", 1)[1] if "@" in rest.split("/", 1)[0] else rest  # user:password@host
    return f"{scheme}://{rest.split('?', 1)[0]}?…" if "?" in rest else f"{scheme}://{rest}"


def redact(text: str) -> str:
    """``text`` with what may be private taken out: a link's query and login (a query after a cut link's path too), keys
    and tokens, Feishu ids (ou_, oc_, om_, on_, cli_), mail addresses, absolute paths (a repository module keeps its
    path in the repository, another file its name, a folder nothing), IP addresses and long opaque strings."""
    text = QUERY.sub("?…", URL.sub(_short_url, str(text)))
    text = BEARER.sub("Bearer <已去掉>", text)
    text = SECRET_PAIR.sub(r"\1\2<已去掉>", text)
    text = TOKEN.sub("<已去掉>", text)
    text = FEISHU_ID.sub(r"\1_…", text)
    text = EMAIL.sub("<邮箱>", text)
    text = PATH.sub(lambda match: short_path(match.group(0)), text)
    text = IPV4.sub("<ip>", text)
    text = IPV6.sub("<ip>", text)
    return BLOB.sub("<长串>", text)


def clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, an ellipsis saying so."""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def clean(text, limit: int = SAMPLE_CHARS) -> str:
    """``redact`` on one line, its spaces folded, cut to ``limit``."""
    return clip(" ".join(redact(str(text or "")).split()), limit)


QUOTED = re.compile(r"'[^']{0,200}'|\"[^\"]{0,200}\"")
HEXISH = re.compile(r"\b(?:0x[0-9a-f]+|(?=[0-9a-f]*\d)[0-9a-f]{6,})\b", re.I)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def signature(text: str) -> str:
    """What stays of an error line across its repeats: ``redact`` and then quoted words, hex runs and numbers made one
    mark each."""
    text = QUOTED.sub("'…'", redact(text))
    text = NUMBER.sub("N", HEXISH.sub("#", text))
    return clip(" ".join(text.split()), SIGNATURE_CHARS)


def fingerprint(title: str) -> str:
    """The same 12 characters for two titles of one thing: Unicode-folded, lower case, digits, spaces and punctuation out
    (a count or a date in a title changes from day to day)."""
    folded = unicodedata.normalize("NFKC", str(title or "")).lower()
    kept = "".join(ch for ch in folded if ch.isalpha())
    return hashlib.sha1(kept.encode()).hexdigest()[:12]


def stable_key(kind: str, title: str) -> str:
    """A proposal's key that stays the same while its title says the same thing: ``<kind>-<fingerprint>``."""
    return f"{kind}-{fingerprint(title)}"


# -- time --------------------------------------------------------------------------------------------------------------

def epoch(value) -> float | None:
    """Seconds since the epoch of an ISO time (``Z`` or an offset; none is local time) or a number; None otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def local_iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


# -- reading -----------------------------------------------------------------------------------------------------------

def read_json(path: Path):
    """The JSON object in ``path``; None when it is missing, not JSON or not an object."""
    try:
        data = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass(frozen=True)
class Places:
    """Where one machine keeps what the scan reads: its state directory, its data home (None: the auto-release, the
    memory watchdog and the deploy runs are not looked at) and the repositories whose commits are summed up."""
    state_dir: Path
    data_home: Path | None = None
    repos: tuple = ()


@dataclass(frozen=True)
class Job:
    """The metadata of one job record ``scan`` keeps; nothing the owner or a model wrote."""
    job_id: int
    topic_id: str
    status: str
    code: str
    interrupted_by: str
    harness: str
    model: str
    updated_at: float
    elapsed: float
    latency: tuple  # (stage, ms) of SLOW's stages the record has
    fact: tuple | None  # 实查: (files not found, commits not known, tests said passed but not run)


def _text(value, limit: int = 80) -> str:
    return clip(value, limit) if isinstance(value, str) else ""


def _number(value) -> float:
    """A JSON number, or one written as text (the memory watchdog writes some so); 0 for anything else."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value) if isinstance(value, str) else 0.0
    except ValueError:
        return 0.0


def job_of(raw: dict) -> Job | None:
    """The ``Job`` of a parsed job record; None for one without a status or an update time. Reads WANTED's fields alone."""
    updated = epoch(raw.get("updated_at"))
    if not isinstance(raw.get("status"), str) or updated is None:
        return None
    latency = raw.get("latency_ms") if isinstance(raw.get("latency_ms"), dict) else {}
    fact = raw.get("fact_check")
    counts = None
    if isinstance(fact, dict) and fact:
        files, commits, tests = (fact.get(part) if isinstance(fact.get(part), dict) else {}
                                 for part in ("files", "commits", "tests"))
        counts = (len(files.get("unfound") or ()), len(commits.get("unknown") or ()),
                  bool(tests.get("claimed")) and not tests.get("ran"))
    return Job(job_id=int(_number(raw.get("job_id"))), topic_id=_text(raw.get("topic_id")), status=raw["status"],
               code=_text(raw.get("failure_code"), 40), interrupted_by=_text(raw.get("interrupted_by"), 40),
               harness=_text(raw.get("harness_id"), 40), model=_text(raw.get("model"), 60), updated_at=updated,
               elapsed=_number(raw.get("elapsed_seconds")),
               latency=tuple((stage, _number(latency[stage])) for stage in SLOW if stage in latency),
               fact=counts)


WANTED = ("status", "updated_at", "job_id", "topic_id", "failure_code", "interrupted_by", "harness_id", "model",
          "elapsed_seconds", "latency_ms", "fact_check")  # The fields ``job_of`` reads; tests hold it to these.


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
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError, ValueError, IndexError):
        return None
    if "!" in lines:
        return None
    return {line for line in lines if line.endswith(".json") and "/" not in line}


def _by_index(folder: Path, since: float) -> list | None:
    """The names of the job records changed since ``since`` by jobs/.index (core/store.py INDEX: each name's
    ``updated_at``) and the journal since it; None when the index or the journal cannot say."""
    index = read_json(folder / ".index")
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
        if at is not None and at >= since:
            names.add(name)
    return sorted(names) if dated else None  # An index of a release that kept no update times says nothing.


class Reads:
    """Reads under one time limit: what is not done by then is counted as unread and left to its threads."""

    def __init__(self, seconds: float) -> None:
        self.until = time.monotonic() + seconds
        self.unread = 0

    def run(self, items, work) -> list:
        items = list(items)
        if not items:
            return []
        pool = cf.ThreadPoolExecutor(READ_THREADS)
        futures = [pool.submit(work, item) for item in items]
        done, stuck = cf.wait(futures, timeout=max(0.0, self.until - time.monotonic()))
        pool.shutdown(wait=False, cancel_futures=True)
        self.unread += len(stuck)
        results = [future.result() for future in done if future.exception() is None]
        return [result for result in results if result is not None]


def read_jobs(folder: Path, since: float, reads: Reads) -> tuple:
    """(the ``Job`` of each record changed since ``since``, how they were found: ``index`` or ``mtime``, unreadable)."""
    names = _by_index(folder, since)
    how = "index"
    if names is None:
        how = "mtime"
        try:
            listed = [name for name in os.listdir(folder) if name.endswith(".json") and not name.startswith(".")]
        except OSError:
            return [], how, 0

        def fresh(name):
            try:
                return name if os.stat(folder / name).st_mtime >= since else None
            except OSError:
                return None
        names = reads.run(listed, fresh)
    bad = []

    def one(name):
        try:
            raw = json.loads((folder / name).read_bytes())
        except FileNotFoundError:  # Archived or replaced since it was listed.
            return None
        except (OSError, ValueError):
            bad.append(name)
            return None
        job = job_of(raw) if isinstance(raw, dict) else None
        return job if job is not None and job.updated_at >= since else None
    return reads.run(names, one), how, len(bad)


# -- jobs --------------------------------------------------------------------------------------------------------------

def outcome(job: Job) -> str:
    """How ``job`` went wrong: ``timeout``, ``interrupted``, ``restart`` (the Bridge restarted under it), ``failed``; ''
    when it did not, or someone stopped it (a cancel with no error code)."""
    if job.status == "interrupted":
        return "restart" if job.interrupted_by in ("restart", "sigterm") else "interrupted"
    if job.status not in ("failed", "cancelled") or (job.status == "cancelled" and not job.code):
        return ""
    return "timeout" if job.code in TIMEOUT_CODES else "failed"


def _job_row(job: Job, **extra) -> dict:
    return {"job_id": job.job_id, "topic_id": job.topic_id, "status": job.status, "code": job.code or "",
            "harness": job.harness, "model": job.model, "at": local_iso(job.updated_at), **extra}


def jobs_part(jobs: list) -> dict:
    wrong = [(outcome(job), job) for job in jobs if outcome(job)]
    wrong.sort(key=lambda pair: -pair[1].updated_at)
    by_code = Counter(job.code or kind for kind, job in wrong)
    slow = []
    for job in jobs:
        late = [(stage, ms) for stage, ms in job.latency if ms >= SLOW[stage][0]]
        if late:
            slow.append((max(ms for _, ms in late), job, late))
    slow.sort(key=lambda row: -row[0])
    slow_by = Counter(stage for _, _, late in slow for stage, _ in late)
    longest = sorted((job for job in jobs if job.elapsed), key=lambda job: -job.elapsed)[:3]
    part = {"seen": len(jobs), "by_status": dict(Counter(job.status for job in jobs).most_common()),
            "wrong": {kind: sum(1 for k, _ in wrong if k == kind) for kind in ("failed", "timeout", "interrupted", "restart")},
            "by_code": dict(by_code.most_common()),
            "external": sum(1 for _, job in wrong if job.code in EXTERNAL_CODES),
            "items": [_job_row(job, outcome=kind) for kind, job in wrong[:JOBS_SHOWN]],
            "slow": {"count": len(slow), "by_stage": dict(slow_by.most_common()),
                     "items": [_job_row(job, stages={stage: round(ms / 1000, 1) for stage, ms in late})
                               for _, job, late in slow[:JOBS_SHOWN]]},
            "longest": [_job_row(job, elapsed_s=round(job.elapsed)) for job in longest]}
    part["more"] = max(0, len(wrong) - JOBS_SHOWN)
    return part


def checks_part(jobs: list) -> dict:
    checked = [job for job in jobs if job.fact is not None]
    doubtful = [job for job in checked if job.fact[0] or job.fact[1] or job.fact[2]]
    return {"fact_check": {"checked": len(checked), "doubtful": len(doubtful),
                           "files_unfound": sum(job.fact[0] for job in checked),
                           "commits_unknown": sum(job.fact[1] for job in checked),
                           "tests_not_run": sum(1 for job in checked if job.fact[2]),
                           "jobs": [job.job_id for job in doubtful[:JOBS_SHOWN]]},
            "danger_guard": {"recorded": False,
                             "note": "本机高危命令拦截只把拒绝告诉模型，不落盘，巡检读不到命中次数"}}


# -- bridge.log --------------------------------------------------------------------------------------------------------

STAMP = re.compile(r"\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\] ?")
QUIET = re.compile(r"\b(?:errors?|failed|failures?)=(?:0|-|none|null)?(?=[\s,;)]|$)", re.I)
ERROR = re.compile(r"traceback|\[error\]|\w*(?:error|exception)\b|\bfail(?:ed|ure|s)?\b|\brefused\b|\btimed out\b"
                   r"|\brejected\b|\bnot (?:pushed|sent|delivered)\b|\bunhandled\b", re.I)
FRAME = re.compile(r'\s+File "([^"]+)", line (\d+), in (\S+)')
CHAINED = ("During handling of the above exception", "The above exception was the direct cause")
SLOW_IO = re.compile(r"slow (\S+) .*?: ([\d.]+) s so far")
OWN_CODE = re.compile(r"\bcovey/[\w/]+\.py\b")
# Covey's own lines that say one of its rules was about to be broken: a bug of its own whatever the stack.
INVARIANT = re.compile(r"rejected illegal|invariant|should never|unexpected state", re.I)
# Lines Python or a library writes before a traceback that says the same again, with its frames: not counted alone.
LEAD_IN = ("future: <Task", "Task exception was never retrieved", "Exception ignored in")
LIBRARY_LINE = re.compile(r"\[(?:Lark)\]")  # A library's own log line in the Bridge's output.


def log_files(state_dir: Path, since: float) -> list:
    """bridge.log and its rotated copies changed since ``since``, oldest first."""
    found = []
    try:
        names = os.listdir(state_dir)
    except OSError:
        return found
    for name in names:
        number = 0 if name == "bridge.log" else (int(name[11:]) if re.fullmatch(r"bridge\.log\.\d+", name) else None)
        if number is None:
            continue
        try:
            if os.stat(state_dir / name).st_mtime >= since:
                found.append((number, state_dir / name))
        except OSError:
            continue
    return [path for _, path in sorted(found, key=lambda row: -row[0])]


class LogErrors:
    """The error signatures of bridge.log lines read in order: ``line`` each, ``rows`` at the end."""

    def __init__(self, since: float) -> None:
        self.since = since
        self.at = None  # The time of the last stamped line: unstamped lines (a traceback, a library's own) share it.
        self.found = {}  # signature -> row
        self.frames = None  # The (file, line, function) of the traceback being read; None outside one.
        self.lines = 0
        self.slow = Counter()
        self.slowest = {}

    def add(self, text: str, frames=()) -> None:
        """Count ``text``, an error line or a traceback's last line with its ``frames`` ((file, line, function), the
        innermost last): one signature with the innermost frame's file and function, not its line (an edit moves it)."""
        sig = signature(text)
        if frames:
            sig = clip(f"{sig} @ {frames[-1][0]} {frames[-1][2]}", SIGNATURE_CHARS)
        row = self.found.get(sig)
        if row is None:
            row = self.found[sig] = {"key": "log-" + hashlib.sha1(sig.encode()).hexdigest()[:10], "signature": sig,
                                     "count": 0, "first": local_iso(self.at), "last": "", "sample": clean(text),
                                     "stack": [f"{name}:{line} {func}" for name, line, func in frames[-STACK_FRAMES:]],
                                     "own_code": bool(OWN_CODE.search(redact(text)) or INVARIANT.search(text))
                                     or any(name.startswith("covey/") for name, _, _ in frames),
                                     "library": bool(LIBRARY_LINE.match(text)) or bool(frames) and not any(
                                         name.startswith("covey/") for name, _, _ in frames)}
        row["count"] += 1
        row["last"] = local_iso(self.at)

    def line(self, raw: str) -> None:
        stamp = STAMP.match(raw)
        if stamp:
            self.at = epoch(stamp.group(1)) or self.at
            body = raw[stamp.end():]
        else:
            body = raw
        if self.at is None or self.at < self.since:
            self.frames = None
            return
        self.lines += 1
        body = body.rstrip("\n")
        if self.frames is not None and not stamp:
            self._traceback(body)
            return
        self.frames = None
        if body.startswith("Traceback (most recent call last)"):
            self.frames = []
            return
        slow = SLOW_IO.match(body)
        if slow:
            self.slow[slow.group(1)] += 1
            self.slowest[slow.group(1)] = max(self.slowest.get(slow.group(1), 0.0), float(slow.group(2)))
            return
        if body.startswith(LEAD_IN) or not ERROR.search(QUIET.sub("", body)):
            return
        self.add(body)

    def _traceback(self, body: str) -> None:
        frame = FRAME.match(body)
        if frame:
            path, line, func = frame.groups()
            self.frames.append((short_path(path) if path.startswith(("/", "~")) else path, line, func))
        elif body.startswith(CHAINED) or body.startswith("Traceback") or not body.strip():
            return
        elif not body.startswith((" ", "\t")):
            self.add(body, tuple(self.frames))
            self.frames = None

    def rows(self) -> list:
        return sorted(self.found.values(), key=lambda row: (-row["count"], row["signature"]))


def log_part(state_dir: Path, since: float) -> dict:
    errors = LogErrors(since)
    files = log_files(state_dir, since)
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for raw in handle:
                    errors.line(raw)
        except OSError as exc:
            return {"files": [path.name for path in files], "error": f"{path.name}: {type(exc).__name__}"}
    rows = errors.rows()
    return {"files": [path.name for path in files], "lines": errors.lines, "distinct": len(rows),
            "count": sum(row["count"] for row in rows), "errors": rows[:ERRORS_SHOWN],
            "more": max(0, len(rows) - ERRORS_SHOWN),
            "slow_io": {"count": sum(errors.slow.values()),
                        "by_op": {op: {"count": n, "max_s": errors.slowest[op]} for op, n in errors.slow.most_common()}}}


# -- auto-release, memory watchdog, repositories -----------------------------------------------------------------------

RUN_NAME = re.compile(r"(\d{8}-\d{6})-.*autorelease\Z")
EXIT = re.compile(r"^exit=(-?\d+)$", re.M)


def _rollbacks(home: Path, since: float) -> list:
    """The rollbacks of the automatic release in the window: each run under deploy-runs/ that wrote a rollback.log then."""
    try:
        names = os.listdir(home / "deploy-runs")
    except OSError:
        return []
    found = []
    early = dt.datetime.fromtimestamp(since - 6 * 3600).strftime("%Y%m%d-%H%M%S")  # A round runs for well under that.
    for name in sorted(names):
        match = RUN_NAME.match(name)
        if not match or match.group(1) < early:
            continue
        log = home / "deploy-runs" / name / "rollback.log"
        try:
            at = log.stat().st_mtime
            with open(log, "rb") as handle:
                head = handle.read(HEAD_BYTES).decode("utf-8", "replace")
        except OSError:
            continue
        if at >= since:
            code = EXIT.search(head)
            found.append({"at": local_iso(at), "run": match.group(1), "ok": bool(code) and code.group(1) == "0"})
    return found


def auto_release_part(home: Path, since: float) -> dict:
    folder = home / "auto-release"
    if not folder.is_dir():
        return {"present": False, "paused": False, "rollbacks": []}
    paused = read_json(folder / "paused.json")
    current = read_json(folder / "current.json") or {}
    rollbacks = _rollbacks(home, since)
    steps = [step for step in current.get("steps") or () if isinstance(step, dict)]
    stepped = [step for step in steps if step.get("key") == "rollback" and (epoch(step.get("started_at")) or 0) >= since]
    if stepped and not rollbacks:  # The round under way rolled back; its run's log is not there (yet).
        rollbacks = [{"at": local_iso(epoch(stepped[-1].get("started_at"))), "run": "",
                      "ok": stepped[-1].get("state") == "done"}]
    result = current.get("result") if isinstance(current.get("result"), dict) else {}
    last = {"state": _text(current.get("state"), 20), "step": _text(current.get("step"), 40),
            "ok": result.get("ok") if isinstance(result.get("ok"), bool) else None,
            "reason": clean(result.get("reason"), SAMPLE_CHARS),
            "at": local_iso(epoch(current.get("updated_at"))) if epoch(current.get("updated_at")) else ""}
    return {"present": True, "paused": paused is not None,
            "paused_reason": clean(paused.get("reason") or "没写原因", SAMPLE_CHARS) if paused is not None else "",
            "paused_at": _text(paused.get("at"), 40) if paused is not None else "",
            "rollbacks": rollbacks, "last_round": last if current else None}


def memory_guard_part(home: Path, since: float) -> dict:
    path = home / "bridge-services" / "memory-guard" / "events.jsonl"
    try:
        if path.stat().st_mtime < since:
            return {"present": True, "events": 0, "by_rule": []}
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return {"present": False, "events": 0, "by_rule": []}
    except OSError as exc:
        return {"present": True, "events": 0, "by_rule": [], "error": type(exc).__name__}
    groups = {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        at = epoch(event.get("time")) if isinstance(event, dict) else None
        if at is None or at < since:
            continue
        key = (_text(event.get("kind"), 20), _text(event.get("rule"), 30))
        group = groups.setdefault(key, {"kind": key[0], "rule": key[1], "count": 0, "max_rss_mib": 0, "comms": Counter(),
                                        "last": ""})
        group["count"] += 1
        group["max_rss_mib"] = max(group["max_rss_mib"], int(_number(event.get("rss_mib"))))
        if isinstance(event.get("comm"), str):
            group["comms"][clip(event["comm"], 30)] += 1
        group["last"] = local_iso(at)
    rows = sorted(groups.values(), key=lambda group: -group["count"])
    for group in rows:
        group["comms"] = [name for name, _ in group["comms"].most_common(3)]
    return {"present": True, "events": sum(group["count"] for group in rows), "by_rule": rows,
            "kills": sum(group["count"] for group in rows if group["kind"] == "kill")}


def repo_part(repo: Path, since: float) -> dict:
    name = Path(repo).name
    try:
        done = subprocess.run(["git", "-C", str(repo), "log", f"--since=@{int(since)}", "--no-merges",
                               "--format=%h%x1f%ct%x1f%s", "HEAD"], capture_output=True, text=True, timeout=GIT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"name": name, "error": type(exc).__name__, "commits": 0, "items": []}
    if done.returncode != 0:
        return {"name": name, "error": clean(done.stderr, 120), "commits": 0, "items": []}
    rows = [line.split("\x1f", 2) for line in done.stdout.splitlines() if line.count("\x1f") == 2]
    items = [{"commit": commit, "at": local_iso(float(at)), "subject": clean(subject, 100)}
             for commit, at, subject in rows[:COMMITS_SHOWN]]
    return {"name": name, "commits": len(rows), "items": items, "more": max(0, len(rows) - COMMITS_SHOWN)}


# -- the scan ----------------------------------------------------------------------------------------------------------

def scan(places: Places, hours: float = HOURS, now: float | None = None, read_seconds: float = READ_SECONDS) -> dict:
    """The health report of ``places`` for the ``hours`` before ``now``: what each part found, cleaned, JSON-ready."""
    now = time.time() if now is None else now
    since = now - hours * 3600
    state_dir = Path(places.state_dir)
    took, notes = {}, []

    started = time.monotonic()
    reads = Reads(read_seconds)
    jobs, how, unreadable = read_jobs(state_dir / "jobs", since, reads)
    took["jobs"] = round((time.monotonic() - started) * 1000)
    if reads.unread:
        notes.append(f"{reads.unread} 份任务记录在 {read_seconds:.0f} 秒内没读完，计数偏少")
    if unreadable:
        notes.append(f"{unreadable} 份任务记录读不出")

    started = time.monotonic()
    log = log_part(state_dir, since)
    took["log"] = round((time.monotonic() - started) * 1000)
    if log.get("error"):
        notes.append(f"bridge.log 没读完：{log['error']}")

    report = {"version": VERSION, "generated_at": local_iso(now),
              "window": {"since": local_iso(since), "until": local_iso(now), "hours": hours},
              "jobs": {**jobs_part(jobs), "found_by": how, "unread": reads.unread, "unreadable": unreadable},
              "log": log, "checks": checks_part(jobs)}
    home = Path(places.data_home) if places.data_home else None
    started = time.monotonic()
    report["auto_release"] = auto_release_part(home, since) if home else {"present": False, "paused": False, "rollbacks": []}
    report["memory_guard"] = memory_guard_part(home, since) if home else {"present": False, "events": 0, "by_rule": []}
    took["data_home"] = round((time.monotonic() - started) * 1000)
    if home is None:
        notes.append("没给数据根：自动上线、内存看门狗没看")
    started = time.monotonic()
    report["repos"] = [repo_part(Path(repo), since) for repo in places.repos]
    took["repos"] = round((time.monotonic() - started) * 1000)
    report["took_ms"] = took
    report["notes"] = notes
    return report


# -- cooldown, bugs and the briefing -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Cooled:
    """One item of cooldown.json: a proposal the owner skipped or approved, not proposed again until ``expires_at``."""
    key: str
    title: str
    status: str
    updated_at: float
    expires_at: float
    briefing_id: str


def load_cooldown(path: Path) -> tuple:
    """The ``Cooled`` items of a cooldown.json (``{"version": 1, "items": {"<key>": {title, status, updated_at,
    expires_at, briefing_id}}}``) and what was left out of it, in words: an item with an unknown status or no time is."""
    data = read_json(path)
    if data is None:
        return (), ([] if not Path(path).exists() else [f"{Path(path).name} 读不出"])
    if data.get("version") != 1 or not isinstance(data.get("items"), dict):
        return (), [f"{Path(path).name} 不是第 1 版的格式"]
    items, skipped = [], []
    for key, raw in data["items"].items():
        raw = raw if isinstance(raw, dict) else {}
        updated = epoch(raw.get("updated_at"))
        expires = epoch(raw.get("expires_at"))
        if raw.get("status") not in ("skipped", "approved") or updated is None:
            skipped.append(str(key))
            continue
        items.append(Cooled(key=str(key), title=_text(raw.get("title"), 200), status=raw["status"], updated_at=updated,
                            expires_at=expires if expires is not None else updated + COOLDOWN_DAYS * 86400,
                            briefing_id=_text(raw.get("briefing_id"), 80)))
    notes = [f"{Path(path).name} 有 {len(skipped)} 条状态或时间不对，没算进冷却"] if skipped else []
    return tuple(items), notes


def expired(item: Cooled, now: float) -> bool:
    return now >= item.expires_at


def cooling(cooldown, key: str, title: str, now: float) -> Cooled | None:
    """The unexpired item of ``cooldown`` that is this proposal: the same key, or a title with the same ``fingerprint``."""
    wanted = fingerprint(title)
    for item in cooldown:
        if not expired(item, now) and (item.key == key or (item.title and fingerprint(item.title) == wanted)):
            return item
    return None


def no_go(*texts: str) -> str:
    """The NO_GO area ``texts`` touch (权限, 删除, 对外发消息, 页面布局); '' for none."""
    joined = " ".join(texts)
    return next((area for area, words in NO_GO if words.search(joined)), "")


def circuit_breaker(report: dict) -> dict:
    """``{paused, reasons}``: the automatic release paused, or rolled back in the window, stops fixing without asking."""
    auto = report["auto_release"]
    reasons = [f"自动上线暂停中：{auto['paused_reason']}"] if auto["paused"] else []
    reasons += [f"{row['at'][11:16]} 自动上线回滚过一次{'' if row['ok'] else '（回滚也没成功）'}" for row in auto["rollbacks"]]
    return {"paused": bool(reasons), "reasons": reasons}


def bug_candidates(report: dict) -> list:
    """The bugs the report points at, each ``{key, title, source, count, hard, evidence, stack}``: bridge.log's error
    signatures (a library's, which Covey cannot fix, folded into one), turns that failed for a reason of Covey's own (an
    external one is health, not a bug), the memory watchdog's kills and slow stages; those with ``hard`` first, then by
    count. ``hard``: the evidence names Covey's own code (a traceback through it, a line naming one of its modules or
    one of its rules about to be broken, an INTERNAL_CODES failure)."""
    bugs = []
    rows = report["log"].get("errors") or ()
    for row in rows:
        if row["library"] and not row["own_code"]:
            continue
        bugs.append({"key": row["key"], "title": clip(f"bridge.log 报错：{row['signature']}", TITLE_CHARS),
                     "source": "bridge.log", "count": row["count"], "hard": row["own_code"],
                     "evidence": row["sample"], "stack": row["stack"]})
    library = [row for row in rows if row["library"] and not row["own_code"]]
    if library:  # Covey cannot fix a library's reconnects: one line of them all, for the health of the day.
        names = sorted({(row["stack"][-1] if row["stack"] else row["signature"]).split(" ", 1)[0] for row in library})
        bugs.append({"key": "log-library", "title": f"第三方库报错 {sum(row['count'] for row in library)} 次",
                     "source": "bridge.log", "count": sum(row["count"] for row in library), "hard": False,
                     "evidence": clip("、".join(names), SAMPLE_CHARS), "stack": []})
    jobs = report["jobs"]
    for code, count in jobs["by_code"].items():
        if code in EXTERNAL_CODES:
            continue
        why = "到了时间上限" if code in TIMEOUT_CODES else code  # docs/glossary.md: a turn that did not succeed 停住了.
        bugs.append({"key": f"job-{code}", "title": f"{count} 轮停住了（{why}）", "source": "jobs", "count": count,
                     "hard": code in INTERNAL_CODES, "evidence": "、".join(
                         f"#{item['job_id']}" for item in jobs["items"] if (item["code"] or item["outcome"]) == code),
                     "stack": []})
    kills = report["memory_guard"].get("kills") or 0
    if kills:
        rules = "、".join(sorted({group["rule"] for group in report["memory_guard"]["by_rule"] if group["kind"] == "kill"}))
        bugs.append({"key": "memory-guard-kill", "title": f"内存看门狗杀了 {kills} 次进程（{rules}）",
                     "source": "memory-guard", "count": kills, "hard": False, "evidence": rules, "stack": []})
    for stage, count in jobs["slow"]["by_stage"].items():
        limit, words = SLOW[stage]
        shown = [f"#{item['job_id']}" for item in jobs["slow"]["items"] if stage in item["stages"]]
        bugs.append({"key": f"slow-{stage}", "title": f"{words}慢：{count} 轮超过 {limit // 1000} 秒", "source": "jobs",
                     "count": count, "hard": False, "evidence": "、".join(shown), "stack": []})
    return sorted(bugs, key=lambda bug: (not bug["hard"], -bug["count"]))


def plan_auto_fix(bugs: list, breaker: dict, fixed_today: int = 0, per_day: int = AUTO_FIX_PER_DAY) -> list:
    """``bugs`` each with ``auto_fix`` and, when not, ``why_not``: a hard bug outside NO_GO, in order, until ``per_day``
    less what was fixed today; none while the circuit breaker is open."""
    left = max(0, per_day - fixed_today)
    planned = []
    for bug in bugs:
        area = no_go(bug["title"], " ".join(bug["stack"]))  # Not the sample: a field's name in it says nothing.
        why = ("上线熔断中，自动修暂停" if breaker["paused"] else
               "证据没指到 Covey 自己的代码" if not bug["hard"] else
               f"涉及{area}，交给你定" if area else
               f"今天自动修已满 {per_day} 个" if left <= 0 else "")
        if not why:
            left -= 1
        planned.append({**bug, "auto_fix": not why, "why_not": why})
    return planned


def yesterday_of(previous: dict | None, cooldown) -> dict:
    """What became of the previous briefing's proposals: each ``{key, title, status}``, the status the owner's pick in
    cooldown.json (approved, skipped) or ``pending``."""
    picked = {item.key: item.status for item in cooldown}
    out = {"features": [], "bugs": []}
    for part, rows in (("features", "today_features"), ("bugs", "today_bugs")):
        for row in (previous or {}).get(rows) or ():
            if isinstance(row, dict) and isinstance(row.get("key"), str):
                out[part].append({"key": row["key"], "title": _text(row.get("title"), 200),
                                  "status": picked.get(row["key"], "pending")})
    return out


def briefing(report: dict, cooldown=(), previous: dict | None = None, now: float | None = None,
             fixed_today: int = 0) -> dict:
    """The daily briefing of ``report``: ``date``, ``circuit_breaker``, ``yesterday`` (``yesterday_of`` ``previous``),
    ``today_bugs`` (``bug_candidates`` less those cooling, planned by ``plan_auto_fix``: the first BUGS_SHOWN and any to
    fix without asking, ``today_bugs_more`` the rest), ``today_features`` (empty: proposals are written by the step that
    makes them), ``fleet_note`` (other machines: empty on one), ``cooled`` (the bugs left out for their cooldown) and the
    report itself (``health``)."""
    now = time.time() if now is None else now
    breaker = circuit_breaker(report)
    fresh, cooled = [], []
    for bug in bug_candidates(report):
        item = cooling(cooldown, bug["key"], bug["title"], now)
        if item is None:
            fresh.append(bug)
        else:
            cooled.append({"key": bug["key"], "title": bug["title"], "status": item.status,
                           "until": local_iso(item.expires_at)})
    planned = plan_auto_fix(fresh, breaker, fixed_today)
    shown = planned[:BUGS_SHOWN] + [bug for bug in planned[BUGS_SHOWN:] if bug["auto_fix"]]
    return {"version": VERSION, "date": dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
            "circuit_breaker": breaker, "yesterday": yesterday_of(previous, cooldown),
            "today_bugs": shown, "today_bugs_more": len(planned) - len(shown), "today_features": [], "fleet_note": "",
            "cooled": cooled, "health": report}


def previous_briefing(state_dir: Path, now: float) -> dict | None:
    """The briefing of the day before ``now`` (BRIEFING_NAME under BRIEFINGS), None when there is none."""
    day = dt.datetime.fromtimestamp(now - 86400).strftime("%Y-%m-%d")
    return read_json(Path(state_dir) / BRIEFINGS / BRIEFING_NAME.format(date=day))
