"""每日健康巡检: what went wrong on a machine in the last hours, read only and without a model or the network, cleaned of
anything private (core/scan_io.py ``redact``, ``kept``) before it is kept, and the daily briefing (日报) built from it with its proposal
cooldown and the guard rails of a hard bug fixed without asking.

What ``scan`` reads, each part on its own (a part that cannot be read says so in ``notes`` and the others go on):

- ``jobs``: the job records changed in the window, found by jobs/.index's ``updated_at`` and the journal written since
  it (core/store.py), or by each file's mtime when those cannot be used. Only their metadata is kept (``job_of``): its
  status, why it did not succeed (core/failure.py ``failure_code``), Harness, model, the stages' latency and 实查's
  counts; the owner's words and the reply are never kept.
- ``log``: bridge.log and its rotated files changed in the window: error lines and tracebacks, each made one signature
  (numbers, ids, paths and quoted words out) and counted, with a cleaned sample and the traceback's last frames; and the
  slow disk operations core/storage_watch.py logged.
- ``checks``: 实查 (the ``fact_check`` of the job records, core/fact_check.py, and the replies sent back for it, their
  ``fact_bounce``); 本机高危命令拦截 (core/danger_guard.py)
  keeps no record of what it stopped, which the report says.
- ``auto_release``: ``<data home>/auto-release/``: ``paused.json`` (there at all: paused), ``rollback.json`` (the last
  rollback, written before it runs) and the ``rollback`` step of ``current.json``; and each ``deploy-runs/*-autorelease``
  run whose ``rollback.log`` changed in the window. A marker that is there and cannot be read counts as set.
- ``memory_guard``: ``<data home>/bridge-services/memory-guard/events.jsonl`` (and ``events.1.jsonl``, the one before it)
  in the window, by kind, rule and result, without command lines or capture paths; a kill counts when it took.
- ``repos``: ``git log`` of each repository given, in the window: short commit, time and subject.
- ``attention``: 人参与率 of the whole China days before (yesterday, the last seven and the seven before them),
  whatever the window (core/attention_scan.py); jobs/.index is read once for it and ``jobs``, and their record reads
  share one time limit.
- ``self_drive``: Covey 自驱账 of the 群日报's project (``Places.project_id``; none without one) over the same whole
  days: the work the owner raised himself against what Covey found and pushed on its own (core/self_drive.py), its
  record reads under a time limit of their own.
- ``repeats``: 返工与重跑 of the same project over the last seven days: why its work was returned, and the test modules
  that passed only when run again too often, with the topics they did (core/repeat_scan.py).

Times are China time (core/quiet_hours.py ``ZONE``), the briefing's date too. The briefing (``briefing``) and
``<state>/daily-briefings/`` (``config.json``, ``cooldown.json``, a briefing a day) are shared with the card that shows
the briefing and takes the owner's picks: this module only reads them. So is ``ui-patrol/<date>.json`` there, the UI
巡检 scripts/daily_ui_patrol.py wrote that day (``ui_patrol``): the briefing takes its hard defects and its candidates.
"""
from __future__ import annotations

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

from covey.core import (attention_briefing, attention_scan, failure, local_paths, repeat_scan, self_drive, state_adapter,
                        state_router)
from covey.core.quiet_hours import ZONE
from covey.core.scan_io import (CHANNEL, DOC_TOKEN, EMAIL, FEISHU_ID, IPV4, PHONE, READ_SECONDS, RESOURCE, TOKEN, Reads,
                                as_number, epoch, job_names, jobs_index, read_json, redact, short_path)

VERSION = 1
HOURS = 24.0
BRIEFINGS = "daily-briefings"  # Under the state directory: config.json, cooldown.json and one briefing a day.
CONFIG = "config.json"
COOLDOWN = "cooldown.json"
BRIEFING_NAME = "{date}.json"
UI_PATROL = "ui-patrol"  # Under BRIEFINGS: a UI 巡检 a day (scripts/daily_ui_patrol.py), its screenshots in <date>/.
UI_SHOWN, UI_CANDIDATES, UI_SIZES, UI_NOTES = 5, 5, 6, 3  # Of a UI 巡检 the 日报 carries at most (the rest counted).
SIZE = re.compile(r"\d{3,4}x\d{3,4}")  # A viewport the UI 巡检 drew the page at: 1440x900.
PROJECT = re.compile(r"[0-9a-z]{6,32}")  # core/projects.py ID_RE.
COOLDOWN_DAYS = 14  # A proposal the owner skipped or approved is not proposed again for this long.
AUTO_FIX_PER_DAY = 2  # Hard bugs fixed without asking, at most, in a day.
# What config.json may set: (default, lowest, highest). max_bugs_per_day is also how many bugs the card lists.
SETTINGS = {"max_bugs_per_day": (AUTO_FIX_PER_DAY, 0, 20), "cooldown_days": (COOLDOWN_DAYS, 1, 365)}
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")  # A proposal's key, in the briefing and in cooldown.json.
COOLED = ("skipped", "approved")  # The statuses of cooldown.json's items.
AUTO_FIX_STATUS = "待自动修"
GIT_SECONDS = 10
SAMPLE_CHARS = 160
SIGNATURE_CHARS = 120
TITLE_CHARS = 60  # The card takes titles of 80 at most.
NOTE_CHARS = 160  # A reason or a why-not; the card takes 160 at most.
STACK_FRAMES = 3
ERRORS_SHOWN = 20
BUGS_SHOWN = 10
JOBS_SHOWN = 10
COMMITS_SHOWN = 20
END_BYTES = 4096  # Of a rollback.log read at its start (its second line says the exit code), then at its end.

# Why a turn did not succeed (core/failure.py failure_code) when the reason is outside Covey's own code: the model
# service, its quota or policy, the network, the task's own size, a work folder someone removed. Health, not a bug.
EXTERNAL_CODES = frozenset({"rate_limited", "server_fault", "quota_exhausted", "model_blocked", "authentication_error",
                            "model_unavailable", "policy_refusal", "policy_fallback", "policy", "read_only_refused",
                            "workspace_routing_timeout", "request_hung", "workdir_missing", "max_turns",
                            "budget_exceeded"})
TIMEOUT_CODES = frozenset({"timeout", "background_timeout", "settle_timeout", "request_hung"})
LIMIT_CODES = frozenset({"max_turns", "budget_exceeded"})
# Codes that name a fault of Covey's own machinery: a hard bug when they come up.
INTERNAL_CODES = frozenset({"protocol_error", "storage_failed", "output_missing", "cleanup_unconfirmed",
                            "identity_mismatch", "session_guard", "child_unknown", "undelivered"})
NOT_WRONG = frozenset({"", "member_stopped"})  # Did not go wrong: it succeeded, or someone stopped it.
CODE_WORDS = {**failure.BROKE, **failure.UNFINISHED, **failure.LIMITS, "undelivered": "做完了但结果没发出去",
              "start_failed": "任务进程没能启动", "failed": "记录里没写原因", "incomplete": "没做完"}
# A stage of a turn slower than this (ms) is slow. The run itself is left out: a long task takes long by design.
SLOW = {"queue_ms": (30 * 60_000, "排队"), "prepare_ms": (30_000, "准备"), "first_output_ms": (180_000, "首个输出"),
        "delivery_ms": (60_000, "投递")}
# The operations core/storage_watch.py names in its "slow <op> <file>" lines.
SLOW_OPS = frozenset({"等锁", "持锁", "查目录", "列目录", "查文件", "读文件", "读记录", "建目录", "写文件", "等写完"})


def _terms(*words: str) -> str:
    """``words`` (regular expressions) as one, each standing alone among ASCII letters and digits: ``send`` is not in
    ``sender`` but is in ``proxy_send``."""
    return r"(?<![A-Za-z0-9])(?:" + "|".join(words) + r")(?![A-Za-z0-9])"


