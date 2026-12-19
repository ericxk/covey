"""Compact decision pack for high-value web question cards (``decision`` and ``owner_asked`` only).

Provides a single boundary for validating and projecting the four optional summary fields shown above
options on high-value decision cards: one-line background, core measured evidence, cost of not choosing
the recommended option, and a verified ``https://`` link to the detailed plan document.

Ordinary tier-1 confirmation cards (deploy, delete, spend, send, occupy, approval metadata) and simple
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
EVIDENCE_CHARS = 320
COST_CHARS = 240
PLAN_TITLE_CHARS = 60
URL_CHARS = daily_briefing.URL_CHARS
_PLAN_URL_SEARCH = re.compile(daily_briefing.PLAN_URL.pattern)
_LOCAL_HOSTS = frozenset({"localhost", "localhost.localdomain"})


def _trim(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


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
    if not host or host in _LOCAL_HOSTS or parsed.username or parsed.password or parsed.port is not None:
        return ""
    try:
        ipaddress.ip_address(host)
        return ""
    except ValueError:
        pass
    return url


def eligible(question: Mapping) -> bool:
    """Whether ``question`` is a high-value decision card eligible for a compact decision pack."""
    if not isinstance(question, Mapping):
        return False
    if ask_kinds.is_high_risk(question):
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
                f"{where}的 plan_url 要是合规的 https:// 域名网址（不超过 {URL_CHARS} 字符，不带端口、账号、空格、引号或本地地址）"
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
    """Extract a single safe ``https://`` link embedded in ``context`` and strip only that raw URL from the summary."""
    matches = [m for m in _PLAN_URL_SEARCH.finditer(context) if valid_plan_url(m.group(0))]
    if len(matches) != 1:
        return "", context
    url = valid_plan_url(matches[0].group(0))
    if not url:
        return "", context
    before = context[: matches[0].start()].rstrip("：:（( ")
    after = context[matches[0].end() :].lstrip("）) ")
    cleaned = " ".join(part for part in (before, after) if part).strip()
    return url, cleaned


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
    context_text = clean_text(raw_context) if raw_context else ""
    if not plan_url and context_text:
        embedded_url, stripped_context = _extract_context_url(context_text)
        if embedded_url:
            plan_url = embedded_url
            context_text = stripped_context

    bg_source = clean_text(raw_bg) if isinstance(raw_bg, str) and raw_bg.strip() else context_text
    background = _trim(bg_source, BACKGROUND_CHARS)
    evidence = _trim(clean_text(raw_evidence) if isinstance(raw_evidence, str) else "", EVIDENCE_CHARS)
    cost_source = raw_cost if isinstance(raw_cost, str) and raw_cost.strip() else _recommended_cost(question)
    cost = _trim(clean_text(cost_source) if isinstance(cost_source, str) else "", COST_CHARS)
    plan_title = _trim(clean_text(raw_title) if isinstance(raw_title, str) else "", PLAN_TITLE_CHARS) if plan_url else ""

    out: dict[str, str] = {}
    if background:
        out["background"] = background
    if evidence:
        out["evidence"] = evidence
    if cost:
        out["cost"] = cost
    if plan_url:
        out["plan_url"] = plan_url
        if plan_title:
            out["plan_title"] = plan_title
    return out or None
