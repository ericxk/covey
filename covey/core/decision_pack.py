"""Compact decision pack for high-value web question cards (``decision`` and ``owner_asked`` only).

Provides a single boundary for validating and projecting the four optional summary fields shown above
options on high-value decision cards: background (preserving paragraph line breaks), core measured
evidence, cost of not choosing the recommended option, and a verified ``https://`` link to the
detailed plan document.

Ordinary tier-1 confirmation cards (deploy, delete, spend, send, occupy, secret or any approval
metadata — even empty ``deploy``/``approval`` mappings or ``grants_approval: false``) and simple
follow-up questions (``other``, ``blocked``) never emit a decision pack so confirmation cards remain
concise. Standard library and ``covey.core`` only.
"""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

from covey.core import ask_kinds, daily_briefing, question_gate
from covey.core.look import is_recommended

ELIGIBLE_KINDS = frozenset({ask_kinds.DECISION, "owner_asked"})
BACKGROUND_CHARS = 240
EXPANDED_BACKGROUND_CHARS = 2000
EVIDENCE_CHARS = 320
COST_CHARS = 240
PLAN_TITLE_CHARS = 60
URL_CHARS = daily_briefing.URL_CHARS
_URL_TOKEN_RE = re.compile(r"https?://[^\s<>\"'`()（）【】\[\]《》，。；！？、：“”‘’「」『』…—\u200b\u200c\u200d\ufeff]+", re.IGNORECASE)
_URL_TRAIL_STRIP = "·.,;:"
_IPV4_PART_RE = re.compile(r"^(?:0x[0-9a-f]*|[0-9]+)$", re.IGNORECASE)
_COVEY_DEVICE_RE = re.compile(r"(?<![A-Za-z0-9_-])covey\s+device(?![A-Za-z0-9_-])", re.IGNORECASE)


