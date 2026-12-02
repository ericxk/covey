"""What agy's failures mean in Covey's failure codes (``error_code``, ``outcome``), and what a failed turn says of
them: its title's words, agy's own words and a spent quota's reset (``failed_turn``)."""
from __future__ import annotations

import dataclasses
import re

from covey.backends.agy import accounts
from covey.core.failure import said_of
from covey.core.process import device_of
from covey.core.quota_hold import clock
from covey.core.result import MAX_REPLY_BYTES
from covey.core.text import redact

STDERR_LINES = 40
# What agy's error says when the turn failed for the account, not the task (its own words, matched loosely).
AUTH_RE = re.compile(r"authenticat|sign(ed)? ?in|log(ged)? ?in|unauthori[sz]ed|\b401\b|credential", re.I)
LIMIT_RE = re.compile(r"\b429\b|rate.?limit|resource.?exhausted|too many requests", re.I)
QUOTA_RE = re.compile(r"quota|credits?\b.*(exhausted|insufficient|out)|out of credits|usage limit", re.I)
# A quota that comes back by itself, as Google words one ("Your quota will reset after 2h31m10s", "… per minute", "model
# … is out of quota until <time>"), or a gateway's quota of tokens or requests a minute (Ark through AGY_LLM_GATEWAY_URL:
# "429: TPM quota exhausted. No spare capacity…", 7 turns failed for good on it 11-30 to 12-01, T1167): a limit,
# retried like one, not a spent one.
WINDOW_RE = re.compile(r"\b(?:reset|refresh)\w*\s+(?:after|in|at|on)\b|\btry again (?:in|after|at)\b|"
                       r"\bretry (?:after|in)\b|per minute|\buntil\s+\d|\b[TR]PM\b", re.I)
# A passing server fault: Google's status names as agy prints them ("UNAVAILABLE (code 503): …"; upper case only, so
# "internal" in a sentence is none), and the words of an overload or a dropped connection (agy's own "There was a
# network issue connecting to the server, please try again." among them).
FAULT_CODES = re.compile(r"\b(?:UNAVAILABLE|INTERNAL|DEADLINE_EXCEEDED)\b|\(code 50[0234]\)")
FAULT_RE = re.compile(r"\b50[0234] (?:internal|bad gateway|service unavailable|gateway time-?out)|overloaded|"
                      r"high demand|temporarily unavailable|service unavailable|connection reset|\beconnreset\b|"
                      r"broken pipe|unexpected eof|\bgoaway\b|i/o timeout|tls handshake timeout|deadline exceeded|"
                      r"stream (?:error|closed|disconnected|ended)|network (?:issue|error)", re.I)
# A safety block (Gemini's finish reasons and policy words): never a limit or a fault, whatever else the error says.
POLICY_RE = re.compile(r"\bsafety\b|prohibited.?content|blocklist|recitation|\bspii\b|violat|usage polic|"
                       r"content polic|acceptable use|flagged", re.I)
# The model is not the account's, not with this budget, or no longer anyone's (agy 1.5.18: 'invalid model selection
# (--model "gemini-4-neon" --effort "xhigh"): --effort is not supported for model …' once its list lost the model;
# 'unknown model key MODEL_PLACEHOLDER_M535: model not found' resuming a conversation of a model gone). T872.
MODEL_RE = re.compile(r"invalid model selection|unknown model key|model not found", re.I)
LONG_RESET = 6 * 3600  # A quota back later than this is a spent one, not a passing limit (app/turns/auto_retry.py MAX_RESET_WAIT).
RESET_RE = re.compile(r"\b(?:reset|refresh)\w*\s+(?:after|in)\s+((?:\d+\s*[dhms]\s*)+)", re.I)
UNSAID = ("root_failed", "process_exit", "root_incomplete", "output_missing")  # Codes that say nothing of their own.
RETRIED = ("rate_limited", "server_fault")  # What app/turns/auto_retry.py retries, of what error_code says.


def error_code(error):
    """The failure code agy's ``result.error`` names, '' for none of these: a login (never retried), a safety block
    (``policy_refusal``), a model the account cannot use (``model_unavailable``), a spent quota (never retried), a limit
    or a quota that resets by itself (``rate_limited``), a passing server fault (``server_fault``); the last two are
    what app/turns/auto_retry.py retries."""
    if AUTH_RE.search(error):
        return "authentication_error"
    if POLICY_RE.search(error):
        return "policy_refusal"
    if MODEL_RE.search(error):
        return "model_unavailable"
    if QUOTA_RE.search(error) and not WINDOW_RE.search(error):
        return "quota_exhausted"
    if LIMIT_RE.search(error) or QUOTA_RE.search(error):
        return "rate_limited"
    if FAULT_CODES.search(error) or FAULT_RE.search(error):
        return "server_fault"
    return ""


