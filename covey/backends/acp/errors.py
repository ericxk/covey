"""What an ACP agent's failure means in Covey's failure codes (core/result.py): its error answer's code and words, then the
last words it wrote on stderr, by the agent's own ``error_map`` first and ERROR_WORDS after.

ACP has no error codes of its own beyond JSON-RPC's (-32000 ``auth_required`` is the one ACP names), so a rate limit or an
expired login is told by what the agent says. A word list is a guess: a failure it cannot place is ``root_failed``, which is
never retried (docs/harnesses.md ACP).
"""
from __future__ import annotations

import re

from covey.core.result import ERROR_CODES

AUTH_REQUIRED = -32000  # ACP's ``auth_required``.
ERROR_WORDS = (
    (re.compile(r"auth[_ ]?required|not (?:logged|signed) in|log ?in|sign ?in|unauthori[sz]ed|invalid api key|credential|"
                r"\b40[13]\b|permission denied", re.I), "authentication_error"),
    (re.compile(r"quota|insufficient|balance|billing|out of (?:usage|credits)|usage limit|\b402\b|payment", re.I), "quota_exhausted"),
    (re.compile(r"rate[ _-]?limit|too many requests|\b429\b|resource[ _]exhausted", re.I), "rate_limited"),
    (re.compile(r"overload|\b50[0-4]\b|\b529\b|unavailable|timed? ?out|econn|enotfound|socket|connection (?:reset|closed|error)|"
                r"network|stream (?:closed|disconnected)", re.I), "server_fault"),
)


def classify(agent, message, code=None, stderr="") -> str:
    """The failure code of an error of ``agent``: ``message`` is the error's words, ``code`` its JSON-RPC code."""
    if code == AUTH_REQUIRED:
        return "authentication_error"
    for text in (str(message or ""), str(stderr or "")):
        for expression, found in agent.error_map:
            if re.search(expression, text) and found in ERROR_CODES:
                return found
        for expression, found in ERROR_WORDS:
            if expression.search(text):
                return found
    return "root_failed"
