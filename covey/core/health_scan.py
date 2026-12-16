"""每日健康巡检: what went wrong on a machine in the last hours, read only and without a model or the network, cleaned of
anything private (``redact``, ``kept``) before it is kept, and the daily briefing (日报) built from it with its proposal
cooldown and the guard rails of a hard bug fixed without asking.

What ``scan`` reads, each part on its own (a part that cannot be read says so in ``notes`` and the others go on):

- ``jobs``: the job records changed in the window, found by jobs/.index's ``updated_at`` and the journal written since
  it (core/store.py), or by each file's mtime when those cannot be used. Only their metadata is kept (``job_of``): its
  status, why it did not succeed (core/failure.py ``failure_code``), Harness, model, the stages' latency and 实查's
  counts; the owner's words and the reply are never kept.
- ``log``: bridge.log and its rotated files changed in the window: error lines and tracebacks, each made one signature
  (numbers, ids, paths and quoted words out) and counted, with a cleaned sample and the traceback's last frames; and the
  slow disk operations core/storage_watch.py logged.
- ``checks``: 实查 (the ``fact_check`` of the job records, core/fact_check.py); 本机高危命令拦截 (core/danger_guard.py)
  keeps no record of what it stopped, which the report says.
- ``auto_release``: ``<data home>/auto-release/``: ``paused.json`` (there at all: paused), ``rollback.json`` (the last
  rollback, written before it runs) and the ``rollback`` step of ``current.json``; and each ``deploy-runs/*-autorelease``
  run whose ``rollback.log`` changed in the window. A marker that is there and cannot be read counts as set.
- ``memory_guard``: ``<data home>/bridge-services/memory-guard/events.jsonl`` (and ``events.1.jsonl``, the one before it)
  in the window, by kind, rule and result, without command lines or capture paths; a kill counts when it took.
- ``repos``: ``git log`` of each repository given, in the window: short commit, time and subject.
- ``attention``: 人参与率 of the whole days before (yesterday, the last seven and the seven before them), whatever the
  window: core/attention_scan.py, under its own time limit; its notes are the report's too.

Times are China time (core/quiet_hours.py ``ZONE``), the briefing's date too. The briefing (``briefing``) and
``<state>/daily-briefings/`` (``config.json``, ``cooldown.json``, a briefing a day) are shared with the card that shows
the briefing and takes the owner's picks: this module only reads them.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import hashlib
import ipaddress
import json
import math
import os
import re
import subprocess
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from covey.core import failure
from covey.core import text as core_text
from covey.core.quiet_hours import ZONE

VERSION = 1
HOURS = 24.0
BRIEFINGS = "daily-briefings"  # Under the state directory: config.json, cooldown.json and one briefing a day.
CONFIG = "config.json"
COOLDOWN = "cooldown.json"
BRIEFING_NAME = "{date}.json"
COOLDOWN_DAYS = 14  # A proposal the owner skipped or approved is not proposed again for this long.
AUTO_FIX_PER_DAY = 2  # Hard bugs fixed without asking, at most, in a day.
# What config.json may set: (default, lowest, highest). max_bugs_per_day is also how many bugs the card lists.
SETTINGS = {"max_bugs_per_day": (AUTO_FIX_PER_DAY, 0, 20), "cooldown_days": (COOLDOWN_DAYS, 1, 365)}
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")  # A proposal's key, in the briefing and in cooldown.json.
COOLED = ("skipped", "approved")  # The statuses of cooldown.json's items.
AUTO_FIX_STATUS = "待自动修"
READ_SECONDS = 60.0  # All job record reads together; a file stuck on a network disk is counted unread, not waited on.
READ_THREADS = 8  # core/store.py SCAN_THREADS: eight at a time read NFS records about three times faster than one.
GIT_SECONDS = 10
LINE_CHARS = 4096  # Of one line before it is cleaned: a longer one is cut (at a space) and says by how much.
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

def _number(value) -> float:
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
        number = _number(value)
        return number if number or value == 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = dt.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=ZONE)).timestamp()


def local_iso(seconds: float) -> str:
    """``seconds`` as an ISO time in China time (+08:00)."""
    return dt.datetime.fromtimestamp(seconds, ZONE).isoformat(timespec="seconds")


def day_of(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, ZONE).strftime("%Y-%m-%d")


# -- reading -----------------------------------------------------------------------------------------------------------

def read_json(path: Path):
    """The JSON object in ``path``; None when it is missing, not JSON or not an object."""
    try:
        data = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def there(path: Path) -> bool:
    """Whether ``path`` is there; True when that cannot be told (its stat refused): a marker that stops something is
    taken as set rather than missed."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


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
    code: str  # core/failure.py failure_code: why the turn did not succeed; '' when it did or the owner stopped it
    harness: str
    model: str
    updated_at: float
    elapsed: float
    latency: tuple  # (stage, ms) of SLOW's stages the record has
    fact: tuple | None  # 实查: (files not found, commits not known, tests said passed but not run)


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
        files, commits, tests = (fact.get(part) if isinstance(fact.get(part), dict) else {}
                                 for part in ("files", "commits", "tests"))
        counts = (len(files.get("unfound") or ()), len(commits.get("unknown") or ()),
                  bool(tests.get("claimed")) and not tests.get("ran"))
    topic = raw.get("topic_id")
    return Job(job_id=int(_number(raw.get("job_id"))),
               topic_id=topic if isinstance(topic, str) and TOPIC.fullmatch(topic) else "",
               status=kept(raw["status"], WORD, "other"), code=kept(failure.failure_code(raw), WORD, "other"),
               harness=model_name(raw.get("harness_id")), model=model_name(raw.get("model")), updated_at=updated,
               elapsed=_number(raw.get("elapsed_seconds")),
               latency=tuple((stage, _number(latency[stage])) for stage in SLOW if stage in latency),
               fact=counts)


