"""The ``https://`` link to a plan a question may carry: which address is a safe one (``valid_plan_url``), and the
addresses a text says (``links``). One reading for the card and the page that show it (core/decision_pack.py) and the gate
that leaves a question with a plan attached alone (core/question_gate.py). Standard library and ``covey.core`` only.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from covey.core import daily_briefing

URL_CHARS = daily_briefing.URL_CHARS
_URL_TOKEN_RE = re.compile(r"https?://[^\s<>\"'`()（）【】\[\]《》，。；！？、：“”‘’「」『』…—\u200b\u200c\u200d\ufeff]+", re.IGNORECASE)
_URL_TRAIL_STRIP = "·.,;:"
_IPV4_PART_RE = re.compile(r"^(?:0x[0-9a-f]*|[0-9]+)$", re.IGNORECASE)


def _is_noncanonical_ip_or_local(host: str) -> bool:
    """Reject localhost, *.localhost, localhost.localdomain, numeric TLDs and canonical/non-canonical IP literals."""
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost") or ":" in host:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.rstrip(".").split(".")
    if not labels or not labels[-1]:
        return True
    # WHATWG IPv4 parsing treats 1..4 all-numeric labels (decimal/octal/hex) as IPv4, and ICANN forbids numeric TLDs.
    if _IPV4_PART_RE.fullmatch(labels[-1]) is not None:
        return True
    if len(labels) <= 4 and all(_IPV4_PART_RE.fullmatch(part) is not None for part in labels):
        return True
    return False


def valid_plan_url(value: object) -> str:
    """Return a normalized safe ``https://`` plan URL matching ``daily_briefing.PLAN_URL``, or ''."""
    if not isinstance(value, str):
        return ""
    url = value.strip()
    if not url or len(url) > URL_CHARS:
        return ""
    if daily_briefing.PLAN_URL.fullmatch(url) is None or daily_briefing.BAD_ESCAPE.search(url):
        return ""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port is not None:
        return ""
    if _is_noncanonical_ip_or_local(host):
        return ""
    return url


def links(text: str) -> list[tuple[int, int, str]]:
    """(start, end, ``valid_plan_url``) of each web address ``text`` says, the last '' for one that is no safe plan link.

    Strips trailing CJK punctuation, semicolons and zero-width characters around the URL token instead of dropping it,
    while never slicing a port-bearing or malformed URL in half.
    """
    found: list[tuple[int, int, str]] = []
    for match in _URL_TOKEN_RE.finditer(text):
        token = match.group(0).rstrip(_URL_TRAIL_STRIP)
        found.append((match.start(), match.start() + len(token), valid_plan_url(token)))
    return found