# What a hard bug fixed without asking must not touch: these go to the owner whatever the evidence. Read on the bug's
# whole signature, its code and its stack (module, function), not on its shortened title or its sample.
NO_GO = (
    ("权限", re.compile(r"权限|授权|白名单|谁被服务|放行|covey/app/access\.py|" + _terms(
        "admit", "admits", "admitted", "allows?", "is_owner", "owner_only", "danger_guard", "device_access",
        r"approv\w*", "access_rules?"), re.I)),
    ("删除", re.compile(r"删除|删掉|清理|归档|" + _terms(
        r"delete\w*", r"\w*_delete", "rm", "rmtree", r"unlink\w*", r"purge\w*", r"prune\w*", r"cleanup\w*",
        "maintenance", r"job_archive\w*"), re.I)),
    ("对外发消息", re.compile(r"发消息|发送|群发|私聊|推送|投递|通知|发出去|covey/feishu/|lark-cli|open-apis/im|" + _terms(
        r"messenger\w*", r"outbox\w*", "proxy_send", "owner_send", "relay_send", "saved_send", "turn_delivery",
        r"redeliver\w*", "undelivered", "deliver", "delivered", r"deliver_\w+", r"notify\w*", r"notification\w*"), re.I)),
    ("页面布局", re.compile(r"布局|三栏|骨架|改版|侧栏|样式|web/client/|covey/cards/|\.tsx\b|\.css\b|" + _terms(
        "layout", "sidebar"), re.I)),
)

def clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, an ellipsis saying so."""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def clean(text, limit: int = SAMPLE_CHARS) -> str:
    """``redact`` on one line, its spaces folded, cut to ``limit``."""
    return clip(" ".join(redact(text or "").split()), limit)


# A field kept as it is when it has one of these shapes (and nothing in it ``redact`` would take out).
WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")  # An error code, a status, a kind, a rule, a result.
STEP = re.compile(r"[a-z][a-z0-9_-]{0,39}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,59}")  # A release, a process, a repository.
# A Harness or a model: a name, or a provider's (``flux/gemini-4-neon-261118``), two slashes at most, none first.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,59}(?:/[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,59}){0,2}")
# What a model's name must not hold, of what ``redact`` takes out: a long run is a model's own name (``-20251101``).
NOT_A_MODEL = (TOKEN, FEISHU_ID, RESOURCE, DOC_TOKEN, CHANNEL, EMAIL, IPV4, PHONE)
TOPIC = re.compile(r"[0-9A-Za-z-]{8,64}")  # A topic id: a hash (64 or 32 hex), never a Feishu id's underscore.
FUNC = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,60}|<[a-z_]{1,20}>")
COMMIT = re.compile(r"[0-9a-f]{4,40}")


def kept(value, shape: re.Pattern, other: str = "?") -> str:
    """``value`` as it is when it is text of ``shape`` that ``redact`` leaves alone, '' for no text, ``other`` else."""
    if not isinstance(value, str) or not value:
        return ""
    return value if shape.fullmatch(value) and redact(value) == value else other


def model_name(value) -> str:
    """A Harness's or a model's name as it is when it has MODEL's shape and none of NOT_A_MODEL in it, '' for no text,
    ``?`` else (``kept`` with a long run allowed)."""
    if not isinstance(value, str) or not value:
        return ""
    return value if MODEL.fullmatch(value) and not any(rule.search(value) for rule in NOT_A_MODEL) else "?"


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
    (a count or a date in a title changes from day to day); '' for a title with no letter, which matches nothing (the
    card's ``fingerprint`` is the same)."""
    folded = unicodedata.normalize("NFKC", str(title or "")).lower()
    letters = "".join(ch for ch in folded if ch.isalpha())
    return hashlib.sha1(letters.encode()).hexdigest()[:12] if letters else ""


def stable_key(kind: str, title: str) -> str:
    """A proposal's key that stays the same while its title says the same thing: ``<kind>-<fingerprint>``, or of the
    title's own text when it has no letter."""
    return f"{kind}-{fingerprint(title) or hashlib.sha1(str(title or '').encode()).hexdigest()[:12]}"


# -- time --------------------------------------------------------------------------------------------------------------

def local_iso(seconds: float) -> str:
    """``seconds`` as an ISO time in China time (+08:00)."""
    return dt.datetime.fromtimestamp(seconds, ZONE).isoformat(timespec="seconds")


def day_of(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, ZONE).strftime("%Y-%m-%d")


# -- reading -----------------------------------------------------------------------------------------------------------

def there(path: Path) -> bool:
    """Whether ``path`` is there (a 状态服务 row in DB mode: daily-briefings/config.json and cooldown.json are); True when
    that cannot be told (its stat refused, the service not answering): a marker that stops something is taken as set
    rather than missed."""
    try:
        routed = state_router.routed_path_exists(path)
        if routed is not None:
            return routed
        os.stat(path)
    except FileNotFoundError:
        return False
    except (OSError, *state_adapter.UNAVAILABLE):
        return True
    return True


@dataclass(frozen=True)
class Places:
    """Where one machine keeps what the scan reads: its state directory, its data home (None: the auto-release, the
    memory watchdog and the deploy runs are not looked at) and the repositories whose commits are summed up."""
    state_dir: Path
    data_home: Path | None = None
    repos: tuple = ()
    project_id: str = ""  # The 群日报's project (config.json): its 自驱账 is counted; '' counts none.


@dataclass(frozen=True)
class Job:
    """The metadata of one job record ``scan`` keeps; nothing the owner or a model wrote."""
    job_id: int
    topic_id: str
    status: str
    code: str  # core/failure.py failure_code: why the turn did not succeed; '' when it did or the owner stopped it
    harness: str
    model: str
    updated_at: float
    elapsed: float
    latency: tuple  # (stage, ms) of SLOW's stages the record has
    # 实查: (files not found, commits not known, tests said passed but not run, relative files not found, delivered commits
    # not checked before review: the last three are what 实查退回 holds a reply to, core/fact_check.py hard).
    fact: tuple | None
    bounced: str  # 实查退回: what came of the reply sent back once (core/fact_check.py BOUNCE_FIELD's "how"); '' for none


def job_of(raw: dict) -> Job | None:
    """The ``Job`` of a parsed job record; None for one without a status or an update time. Every text kept is of a
    known shape (``kept``), or left out."""
    updated = epoch(raw.get("updated_at"))
    if not isinstance(raw.get("status"), str) or updated is None:
        return None
    latency = raw.get("latency_ms") if isinstance(raw.get("latency_ms"), dict) else {}
    fact = raw.get("fact_check")
    counts = None
    if isinstance(fact, dict) and fact:
        files, commits, tests, checks = (fact.get(part) if isinstance(fact.get(part), dict) else {}
                                         for part in ("files", "commits", "tests", "checks"))
        unfound = [path for path in files.get("unfound") or () if isinstance(path, str)]
        counts = (len(unfound), len(commits.get("unknown") or ()), bool(tests.get("claimed")) and not tests.get("ran"),
                  sum(not path.startswith("/") for path in unfound), len(checks.get("unchecked") or ()))
    bounce = raw.get("fact_bounce")
    topic = raw.get("topic_id")
    return Job(job_id=int(as_number(raw.get("job_id"))),
               topic_id=topic if isinstance(topic, str) and TOPIC.fullmatch(topic) else "",
               status=kept(raw["status"], WORD, "other"), code=kept(failure.failure_code(raw), WORD, "other"),
               harness=model_name(raw.get("harness_id")), model=model_name(raw.get("model")), updated_at=updated,
               elapsed=as_number(raw.get("elapsed_seconds")),
               latency=tuple((stage, as_number(latency[stage])) for stage in SLOW if stage in latency),
               fact=counts, bounced=kept(bounce.get("how"), WORD, "other") if isinstance(bounce, dict) and bounce else "")