def stream_outcome(rows, rc, cancel_event):
    """(status, code) of a run whose output the reader has drained; ("completed", "") when the result's
    ``response`` is the reply."""
    result = rows.result or {}
    status, error = result.get("status"), str(result.get("error") or "")
    if rows.invalid:
        return "failed", "protocol_error"
    if status == "ERROR" or (rows.result is None and type(rc) is int and rc != 0):
        code = error_code(error)
        if code in RETRIED and cancel_event is not None and cancel_event.is_set():
            return "cancelled", "cancelled"  # The stop's own end (a cut stream, a closed connection): no fault.
        if code:
            return "failed", code
    if status in ("CANCELED", "INTERRUPTED") and cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    if type(rc) is not int or rc != 0:
        return "failed", "process_exit" if rows.result is None else "root_failed"
    if not (rows.sid and rows.result is not None):
        return "failed", "root_incomplete"
    if status != "SUCCESS":
        return "failed", "root_failed"
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    text = result.get("response")
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_REPLY_BYTES:
        return "failed", "output_missing"
    return "completed", ""


def stderr_lines(stderr):
    """agy's last lines of stderr for the failure log, credentials hidden and its sign-in URL left out."""
    lines = [line for line in str(stderr or "").splitlines() if line.strip() and "oauth2" not in line]
    return [redact(line)[:400] for line in lines[-STDERR_LINES:]]


def auth_failure(stderr):
    """Whether agy stopped before its turn for want of a login (it prints its sign-in URL on stderr)."""
    return bool(AUTH_RE.search(stderr or ""))


def error_words(rows, stderr) -> str:
    """What agy said of a failure: its result's ``error`` and the error lines of its stderr (``AGY_ERROR``, ``error:``)."""
    lines = [line for line in str(stderr or "").splitlines() if re.match(r"\s*(?:AGY_ERROR|error)\b", line, re.I)]
    return "\n".join([str((rows.result or {}).get("error") or ""), *lines[-STDERR_LINES:]]).strip()


def outcome(rows, rc, stderr, cancel_event):
    """``stream_outcome``, with a process that ended before its conversation for want of a login said as one, and one
    that said nothing of its own whose stderr names a safety block or a model the account cannot use said as that."""
    status, code = stream_outcome(rows, rc, cancel_event)
    if code in ("process_exit", "root_incomplete") and rows.sid is None and auth_failure(stderr):
        code = "authentication_error"
    elif status == "failed" and code in UNSAID:
        said = error_code(error_words(rows, stderr))
        code = said if said in ("policy_refusal", "model_unavailable") else code
    return status, code


def reset_of(words, now):
    """When the quota ``words`` say is back ("Resets in 157h33m41s", "reset after 4h12m"), epoch seconds; None."""
    found = RESET_RE.search(str(words or ""))
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    seconds = sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", found.group(1), re.I)) if found else 0
    return now + seconds if seconds > 0 else None


def failure_words(ctx, code, words, reset, now) -> str:
    """What the failure card's title says of a failed turn in agy's terms (RunResult.failure_detail): the model it could
    not use, or a spent quota with when it is back; "" otherwise (agy's own words are in 技术详情, ``said_words``)."""
    model = ctx.model or "所选模型"
    if code == "model_unavailable":
        return f"Antigravity 不认 {model}（账号没有它的权限、它已下线，或不支持所选档位）"
    if code == "quota_exhausted" and reset:
        return f"Antigravity 的 {model} 额度用完了，{clock(reset, now)} 恢复；恢复前重试不会成功，可以换个模型接着做"
    return ""


def said_words(rows, stderr, rc=None) -> str:
    """What agy said of a failed turn (RunResult.backend_said, core/failure.py said_of): its result's error, else the
    last ``AGY_ERROR`` line's short_error, else its last ``error:`` line, else its last line of stderr (a sign-in URL
    left out, ``stderr_lines``), else its exit code."""
    said = str((rows.result or {}).get("error") or "").strip()
    if not said:
        for line in reversed(str(stderr or "").splitlines()):
            short = re.search(r'"short_error"\s*:\s*"((?:[^"\\]|\\.)*)"', line) if "AGY_ERROR" in line else None
            if short or re.match(r"\s*error\b", line, re.I):
                said = short[1] if short else line.strip()
                break
    if not said:
        lines = stderr_lines(stderr)
        said = lines[-1] if lines else (f"Antigravity 退出码 {rc}" if type(rc) is int and rc else "")
    return said_of(said)


def failed_turn(result, ctx, code, words, reset, now, said=""):
    """``result`` of a failed turn with its words (``failure_words``) and a spent quota's reset (``limit.reset_at``, for
    app/turns/auto_retry.py), and that quota held (accounts.hold: no turn on its group starts meanwhile, accounts.holding);
    any other result as it is. The accounts' own (accounts.turn) say theirs over these."""
    if not result.is_error:
        return result
    detail = result.failure_detail or failure_words(ctx, code, words, reset, now)
    limit = {**(result.limit or {}), "reset_at": reset} if reset else result.limit
    if code == "quota_exhausted" and reset and not device_of(ctx) and not accounts.configured():
        accounts.hold(ctx.state_dir, ctx.model, reset, now)
    return dataclasses.replace(result, failure_detail=detail, limit=limit, backend_said=said)