def _trim_line(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _normalize_multiline(value: object) -> str:
    """Normalize horizontal whitespace inside each line while preserving paragraph line breaks."""
    if not isinstance(value, str):
        return ""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    blank = False
    for raw_line in normalized.split("\n"):
        cleaned = " ".join(raw_line.split())
        if not cleaned:
            if lines and not blank:
                lines.append("")
                blank = True
            continue
        lines.append(cleaned)
        blank = False
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _trim_multiline(value: object, limit: int) -> str:
    text = _normalize_multiline(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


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


def _has_any_approval_marker(question: Mapping) -> bool:
    """Strictest approval/secret predicate aligned with ``question_cards``, ``night_auto_advance`` and ``butler_tools``."""
    if question.get("isSecret"):
        return True
    if isinstance(question.get("deploy"), Mapping) or isinstance(question.get("approval"), Mapping):
        return True
    texts = " ".join(str(question.get(k) or "") for k in ("header", "question", "context"))
    if ("--approved" in texts and "device" in texts.lower()) or _COVEY_DEVICE_RE.search(texts):
        return True
    options = question.get("options")
    return isinstance(options, (list, tuple)) and any(
        isinstance(opt, Mapping) and "grants_approval" in opt for opt in options
    )


def eligible(question: Mapping) -> bool:
    """Whether ``question`` is a high-value decision card eligible for a compact decision pack."""
    if not isinstance(question, Mapping):
        return False
    if _has_any_approval_marker(question) or ask_kinds.is_high_risk(question):
        return False
    return ask_kinds.question_kind(question) in ELIGIBLE_KINDS


def validate_fields(raw: Mapping, where: str) -> list[str]:
    """Validate optional decision-pack fields on a checkpoint or ``project_ask`` question item."""
    errors: list[str] = []
    pack = raw.get("decision_pack")
    if pack is not None and not isinstance(pack, Mapping):
        errors.append(f"{where}的 decision_pack 要是一个对象（background、evidence、cost、plan_url、plan_title）")
        pack = None

    sources: tuple[Mapping, ...] = (raw, pack) if isinstance(pack, Mapping) else (raw,)
    for field in ("background", "evidence", "cost", "plan_title"):
        for src in sources:
            val = src.get(field)
            if val is not None and not isinstance(val, str):
                errors.append(f"{where}的 {field} 要是文字")
                break

    for src in sources:
        raw_url = src.get("plan_url")
        if raw_url is None or raw_url == "":
            continue
        if not valid_plan_url(raw_url):
            errors.append(
                f"{where}的 plan_url 要是合规的 https:// 域名网址（不超过 {URL_CHARS} 字符，不带端口、账号、空格、引号、IP 或本地地址）"
            )
            break
    return errors


def _recommended_cost(question: Mapping) -> str:
    """Fallback cost derived from a single-choice question's unique recommended option when it states a consequence."""
    if question.get("multiple") is True:
        return ""
    options = question.get("options")
    if not isinstance(options, (list, tuple)):
        return ""
    recs = [o for o in options if isinstance(o, Mapping) and is_recommended(o)]
    if len(recs) != 1:
        return ""
    desc = recs[0].get("description")
    if not isinstance(desc, str):
        return ""
    compact = "".join(desc.split())
    if len(compact) < question_gate.COST_MIN_CHARS or not question_gate.CONSEQUENCE.search(desc):
        return ""
    return desc


def _extract_context_url(context: str) -> tuple[str, str]:
    """Extract a single safe whole-token ``https://`` link from ``context`` while preserving line breaks.

    Strips trailing CJK punctuation, semicolons and zero-width characters around the URL token instead of dropping it,
    while never slicing a port-bearing or malformed URL in half.
    """
    matches = list(_URL_TOKEN_RE.finditer(context))
    valid_matches: list[tuple[int, int, str]] = []
    for match in matches:
        token = match.group(0).rstrip(_URL_TRAIL_STRIP)
        end = match.start() + len(token)
        valid_matches.append((match.start(), end, valid_plan_url(token)))
    good = [(start, end, url) for start, end, url in valid_matches if url]
    if len(good) != 1 or len(valid_matches) != 1:
        return "", context
    start, end, url = good[0]
    before_raw = context[:start]
    after_raw = context[end:]
    after_trimmed = after_raw.lstrip(" \t\u3000\u00a0")
    if after_trimmed.startswith(("）", ")")):
        cleaned_before = re.sub(r"[（(][ \t\u3000\u00a0]*(?:详见|见|方案|文档|链接)?[：: \t\u3000\u00a0]*$", "", before_raw)
        if cleaned_before != before_raw:
            before_raw = cleaned_before
            after_raw = after_trimmed[1:]
    before = before_raw.rstrip("：:（( \t\u3000\u00a0")
    after = after_raw.lstrip("）) \t\u3000\u00a0")
    if before and after and not before.endswith("\n") and not after.startswith("\n"):
        cleaned = f"{before} {after}"
    else:
        cleaned = f"{before}{after}"
    return url, cleaned.strip()


def extract(question: Mapping, scrub: Callable[[str], str] | None = None) -> dict[str, str] | None:
    """Project optional compact decision pack fields for an eligible ``decision`` or ``owner_asked`` question.

    Returns ``None`` when ``question`` is ineligible or carries none of the four summary fields.
    """
    if not eligible(question):
        return None
    clean_text = scrub if callable(scrub) else (lambda s: s)
    pack = question.get("decision_pack") if isinstance(question.get("decision_pack"), Mapping) else {}

    raw_bg = pack.get("background") if isinstance(pack.get("background"), str) and pack.get("background").strip() else question.get("background")
    raw_context = question.get("context") if isinstance(question.get("context"), str) else ""
    raw_evidence = pack.get("evidence") if isinstance(pack.get("evidence"), str) and pack.get("evidence").strip() else question.get("evidence")
    raw_cost = pack.get("cost") if isinstance(pack.get("cost"), str) and pack.get("cost").strip() else question.get("cost")
    raw_url = pack.get("plan_url") if isinstance(pack.get("plan_url"), str) and pack.get("plan_url").strip() else question.get("plan_url")
    raw_title = pack.get("plan_title") if isinstance(pack.get("plan_title"), str) and pack.get("plan_title").strip() else question.get("plan_title")

    plan_url = valid_plan_url(raw_url)
    raw_context_text = clean_text(raw_context) if raw_context else ""
    context_text = raw_context_text
    if raw_context_text:
        embedded_url, stripped_context = _extract_context_url(raw_context_text)
        if not plan_url and embedded_url:
            plan_url = embedded_url
            context_text = stripped_context
        elif plan_url and embedded_url == plan_url:
            context_text = stripped_context

    explicit_bg = _normalize_multiline(clean_text(raw_bg)) if isinstance(raw_bg, str) and raw_bg.strip() else ""
    ctx_norm = _normalize_multiline(context_text)
    if explicit_bg:
        background = _trim_multiline(explicit_bg, BACKGROUND_CHARS)
        if not ctx_norm or ctx_norm == explicit_bg or ctx_norm in explicit_bg:
            expanded_full = explicit_bg if len(explicit_bg) > BACKGROUND_CHARS else ""
        elif explicit_bg in ctx_norm:
            expanded_full = ctx_norm
        else:
            expanded_full = f"{explicit_bg}\n\n{ctx_norm}"
    else:
        background = _trim_multiline(ctx_norm, BACKGROUND_CHARS)
        expanded_full = ctx_norm if len(ctx_norm) > BACKGROUND_CHARS else ""
    expanded_background = _trim_multiline(expanded_full, EXPANDED_BACKGROUND_CHARS) if expanded_full else ""
    if expanded_background == background:
        expanded_background = ""

    evidence = _trim_line(clean_text(raw_evidence) if isinstance(raw_evidence, str) else "", EVIDENCE_CHARS)
    cost_source = raw_cost if isinstance(raw_cost, str) and raw_cost.strip() else _recommended_cost(question)
    cost = _trim_line(clean_text(cost_source) if isinstance(cost_source, str) else "", COST_CHARS)
    plan_title = _trim_line(clean_text(raw_title) if isinstance(raw_title, str) else "", PLAN_TITLE_CHARS) if plan_url else ""

    out: dict[str, str] = {}
    if background:
        out["background"] = background
        if expanded_background:
            out["expanded_background"] = expanded_background
    if evidence:
        out["evidence"] = evidence
    if cost:
        out["cost"] = cost
    if plan_url:
        out["plan_url"] = plan_url
        if plan_title:
            out["plan_title"] = plan_title
    return out or None