# The fields of a job record the scan never reads: what the owner and the model wrote (tests hold job_of to it).
BODY_FIELDS = ("prompt_text", "user_text", "final_text", "polished_final_text", "asked_text", "question_text")


def read_jobs(folder: Path, since: float, reads: Reads, index: dict | None) -> tuple:
    """(the ``Job`` of each record changed since ``since``, by ``index`` (jobs/.index as read) or the files' mtime, how
    they were found: ``index``, ``mtime`` or ``none``, what kept some from being read, in words: the folder, records
    that are not JSON)."""
    names, how, notes = job_names(folder, since, reads, index)
    bad = []

    def one(name):
        try:
            raw = json.loads(state_router.read_text(folder / name))
        except FileNotFoundError:  # Archived or replaced since it was listed.
            return None
        except (OSError, ValueError):
            bad.append(name)
            return None
        job = job_of(raw) if isinstance(raw, dict) else None
        return job if job is not None and job.updated_at >= since else None
    jobs = reads.run(names, one)
    return jobs, how, notes + ([f"{len(bad)} 份任务记录读不出"] if bad else [])


# -- jobs --------------------------------------------------------------------------------------------------------------

def outcome(job: Job) -> str:
    """How ``job`` went wrong, by its ``code``: ``restart`` (the Bridge restarted under it), ``interrupted``,
    ``timeout``, ``limit`` (its turns or its budget ran out), ``failed``; '' when it did not, or someone stopped it."""
    if job.code in NOT_WRONG:
        return ""
    if job.code in ("restart", "interrupted"):
        return job.code
    return "timeout" if job.code in TIMEOUT_CODES else "limit" if job.code in LIMIT_CODES else "failed"


WRONG_KINDS = ("failed", "timeout", "limit", "interrupted", "restart")


def _job_row(job: Job, **extra) -> dict:
    return {"job_id": job.job_id, "topic_id": job.topic_id, "status": job.status, "code": job.code,
            "harness": job.harness, "model": job.model, "at": local_iso(job.updated_at), **extra}


def jobs_part(jobs: list) -> dict:
    wrong = [(outcome(job), job) for job in jobs if outcome(job)]
    wrong.sort(key=lambda pair: -pair[1].updated_at)
    slow = []
    for job in jobs:
        late = [(stage, ms) for stage, ms in job.latency if ms >= SLOW[stage][0]]
        if late:
            slow.append((max(ms for _, ms in late), job, late))
    slow.sort(key=lambda row: -row[0])
    longest = sorted((job for job in jobs if job.elapsed), key=lambda job: -job.elapsed)[:3]
    return {"seen": len(jobs), "by_status": dict(Counter(job.status for job in jobs).most_common()),
            "wrong": {kind: sum(1 for k, _ in wrong if k == kind) for kind in WRONG_KINDS},
            "by_code": dict(Counter(job.code for _, job in wrong).most_common()),
            "external": sum(1 for _, job in wrong if job.code in EXTERNAL_CODES),
            "items": [_job_row(job, outcome=kind) for kind, job in wrong[:JOBS_SHOWN]],
            "more": max(0, len(wrong) - JOBS_SHOWN),
            "slow": {"count": len(slow),
                     "by_stage": dict(Counter(stage for _, _, late in slow for stage, _ in late).most_common()),
                     "items": [_job_row(job, stages={stage: round(ms / 1000, 1) for stage, ms in late})
                               for _, job, late in slow[:JOBS_SHOWN]],
                     "more": max(0, len(slow) - JOBS_SHOWN)},
            "longest": [_job_row(job, elapsed_s=round(job.elapsed)) for job in longest]}


def checks_part(jobs: list) -> dict:
    checked = [job for job in jobs if job.fact is not None]
    doubtful = [job for job in checked if job.fact[0] or job.fact[1] or job.fact[2] or job.fact[4]]
    # Sent back: a second run that started (one "skipped" never did). Set right: its reply went out, and the 实查 of it
    # found nothing left that it was sent back for (an absolute path not found is only noted).
    bounced = [job for job in jobs if job.bounced and job.bounced != "skipped"]
    fixed = [job for job in bounced
             if job.bounced == "replaced" and not (job.fact and (job.fact[3] or job.fact[2] or job.fact[4]))]
    return {"fact_check": {"checked": len(checked), "doubtful": len(doubtful),
                           "files_unfound": sum(job.fact[0] for job in checked),
                           "commits_unknown": sum(job.fact[1] for job in checked),
                           "tests_not_run": sum(1 for job in checked if job.fact[2]),
                           "commits_unchecked": sum(job.fact[4] for job in checked),
                           "sent_back": len(bounced), "sent_back_fixed": len(fixed),
                           "jobs": [job.job_id for job in doubtful[:JOBS_SHOWN]],
                           "more": max(0, len(doubtful) - JOBS_SHOWN)},
            "danger_guard": {"recorded": False,
                             "note": "本机高危命令拦截只把拒绝告诉模型，不落盘，巡检读不到命中次数"}}


# -- bridge.log --------------------------------------------------------------------------------------------------------

STAMP = re.compile(r"\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\] ?")
QUIET = re.compile(r"\b(?:errors?|failed|failures?)=(?:0|-|none|null)?(?=[\s,;)]|$)", re.I)
ERROR = re.compile(r"traceback|\[error\]|(?:error|exception)\b|\bfail(?:ed|ure|s)?\b|\brefused\b|\btimed out\b"
                   r"|\brejected\b|\bnot (?:pushed|sent|delivered)\b|\bunhandled\b", re.I)
FRAME = re.compile(r'\s+File "([^"]+)", line (\d+), in (\S+)')
CHAINED = ("During handling of the above exception", "The above exception was the direct cause")
SLOW_IO = re.compile(r"slow (\S+) [^:]*: (\d+(?:\.\d+)?) s so far")
OWN_CODE = re.compile(r"\bcovey/[\w/]+\.py\b")
# Covey's own lines that say one of its rules was about to be broken: a bug of its own whatever the stack.
INVARIANT = re.compile(r"rejected illegal|invariant|should never|unexpected state", re.I)
# Lines Python or a library writes before a traceback that says the same again, with its frames: not counted alone.
LEAD_IN = ("future: <Task", "Task exception was never retrieved", "Exception ignored in")
LIBRARY_LINE = re.compile(r"\[(?:Lark)\]")  # A library's own log line in the Bridge's output.
PSEUDO_FILE = re.compile(r"<[\w .-]{1,60}>")  # A frame of no file: <frozen importlib._bootstrap>, <string>.


def frame_of(path: str, line: str, func: str) -> tuple:
    """A traceback frame as it may be kept: its file from covey/ or site-packages/ on, or its name alone (a relative
    path too), cleaned; its function's name when it is one."""
    name = path if PSEUDO_FILE.fullmatch(path) else redact(short_path("/" + path.replace("\\", "/").lstrip("/")))
    return name, line, func if FUNC.fullmatch(func) else "?"