# The fields of a job record the scan never reads: what the owner and the model wrote (tests hold job_of to it).
BODY_FIELDS = ("prompt_text", "user_text", "final_text", "polished_final_text", "asked_text", "question_text")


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


def job_names(folder: Path, since: float, reads: Reads, index: dict | None) -> tuple:
    """(the names of the job records in ``folder`` that may have changed since ``since``: by ``index`` (jobs/.index as
    read, None when it is not there or not JSON) and the journal since it, else by each file's mtime; how they were
    found: ``index``, ``mtime`` or ``none``; what kept the folder from being looked at, in words). core/attention_scan.py
    reads the same names and also the index's other entries, so the index is read once by the caller."""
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


def read_jobs(folder: Path, since: float, reads: Reads) -> tuple:
    """(the ``Job`` of each record changed since ``since``, how they were found: ``index``, ``mtime`` or ``none``, what
    kept some from being read, in words: the folder, records that are not JSON)."""
    names, how, notes = job_names(folder, since, reads, read_json(folder / ".index"))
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
    doubtful = [job for job in checked if job.fact[0] or job.fact[1] or job.fact[2]]
    return {"fact_check": {"checked": len(checked), "doubtful": len(doubtful),
                           "files_unfound": sum(job.fact[0] for job in checked),
                           "commits_unknown": sum(job.fact[1] for job in checked),
                           "tests_not_run": sum(1 for job in checked if job.fact[2]),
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
    being looked at, in words)."""
    found, problems = [], []
    try:
        names = os.listdir(state_dir)
    except OSError as exc:
        return [], [f"状态目录列不出（{type(exc).__name__}）"]
    for name in names:
        number = 0 if name == "bridge.log" else (int(name[11:]) if re.fullmatch(r"bridge\.log\.\d+", name) else None)
        if number is None:
            continue
        try:
            if os.stat(state_dir / name).st_mtime >= since:
                found.append((number, state_dir / name))
        except FileNotFoundError:  # Rotated away since it was listed.
            continue
        except OSError as exc:
            problems.append(f"{name}（{type(exc).__name__}）")
    return [path for _, path in sorted(found, key=lambda row: -row[0])], problems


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
            self.slowest[op] = max(self.slowest.get(op, 0.0), _number(slow.group(2)))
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
    group kill's ``killed`` of them)."""
    folder = home / "bridge-services" / "memory-guard"
    groups, bad, present, unread = {}, 0, False, []
    for name in GUARD_FILES:
        try:
            if (folder / name).stat().st_mtime < since:
                present = True
                continue
            handle = open(folder / name, encoding="utf-8", errors="replace")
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
                    group["kills"] += max(1, int(_number(event.get("killed"))))
                group["max_rss_mib"] = max(group["max_rss_mib"], int(_number(event.get("rss_mib"))))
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
    items = [{"commit": commit, "at": local_iso(_number(at)), "subject": clean(subject, 100),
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
    jobs, how, notes = read_jobs(state_dir / "jobs", since, reads)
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
    # Imported here: core/attention_scan.py reads with this module's readers (Reads, job_names, epoch) at its top.
    from covey.core import attention_scan

    started = time.monotonic()
    report["attention"] = attention_scan.scan(state_dir, now, read_seconds)
    took["attention"] = round((time.monotonic() - started) * 1000)
    notes += [f"人参与率：{note}" for note in report["attention"]["notes"]]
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
               "冷却账本读不出，今天不自动修" if not ledger_loaded else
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
             fixed_today: int = 0, settings: dict | None = None) -> dict:
    """The daily briefing of ``report``: ``date``; ``circuit_breaker``; ``yesterday`` (``launches``); ``today_bugs``
    (``bug_candidates`` less those cooling, planned by ``plan_auto_fix`` with config.json's ``max_bugs_per_day``: the
    first BUGS_SHOWN, and any to fix without asking, ``today_bugs_more`` the rest); ``today_features`` (empty: proposals
    are written by the step that makes them); ``fleet_note`` (other machines: empty on one); ``previous_outcomes``;
    ``cooled`` (the bugs left out for their cooldown); ``cooldown`` (whether the ledger was read); ``settings`` and the
    report itself (``health``)."""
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
    return {"version": VERSION, "date": day_of(now), "circuit_breaker": breaker,
            "yesterday": went_live[:COMMITS_SHOWN], "yesterday_more": max(0, len(went_live) - COMMITS_SHOWN),
            "today_bugs": shown, "today_bugs_more": len(planned) - len(shown), "today_features": [], "fleet_note": "",
            "previous_outcomes": previous_outcomes(previous, ledger.items, now), "cooled": cooled,
            "cooldown": {"loaded": ledger.loaded, "items": len(ledger.items), "notes": list(ledger.notes)},
            "settings": settings, "health": report}


def previous_briefing(state_dir: Path, now: float) -> dict | None:
    """The briefing of the day before ``now`` (BRIEFING_NAME under BRIEFINGS), None when there is none."""
    return read_json(Path(state_dir) / BRIEFINGS / BRIEFING_NAME.format(date=day_of(now - 86400)))