def log_files(state_dir: Path, since: float) -> tuple:
    """(bridge.log and its rotated copies changed since ``since``, oldest first; what kept the folder or a file from
    being looked at, in words). Scans both host-local and legacy directories and deduplicates by ``(st_dev, st_ino)``."""
    found, problems = [], []
    legacy_dir = Path(state_dir)
    try:
        local_dir = local_paths.bridge_logs_dir(state_dir, probe_write=False)
    except OSError:
        local_dir = legacy_dir
    dirs = [local_dir] if local_dir == legacy_dir else [local_dir, legacy_dir]
    any_listed = False
    list_errors: list[str] = []
    seen_inodes: set[tuple[int, int]] = set()
    for folder in dirs:
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        except OSError as exc:
            list_errors.append(f"{folder.name}（{type(exc).__name__}）")
            continue
        any_listed = True
        for name in names:
            number = 0 if name == "bridge.log" else (int(name[11:]) if re.fullmatch(r"bridge\.log\.\d+", name) else None)
            if number is None:
                continue
            candidate = folder / name
            try:
                st = os.stat(candidate)
            except FileNotFoundError:  # Rotated away since it was listed.
                continue
            except OSError as exc:
                problems.append(f"{name}（{type(exc).__name__}）")
                continue
            identity = (st.st_dev, st.st_ino)
            if identity in seen_inodes:
                continue
            seen_inodes.add(identity)
            if st.st_mtime >= since:
                found.append((number, st.st_mtime, candidate))
    if not any_listed and list_errors:
        return [], [f"状态目录列不出（{'、'.join(list_errors)}）"]
    return [path for _, _, path in sorted(found, key=lambda row: (-row[0], row[1]))], problems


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
            op = slow.group(1) if slow.group(1) in SLOW_OPS else "其他"
            self.slow[op] += 1
            self.slowest[op] = max(self.slowest.get(op, 0.0), as_number(slow.group(2)))
            return
        if body.startswith(LEAD_IN) or not ERROR.search(QUIET.sub("", body)):
            return
        self.add(body)

    def _traceback(self, body: str) -> None:
        frame = FRAME.match(body)
        if frame:
            self.frames.append(frame_of(*frame.groups()))
        elif body.startswith(CHAINED) or body.startswith("Traceback") or not body.strip():
            return
        elif not body.startswith((" ", "\t")):
            self.add(body, tuple(self.frames))
            self.frames = None

    def rows(self) -> list:
        return sorted(self.found.values(), key=lambda row: (-row["count"], row["signature"]))


def log_part(state_dir: Path, since: float) -> dict:
    """The errors and slow disk operations of bridge.log in the window; a file that cannot be read is named in
    ``unread`` and the others are read all the same."""
    errors = LogErrors(since)
    files, unread = log_files(state_dir, since)
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for raw in handle:
                    errors.line(raw)
        except OSError as exc:
            unread.append(f"{path.name}（{type(exc).__name__}）")
        errors.frames = None  # A traceback a file ends in does not go on in the next.
    rows = errors.rows()
    return {"files": [path.name for path in files], "unread": unread, "lines": errors.lines, "distinct": len(rows),
            "count": sum(row["count"] for row in rows), "errors": rows[:ERRORS_SHOWN],
            "more": max(0, len(rows) - ERRORS_SHOWN),
            "slow_io": {"count": sum(errors.slow.values()),
                        "by_op": {op: {"count": n, "max_s": errors.slowest[op]} for op, n in errors.slow.most_common()}}}


# -- auto-release, memory watchdog, repositories -----------------------------------------------------------------------

RUN_DIR = re.compile(r"\d{8}-\d{6}-.*autorelease\Z")
EXIT = re.compile(r"^exit=(-?\d+)$", re.M)
ROLLED_BACK = (0, 4)  # The rollback's exit codes that say the Bridge is back: 0, and 4 (its web page was not undone).


def _exit_code(log: Path) -> int | None:
    """The exit code a rollback.log says: dev/auto_release.py writes ``$ <command>``, then ``exit=<code>``, then the
    command's output; a log of another writer may say it at its end. None when it says none (not there yet)."""
    with open(log, "rb") as handle:
        head = EXIT.search(handle.read(END_BYTES).decode("utf-8", "replace"))
        if head:
            return int(head.group(1))
        handle.seek(max(0, handle.seek(0, os.SEEK_END) - END_BYTES))
        tail = EXIT.findall(handle.read().decode("utf-8", "replace"))
    return int(tail[-1]) if tail else None


def _rollback_logs(home: Path, since: float, reads: Reads) -> tuple:
    """(the rollbacks of the automatic release in the window: each ``deploy-runs/*-autorelease`` run whose rollback.log
    changed then, however long ago the run began, ``ok`` by its exit code (None: not there yet); what kept deploy-runs/
    from being listed, '' when nothing did)."""
    folder = home / "deploy-runs"
    try:
        names = [name for name in os.listdir(folder) if RUN_DIR.match(name)]
    except FileNotFoundError:
        return [], ""
    except OSError as exc:
        return [], f"deploy-runs 列不出（{type(exc).__name__}），回滚可能看漏"

    def one(name):
        log = folder / name / "rollback.log"
        try:
            at = log.stat().st_mtime
        except FileNotFoundError:
            return None
        if at < since:
            return None
        try:
            code = _exit_code(log)
        except OSError:
            code = None  # Changed in the window and unreadable: a rollback all the same, its end not known.
        return {"at": at, "run": name[:15], "ok": code in ROLLED_BACK if code is not None else None,
                "source": "rollback.log"}
    return reads.run(names, one), ""


def _marked_rollback(folder: Path, since: float) -> list:
    """The rollback ``auto-release/rollback.json`` says (``{at, run, from, to}``, written before it runs) when it is in
    the window; one with no time (``at`` None) when the file is there and cannot be read or has no time in it."""
    path = folder / "rollback.json"
    if not there(path):
        return []
    data = read_json(path)
    at = epoch(data.get("at")) if data else None
    if at is None:
        return [{"at": None, "source": "rollback.json", "ok": None,
                 "why": "rollback.json 读不出或没写时间，按回滚过算"}]
    return [{"at": at, "source": "rollback.json", "ok": None, "from": kept(data.get("from"), NAME),
             "to": kept(data.get("to"), NAME)}] if at >= since else []


def _stepped_rollback(current: dict, since: float) -> list:
    """The ``rollback`` step of the round in current.json when it is in the window (by its end, its start, else the
    round's), ``ok`` False when it failed; one with no time when nothing in it says when."""
    rows = []
    for step in current.get("steps") or ():
        if not isinstance(step, dict) or step.get("key") != "rollback":
            continue
        times = (step.get("ended_at"), step.get("started_at"), current.get("ended_at"), current.get("updated_at"),
                 current.get("started_at"))
        at = next((moment for moment in map(epoch, times) if moment is not None), None)
        if at is None:
            rows.append({"at": None, "source": "current.json", "ok": None,
                         "why": "current.json 里有回滚步骤但没写时间，按回滚过算"})
        elif at >= since:
            rows.append({"at": at, "source": "current.json", "ok": False if step.get("state") == "failed" else None})
    return rows


def auto_release_part(home: Path, since: float, reads: Reads | None = None) -> dict:
    """What the automatic release did in the window; ``problem`` says what kept a folder of it from being looked at."""
    folder = home / "auto-release"
    absent = {"present": False, "paused": False, "paused_reason": "", "paused_at": "", "rollbacks": [],
              "last_round": None, "unread": 0, "problem": ""}
    try:
        if not folder.is_dir():
            return absent
    except OSError as exc:  # Its stat refused: there or not, nothing in it can be read.
        return {**absent, "problem": f"auto-release 目录看不了（{type(exc).__name__}），回滚可能看漏"}
    reads = reads or Reads(READ_SECONDS)
    paused = there(folder / "paused.json")  # dev/auto_release.py: paused while the file is there, whatever it says.
    marker = read_json(folder / "paused.json") if paused else None
    current = read_json(folder / "current.json") or {}
    logs, problem = _rollback_logs(home, since, reads)
    marked = [row for row in _marked_rollback(folder, since)  # The same rollback as a log's that ended after it.
              if row["at"] is None or not any(row["at"] - 60 <= log["at"] <= row["at"] + 6 * 3600 for log in logs)]
    rollbacks = logs + marked
    if not rollbacks:  # The round under way rolled back; its run's log is not there (yet).
        rollbacks = _stepped_rollback(current, since)
    rollbacks.sort(key=lambda row: row["at"] or 0)
    result = current.get("result") if isinstance(current.get("result"), dict) else {}
    updated = epoch(current.get("updated_at"))
    last = {"state": kept(current.get("state"), WORD, "other"), "step": kept(current.get("step"), STEP, "other"),
            "ok": result.get("ok") if isinstance(result.get("ok"), bool) else None,
            "reason": clean(result.get("reason"), SAMPLE_CHARS), "at": local_iso(updated) if updated else ""}
    paused_at = epoch(marker.get("at")) if marker else None
    return {"present": True, "paused": paused,
            "paused_reason": (clean(marker.get("reason") or "没写原因", SAMPLE_CHARS) if marker else
                              "paused.json 读不出，按暂停算") if paused else "",
            "paused_at": local_iso(paused_at) if paused_at else "",
            "rollbacks": [{**row, "at": local_iso(row["at"]) if row["at"] is not None else ""} for row in rollbacks],
            "last_round": last if current else None, "unread": reads.unread + reads.failed, "problem": problem}


GUARD_FILES = ("events.1.jsonl", "events.jsonl")  # The watchdog starts a new events.jsonl at 16 MiB: the older first.
KILLED = ("killed", "kill_pending")  # A kill's results that took (not_enabled, exited_before_kill… did not).


def memory_guard_part(home: Path, since: float) -> dict:
    """The memory watchdog's events in the window by kind, rule and result; ``kills`` the processes it did kill (a
    group kill's ``killed`` of them). Scans host-local and legacy directories deduplicated by ``(st_dev, st_ino)``."""
    legacy_folder = home / "bridge-services" / "memory-guard"
    try:
        local_folder = local_paths.service_logs_dir(home, probe_write=False) / "memory-guard"
    except OSError:
        local_folder = legacy_folder
    folders = [local_folder] if local_folder == legacy_folder else [local_folder, legacy_folder]
    groups, bad, present, unread = {}, 0, False, []
    seen_inodes: set[tuple[int, int]] = set()
    for folder in folders:
        for name in GUARD_FILES:
            target = folder / name
            try:
                st = target.stat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                present = True
                unread.append(f"{name}（{type(exc).__name__}）")
                continue
            identity = (st.st_dev, st.st_ino)
            if identity in seen_inodes:
                continue
            seen_inodes.add(identity)
            if st.st_mtime < since:
                present = True
                continue
            try:
                handle = open(target, encoding="utf-8", errors="replace")
            except FileNotFoundError:
                continue
            except OSError as exc:
                present = True
                unread.append(f"{name}（{type(exc).__name__}）")
                continue
            present = True
            with handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        bad += 1
                        continue
                    at = epoch(event.get("time")) if isinstance(event, dict) else None
                    if at is None:
                        bad += 1
                        continue
                    if at < since:
                        continue
                    kind, rule = kept(event.get("kind"), WORD, "other"), kept(event.get("rule"), WORD, "other")
                    result = kept(event.get("result"), WORD, "other")
                    group = groups.setdefault((kind, rule, result), {"kind": kind, "rule": rule, "result": result,
                                                                     "count": 0, "kills": 0, "max_rss_mib": 0,
                                                                     "comms": Counter(), "last": ""})
                    group["count"] += 1
                    if kind == "kill" and result in KILLED:
                        group["kills"] += max(1, int(as_number(event.get("killed"))))
                    group["max_rss_mib"] = max(group["max_rss_mib"], int(as_number(event.get("rss_mib"))))
                    if event.get("comm"):
                        group["comms"][kept(event.get("comm"), NAME)] += 1
                    group["last"] = local_iso(at)
    rows = sorted(groups.values(), key=lambda group: -group["count"])
    for group in rows:
        group["comms"] = [name for name, _ in group["comms"].most_common(3)]
    return {"present": present, "events": sum(group["count"] for group in rows), "by_rule": rows,
            "kills": sum(group["kills"] for group in rows), "bad_lines": bad, "unread": unread}


# The batch landing's and the extension's pin of the core it runs with (scripts/land.py, the install's pin after a
# landing): no change of anyone's.
AUTOMATION = ("Test map rebuilt", "Pin core ")
# A commit's subject that says it mends something; any other is a feature. By its words alone: a rough split.
MENDS = re.compile(r"修复|修好|修掉|修正|急修|小修|回退|回滚|兜底|漏|崩|报错|出错|误判|卡住|" + _terms(
    r"fix\w*", r"bugs?", r"revert\w*", "hotfix"), re.I)


def repo_part(repo: Path, since: float) -> dict:
    name = kept(Path(repo).name, NAME, "repo")
    try:
        done = subprocess.run(["git", "-C", str(repo), "log", f"--since=@{int(since)}", "--no-merges",
                               "--format=%h%x1f%ct%x1f%s", "HEAD"], capture_output=True, text=True, timeout=GIT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"name": name, "error": type(exc).__name__, "commits": 0, "items": [], "more": 0}
    if done.returncode != 0:
        return {"name": name, "error": clean(done.stderr, 120), "commits": 0, "items": [], "more": 0}
    rows = [line.split("\x1f", 2) for line in done.stdout.splitlines() if line.count("\x1f") == 2]
    rows = [(commit, at, subject) for commit, at, subject in rows
            if COMMIT.fullmatch(commit) and not subject.startswith(AUTOMATION)]
    items = [{"commit": commit, "at": local_iso(as_number(at)), "subject": clean(subject, 100),
              "kind": "bug" if MENDS.search(subject) else "feature"} for commit, at, subject in rows[:COMMITS_SHOWN]]
    return {"name": name, "commits": len(rows), "items": items, "more": max(0, len(rows) - COMMITS_SHOWN)}


# -- the scan ----------------------------------------------------------------------------------------------------------

def scan(places: Places, hours: float = HOURS, now: float | None = None, read_seconds: float = READ_SECONDS) -> dict:
    """The health report of ``places`` for the ``hours`` before ``now``: what each part found, cleaned, JSON-ready."""
    now = time.time() if now is None else now
    since = now - hours * 3600
    state_dir = Path(places.state_dir)
    took = {}

    started = time.monotonic()
    reads = Reads(read_seconds)
    index = jobs_index(state_dir)  # In DB mode the turns table in the index's shape.
    jobs, how, notes = read_jobs(state_dir / "jobs", since, reads, index)
    took["jobs"] = round((time.monotonic() - started) * 1000)
    if reads.unread:
        notes.append(f"{reads.unread} 份任务记录在 {read_seconds:.0f} 秒内没读完，计数偏少")
    if reads.failed:
        notes.append(f"{reads.failed} 份任务记录读的时候出错（{reads.error}），没算进来")

    started = time.monotonic()
    log = log_part(state_dir, since)
    took["log"] = round((time.monotonic() - started) * 1000)
    notes += [f"bridge.log 没读全：{'、'.join(log['unread'])}"] if log["unread"] else []

    report = {"version": VERSION, "generated_at": local_iso(now),
              "window": {"since": local_iso(since), "until": local_iso(now), "hours": hours},
              "jobs": {**jobs_part(jobs), "found_by": how, "unread": reads.unread, "failed": reads.failed},
              "log": log, "checks": checks_part(jobs)}
    home = Path(places.data_home) if places.data_home else None
    started = time.monotonic()
    if home is None:
        notes.append("没给数据根：自动上线、内存看门狗没看")
        report["auto_release"] = {"present": False, "paused": False, "paused_reason": "", "paused_at": "",
                                  "rollbacks": [], "last_round": None, "unread": 0, "problem": ""}
        report["memory_guard"] = {"present": False, "events": 0, "by_rule": [], "kills": 0, "bad_lines": 0,
                                  "unread": []}
    else:
        report["auto_release"] = auto_release_part(home, since, Reads(read_seconds))
        report["memory_guard"] = memory_guard_part(home, since)
        if report["auto_release"]["unread"]:
            notes.append(f"{report['auto_release']['unread']} 个自动上线目录没读出来，回滚可能看漏")
        if report["auto_release"]["problem"]:
            notes.append(report["auto_release"]["problem"])
        if report["memory_guard"]["bad_lines"]:
            notes.append(f"内存看门狗记录有 {report['memory_guard']['bad_lines']} 行读不出")
        if report["memory_guard"]["unread"]:
            notes.append(f"内存看门狗记录没读全：{'、'.join(report['memory_guard']['unread'])}")
    took["data_home"] = round((time.monotonic() - started) * 1000)
    started = time.monotonic()
    report["repos"] = [repo_part(Path(repo), since) for repo in places.repos]
    took["repos"] = round((time.monotonic() - started) * 1000)
    started = time.monotonic()
    report["attention"] = attention_scan.part(state_dir, now, reads, index)
    took["attention"] = round((time.monotonic() - started) * 1000)
    notes += [f"人参与率：{note}" for note in report["attention"]["notes"]]
    if places.project_id:
        started = time.monotonic()
        report["self_drive"] = self_drive.part(state_dir, places.project_id, now, Reads(read_seconds), index)
        took["self_drive"] = round((time.monotonic() - started) * 1000)
        notes += [f"自驱账：{note}" for note in report["self_drive"]["notes"]]
        started = time.monotonic()
        report["repeats"] = repeat_scan.part(state_dir, places.project_id, home, places.repos, now, Reads(read_seconds))
        took["repeats"] = round((time.monotonic() - started) * 1000)
        notes += [f"返工与重跑：{note}" for note in report["repeats"]["notes"]]
    report["took_ms"] = took
    report["notes"] = notes
    return report


# -- settings, cooldown, bugs and the briefing -------------------------------------------------------------------------

def load_settings(state_dir: Path) -> tuple:
    """(SETTINGS' values ``daily-briefings/config.json`` sets, each a whole number in its range, else its default;
    what was wrong in it, in words)."""
    values = {name: default for name, (default, _, _) in SETTINGS.items()}
    path = Path(state_dir) / BRIEFINGS / CONFIG
    if not there(path):
        return values, []
    data = read_json(path)
    if data is None:
        return values, [f"{CONFIG} 读不出，用默认设置"]
    notes = []
    for name, (default, low, high) in SETTINGS.items():
        value = data.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            notes.append(f"{CONFIG} 的 {name} 要是 {low} 到 {high} 的整数，用默认值 {default}")
            value = default
        values[name] = value
    return values, notes


@dataclass(frozen=True)
class Cooled:
    """One item of cooldown.json: a proposal the owner skipped or approved, not proposed again until ``expires_at``."""
    key: str
    title: str
    status: str
    updated_at: float
    expires_at: float
    briefing_id: str


@dataclass(frozen=True)
class Ledger:
    """cooldown.json as read: its ``Cooled`` items and whether it could be read (``loaded``: one that is there and
    cannot be read is not taken as empty, and nothing is fixed without asking while it is so)."""
    items: tuple = ()
    loaded: bool = True
    notes: tuple = ()


def load_cooldown(path: Path, days: int = COOLDOWN_DAYS) -> Ledger:
    """The ``Ledger`` of a cooldown.json: ``{"version": 1, "items": {"<key>": {title, status: skipped|approved,
    updated_at, expires_at, briefing_id}}}``, its times ISO text (China time when they name no offset); an item without
    ``expires_at`` cools ``days`` days. An item of another shape is left out and counted in the notes."""
    if not there(path):
        return Ledger()
    data = read_json(path)
    if data is None:
        return Ledger(loaded=False, notes=(f"{COOLDOWN} 读不出",))
    if data.get("version") != 1 or not isinstance(data.get("items"), dict):
        return Ledger(loaded=False, notes=(f"{COOLDOWN} 不是第 1 版的格式",))
    items, wrong = [], 0
    for key, raw in data["items"].items():
        raw = raw if isinstance(raw, dict) else {}
        updated = epoch(raw["updated_at"]) if isinstance(raw.get("updated_at"), str) else None
        expires = epoch(raw["expires_at"]) if isinstance(raw.get("expires_at"), str) else None
        if (not KEY.fullmatch(key) or raw.get("status") not in COOLED or updated is None
                or ("expires_at" in raw and expires is None)):
            wrong += 1
            continue
        items.append(Cooled(key=key, title=raw["title"] if isinstance(raw.get("title"), str) else "",
                            status=raw["status"], updated_at=updated,
                            expires_at=expires if expires is not None else updated + days * 86400,
                            briefing_id=kept(raw.get("briefing_id"), NAME)))
    return Ledger(items=tuple(items), notes=(f"{COOLDOWN} 有 {wrong} 条格式不对，没算进冷却",) if wrong else ())


def cooling(cooldown, key: str, title: str, now: float) -> Cooled | None:
    """The unexpired item of ``cooldown`` that is this proposal: the same key, or a title with the same ``fingerprint``."""
    wanted = fingerprint(title)
    for item in cooldown:
        if now < item.expires_at and (item.key == key or (wanted and fingerprint(item.title) == wanted)):
            return item
    return None


def no_go(*texts: str) -> str:
    """The NO_GO area ``texts`` touch (权限, 删除, 对外发消息, 页面布局); '' for none."""
    joined = " ".join(texts)
    return next((area for area, words in NO_GO if words.search(joined)), "")


def circuit_breaker(report: dict) -> dict:
    """``{paused, reasons}``: the automatic release paused, or rolled back in the window, stops fixing without asking."""
    auto = report["auto_release"]
    reasons = [clip(f"自动上线暂停中：{auto['paused_reason']}", NOTE_CHARS)] if auto["paused"] else []
    for row in auto["rollbacks"]:
        reasons.append(row.get("why") or f"{row['at'][11:16]} 自动上线回滚过一次" + (
            "（回滚也没成功）" if row["ok"] is False else ""))
    return {"paused": bool(reasons), "reasons": reasons}


def bug_candidates(report: dict) -> list:
    """The bugs the report points at, each ``{key, title, source, count, hard, signature, evidence, stack}``:
    bridge.log's error signatures (a library's, which Covey cannot fix, folded into one), turns that went wrong for a
    reason of Covey's own (an external one is health, not a bug), the memory watchdog's kills and slow stages; those with
    ``hard`` first, then by count. ``hard``: the evidence names Covey's own code (a traceback through it, a line naming
    one of its modules or one of its rules about to be broken, an INTERNAL_CODES failure)."""
    bugs = []
    rows = report["log"]["errors"]
    for row in rows:
        if row["library"] and not row["own_code"]:
            continue
        bugs.append({"key": row["key"], "title": clip(f"bridge.log 报错：{row['signature']}", TITLE_CHARS),
                     "source": "bridge.log", "count": row["count"], "hard": row["own_code"],
                     "signature": row["signature"], "evidence": row["sample"], "stack": row["stack"]})
    library = [row for row in rows if row["library"] and not row["own_code"]]
    if library:  # Covey cannot fix a library's reconnects: one line of them all, for the health of the day.
        names = sorted({(row["stack"][-1] if row["stack"] else row["signature"]).split(" ", 1)[0] for row in library})
        count = sum(row["count"] for row in library)
        bugs.append({"key": "log-library", "title": f"第三方库报错 {count} 次", "source": "bridge.log", "count": count,
                     "hard": False, "signature": "", "evidence": clip("、".join(names), SAMPLE_CHARS), "stack": []})
    jobs = report["jobs"]
    for code, count in jobs["by_code"].items():
        if code in EXTERNAL_CODES:
            continue
        why = clip(CODE_WORDS.get(code, code), 30)  # docs/glossary.md: a turn that did not succeed 停住了.
        bugs.append({"key": f"job-{code}", "title": f"{count} 轮停住了（{why}）", "source": "jobs", "count": count,
                     "hard": code in INTERNAL_CODES, "signature": code, "evidence": "、".join(
                         f"#{item['job_id']}" for item in jobs["items"] if item["code"] == code), "stack": []})
    guard = report["memory_guard"]
    if guard["kills"]:
        rules = "、".join(sorted({row["rule"] for row in guard["by_rule"] if row["kills"]}))
        bugs.append({"key": "memory-guard-kill", "title": clip(f"内存看门狗杀了 {guard['kills']} 次进程（{rules}）",
                                                               TITLE_CHARS),
                     "source": "memory-guard", "count": guard["kills"], "hard": False, "signature": "",
                     "evidence": rules, "stack": []})
    for stage, count in jobs["slow"]["by_stage"].items():
        limit, words = SLOW[stage]
        shown = [f"#{item['job_id']}" for item in jobs["slow"]["items"] if stage in item["stages"]]
        bugs.append({"key": f"slow-{stage}", "title": f"{words}慢：{count} 轮超过 {limit // 1000} 秒", "source": "jobs",
                     "count": count, "hard": False, "signature": "", "evidence": "、".join(shown), "stack": []})
    return sorted(bugs, key=lambda bug: (not bug["hard"], -bug["count"]))


def plan_auto_fix(bugs: list, breaker: dict, fixed_today: int = 0, per_day: int = AUTO_FIX_PER_DAY,
                  ledger_loaded: bool = True) -> list:
    """``bugs`` each with ``auto_fix``, ``why_not`` and ``status`` (AUTO_FIX_STATUS or ''), those to fix first: a hard
    bug outside NO_GO (read on its title, whole signature and stack, not its sample: a field's name in it says nothing),
    in order, until ``per_day`` less what was fixed today; none while the circuit breaker is open or the cooldown
    ledger cannot be read."""
    left = max(0, per_day - fixed_today)
    planned = []
    for bug in bugs:
        area = no_go(bug["title"], bug.get("signature", ""), " ".join(bug.get("stack", ())))  # A bug from elsewhere.
        why = ("上线熔断中，自动修暂停" if breaker["paused"] else
               "冷却记录读不出，今天不自动修" if not ledger_loaded else
               "证据没指到 Covey 自己的代码" if not bug["hard"] else
               f"涉及{area}，交给你定" if area else
               f"今天自动修已满 {per_day} 个" if left <= 0 else "")
        if not why:
            left -= 1
        planned.append({**bug, "auto_fix": not why, "why_not": why, "status": "" if why else AUTO_FIX_STATUS})
    return sorted(planned, key=lambda bug: not bug["auto_fix"])


def launches(report: dict) -> list:
    """What went live in the window, newest first: each repository's commits as ``{kind: bug|feature, title, ref}``
    (``ref`` ``<repository>@<commit>``, ``title`` never blank: the card refuses one); a commit landed on main is live
    (an install deploys it)."""
    rows = [(item["at"], {"kind": item["kind"],
                          "title": clip(item["subject"].strip() or f"提交 {item['commit']} 没写说明", TITLE_CHARS),
                          "ref": f"{repo['name']}@{item['commit']}"})
            for repo in report["repos"] for item in repo["items"]]
    return [row for _, row in sorted(rows, key=lambda pair: pair[0], reverse=True)]


def previous_outcomes(previous: dict | None, cooldown, now: float) -> list:
    """What became of the previous briefing's proposals: each ``{kind: feature|bug, key, title, status}``, the status
    the owner's pick in cooldown.json (approved, skipped) or ``pending``."""
    out = []
    for kind, part in (("feature", "today_features"), ("bug", "today_bugs")):
        rows = previous.get(part) if isinstance(previous, dict) else None
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, dict) or not isinstance(row.get("key"), str) or not KEY.fullmatch(row["key"]):
                continue
            title = clean(row.get("title") if isinstance(row.get("title"), str) else "", TITLE_CHARS)
            item = cooling(cooldown, row["key"], title, now)
            out.append({"kind": kind, "key": row["key"], "title": title,
                        "status": item.status if item is not None else "pending"})
    return out


def briefing(report: dict, ledger: Ledger = Ledger(), previous: dict | None = None, now: float | None = None,
             fixed_today: int = 0, settings: dict | None = None,
             fleet: attention_briefing.Fleet = attention_briefing.Fleet(), past: dict | None = None,
             patrol: dict | None = None) -> dict:
    """The daily briefing of ``report``: ``date``; ``circuit_breaker``; ``yesterday`` (``launches``); ``today_bugs``
    (``bug_candidates`` less those cooling, planned by ``plan_auto_fix`` with config.json's ``max_bugs_per_day``: the
    first BUGS_SHOWN, and any to fix without asking, ``today_bugs_more`` the rest); ``today_features`` (the first
    人参与率 proposal and the first UI 巡检 candidate not cooling, if any: the step that drafts the others adds them);
    ``attention_candidates`` and ``ui_candidates`` (the other proposals and candidates not cooling, for that step to
    pick from; a UI candidate with a 人参与率 proposal's key is left out and said); ``attention`` (人参与率 of this
    machine and of ``fleet``, the other machines, core/attention_briefing.py ``as_json``); ``self_drive`` (Covey 自驱账
    of the report's, ``drive_section``); ``repeats`` (返工与重跑, as core/repeat_scan.py ``part`` found it); ``ui_patrol`` (``patrol``, the day's UI 巡检 as ``ui_patrol`` read it: its
    section, what the briefing says of it first in its notes, UI_NOTES of them at most with how many more there were);
    ``fleet_note`` (other machines: empty on one); ``previous_outcomes``, the approved 人参与率 proposals with their
    ``review`` (``past``: the briefings of the days they were approved on, ``approval_briefings``); ``cooled`` (the bugs
    and proposals left out for their cooldown); ``cooldown`` (whether the ledger was read: when it was not, no proposal
    goes into ``today_features``); ``settings`` and the report itself (``health``). A report without a usable
    ``attention`` part makes no 人参与率 proposal and no ``attention``, and says why in its notes."""
    now = time.time() if now is None else now
    settings = settings or {name: default for name, (default, _, _) in SETTINGS.items()}
    breaker = circuit_breaker(report)
    fresh, cooled = [], []
    for bug in bug_candidates(report):
        item = cooling(ledger.items, bug["key"], bug["title"], now)
        if item is None:
            fresh.append(bug)
        else:
            cooled.append({"key": bug["key"], "title": bug["title"], "status": item.status,
                           "until": local_iso(item.expires_at)})
    planned = plan_auto_fix(fresh, breaker, fixed_today, settings["max_bugs_per_day"], ledger.loaded)
    shown = planned[:max(BUGS_SHOWN, sum(bug["auto_fix"] for bug in planned))]
    went_live = launches(report)
    out = {"version": VERSION, "date": day_of(now), "circuit_breaker": breaker,
           "yesterday": went_live[:COMMITS_SHOWN], "yesterday_more": max(0, len(went_live) - COMMITS_SHOWN),
           "today_bugs": shown, "today_bugs_more": len(planned) - len(shown), "today_features": [],
           "attention_candidates": [], "ui_candidates": [], "fleet_note": "",
           "previous_outcomes": previous_outcomes(previous, ledger.items, now), "cooled": cooled,
           "cooldown": {"loaded": ledger.loaded, "items": len(ledger.items), "notes": list(ledger.notes)},
           "settings": settings, "health": report}
    if report.get("self_drive", {}).get("project_known"):
        out["self_drive"] = drive_section(report["self_drive"])
    if "repeats" in report:
        out["repeats"] = report["repeats"]

    def not_cooling(rows):
        fresh = []
        for row in rows:
            item = cooling(ledger.items, row["key"], row["title"], now)
            if item is None:
                fresh.append(row)
            else:
                cooled.append({"key": row["key"], "title": row["title"], "status": item.status,
                               "until": local_iso(item.expires_at)})
        return fresh

    # Without the ledger nothing tells what cools: as no bug is fixed without asking then, none goes onto the card.
    placed = 1 if ledger.loaded else 0
    found = None
    if "attention" in report:  # Not in a report of an older scan, or one put together by hand.
        try:
            found = attention_briefing.summary(report["attention"], fleet)
        except attention_briefing.Bad as exc:
            report["notes"].append(f"人参与率的计数格式不对（{exc}），日报没带这一段，也没出提案")
    offered = not_cooling(attention_briefing.proposals(found)) if found is not None else []
    if found is not None:
        out["attention_candidates"] = offered[placed:]
        out["previous_outcomes"] = attention_briefing.reviewed(out["previous_outcomes"], ledger.items, past or {},
                                                               found, now)
        out["attention"] = attention_briefing.as_json(found)
        if not ledger.loaded and offered:
            out["attention"]["notes"].append("冷却记录读不出，今天的提案都留在候选里，没放上日报")
    ui_offered = []
    if patrol is not None:
        taken = {row["key"] for row in offered}
        clash = sum(row["key"] in taken for row in patrol["candidates"])
        ui_offered = not_cooling([row for row in patrol["candidates"] if row["key"] not in taken])
        said = (["冷却记录读不出，今天的 UI 候选都留在候选里，没放上日报"] if not ledger.loaded and ui_offered else []) + (
            [f"有 {clash} 个候选和人参与率的提案同名，没用上"] if clash else [])
        out["ui_patrol"] = {**patrol["section"], "notes": capped([*said, *patrol["section"]["notes"]], UI_NOTES)}
    out["today_features"] = offered[:placed] + ui_offered[:placed]
    out["ui_candidates"] = ui_offered[placed:]
    return out


def capped(notes: list, limit: int) -> list:
    """``notes`` when they are ``limit`` at most; else the first ``limit`` - 1 and how many more were left out."""
    return notes if len(notes) <= limit else [*notes[:limit - 1], f"另有 {len(notes) - limit + 1} 条说明没列出"]


def drive_section(part: dict) -> dict:
    """What the 日报 carries of a ``self_drive`` part (core/self_drive.py ``part``): each window's counts without its
    dates, and the notes."""
    return {**{name: {key: value for key, value in part["windows"][name].items() if key not in ("from", "to")}
               for name in self_drive.WINDOWS}, "notes": [clean(note, NOTE_CHARS) for note in part["notes"]]}


def project_of(state_dir: Path) -> str:
    """config.json's ``project_id`` when it has a project id's shape (core/projects.py ID_RE), '' else: the project
    whose 自驱账 the scan counts."""
    data = read_json(Path(state_dir) / BRIEFINGS / CONFIG) or {}
    value = data.get("project_id")
    return value if isinstance(value, str) and PROJECT.fullmatch(value) else ""


def ui_patrol(state_dir: Path, date: str) -> tuple:
    """(the UI 巡检 of ``date`` as the briefing takes it, what was wrong with it, in words), read once here from
    ``ui-patrol/<date>.json`` under BRIEFINGS (scripts/daily_ui_patrol.py ``report``): ``{"section": …, "candidates":
    [{key, title, why}]}``, ``section`` what the 日报's ``ui_patrol`` says (core/daily_briefing.py): ``date``, ``at``
    (HH:MM), ``checked``, ``pages``, ``sizes``, ``hard_total``, ``hard`` (the first UI_SHOWN, ``{key, title}``),
    ``candidates`` (how many), ``shots`` (the screenshots' folder when the file names it and it is there) and ``notes``
    (all of them: ``briefing`` cuts them to UI_NOTES); every text cleaned (``clean``) and cut, a key of KEY's shape only
    and once, an item of another shape or a key again left out and counted. (None, []) when there is no ``ui-patrol``
    folder (no UI 巡检 here); (None, [why]) when the day's file is missing, unreadable or of another version or date."""
    folder = Path(state_dir) / BRIEFINGS / UI_PATROL
    if not there(folder):
        return None, []
    name = f"{UI_PATROL}/{BRIEFING_NAME.format(date=date)}"
    data = read_json(folder / BRIEFING_NAME.format(date=date))
    if data is None:
        return None, [f"今天没有 UI 巡检结果（{name} 没有或读不出）"]
    if data.get("version") != 1 or data.get("date") != date:
        return None, [f"{name} 不是第 1 版或日期不对，没用上"]
    wrong = 0

    def count(value):
        return value if type(value) is int and value >= 0 else 0

    def rows(key, fields):
        nonlocal wrong
        kept_rows, keys = [], set()
        for row in data.get(key) if isinstance(data.get(key), list) else ():
            if (not isinstance(row, dict) or not isinstance(row.get("key"), str) or not KEY.fullmatch(row["key"])
                    or not isinstance(row.get("title"), str) or not row["title"].strip() or row["key"] in keys):
                wrong += 1
                continue
            keys.add(row["key"])
            kept_rows.append({"key": row["key"], "title": clean(row["title"], TITLE_CHARS),
                              **{field: clean(row.get(field) if isinstance(row.get(field), str) else "", NOTE_CHARS)
                                 for field in fields}})
        return kept_rows
    hard, candidates = rows("hard", ()), rows("candidates", ("why",))
    matrix = data.get("matrix") if isinstance(data.get("matrix"), dict) else {}
    sizes = [size for size in matrix.get("sizes", ()) if isinstance(size, str) and SIZE.fullmatch(size)]
    scenes = matrix.get("scenes") if isinstance(matrix.get("scenes"), list) else []
    at = epoch(data["generated_at"]) if isinstance(data.get("generated_at"), str) else None
    notes = [clean(note, NOTE_CHARS) for note in data.get("notes", ()) if isinstance(note, str) and note.strip()]
    notes += [f"有 {wrong} 条格式不对或重复，没算进来"] if wrong else []
    shots = f"{UI_PATROL}/{date}"
    section = {"date": date, "at": dt.datetime.fromtimestamp(at, ZONE).strftime("%H:%M") if at is not None else "",
               "checked": count(data.get("checked")), "pages": len(scenes), "sizes": sizes[:UI_SIZES],
               "hard_total": len(hard), "hard": hard[:UI_SHOWN], "candidates": len(candidates),
               "shots": shots if data.get("shots") == shots and there(folder / date) else "", "notes": notes}
    return {"section": section, "candidates": candidates[:UI_CANDIDATES]}, []


def approval_briefings(state_dir: Path, ledger: Ledger, now: float) -> dict:
    """The briefings (BRIEFING_NAME under BRIEFINGS) of the days the approved 人参与率 proposals still looked back on
    were approved on (core/attention_briefing.py ``under_review``), by date; a day without one is left out."""
    days = {day.isoformat() for _, day in attention_briefing.under_review(ledger.items, now)}
    found = {day: read_json(Path(state_dir) / BRIEFINGS / BRIEFING_NAME.format(date=day)) for day in sorted(days)}
    return {day: data for day, data in found.items() if data is not None}


def previous_briefing(state_dir: Path, now: float) -> dict | None:
    """The briefing of the day before ``now`` (BRIEFING_NAME under BRIEFINGS), None when there is none."""
    return read_json(Path(state_dir) / BRIEFINGS / BRIEFING_NAME.format(date=day_of(now - 86400)))
