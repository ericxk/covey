"""Conditional plain-language polishing gate for long, dense outbound replies.

Before an ordinary topic's or an owner-present lead's completed reply goes out to Feishu,
``maybe_polish_delivery`` runs the zero-cost deterministic triage in ``core/reply_check.py``.
Short replies, code/diff replies, error fallbacks, proxy topics, quiet wake-ups and replies
that already read cleanly skip this pass completely (zero latency, zero model calls).

When triage flags readability issues, the gate sends a compact three-part input (the owner's
own request without verbose handoff instructions, the flagged issues, and the raw reply)
through the configured assist model (``app/assist.py`` ``REPLY_POLISH``) under a bounded
timeout (``POLISH_TIMEOUT_SECONDS``). Output is verified deterministically for key number and
identifier preservation; when verification rejects the first rewrite, the gate retries once
with the concrete mismatch detail under a bounded retry timeout (``POLISH_RETRY_TIMEOUT_SECONDS``).
Any assist error, timeout, or repeated fact distortion falls back cleanly to the raw reply.
When a polished reply is adopted, the raw technical draft is archived under
``<state>/result-files/raw/<key>/raw-reply.md`` and registered as a task artifact so the owner
can always open the full original draft.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import time
from pathlib import Path
from typing import Any

from covey.app import assist
from covey.app.butler import butler_handoff, track_judge
from covey.app.butler.track_judge import Failed
from covey.core import reply_check, turn_source
from covey.core.attachments import message_words
from covey.core.butler import is_butler_topic, is_lead
from covey.core.collab import is_channel
from covey.core.checkpoint import QUESTION_ONLY_REPLY
from covey.core.jobs import find_job_record, job_key
from covey.core.state import write_private_text
from covey.core.text import cut
from covey.core.topics import proxy_topic

# Calibrated on real multi-harness benchmark runs: native reasoning CLIs take ~25-45 s even at ``low`` effort when
# rewriting 5k-11k char technical replies (compare track_judge.NATIVE_MS = 40000 for 1-line JSON); 60 s keeps normal
# rewrites well inside budget while still bounding worst-case delivery latency with immediate raw-reply fallback.
POLISH_TIMEOUT_SECONDS = 60.0
# Bounded single-retry budget used only when deterministic fact/length checks reject the first rewrite:
# gives the retry its own 45 s window so a slow first pass (e.g. ~50 s) is not immediately starved,
# while capping total wall-clock wait at ``limit + min(limit, POLISH_RETRY_TIMEOUT_SECONDS)``.
POLISH_RETRY_TIMEOUT_SECONDS = 45.0
POLISH_MIN_RETRY_SECONDS = 5.0
POLISH_LONG_MIN_CHARS = 5000
POLISH_MID_MAX_RATIO = 1.15
OWNER_REQUEST_MAX_CHARS = 800
POLISH_INPUT_CAP = 26000
RAW_REPLY_FILENAME = "raw-reply.md"
RAW_REPLY_DIR = "raw"
RESULT_FILES_DIR = "result-files"
RAW_REPLY_NOTE = "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>"

_RETRYABLE_FACT_REASONS = frozenset({
    "mutated_ids",
    "mutated_numbers",
    "mutated_ratios",
    "mutated_commits",
    "critical_loss",
    "commits_loss",
    "lead_loss",
    "ids_loss",
    "rich_block_lost",
    "too_long",
    "too_short",
})

POLISH_SYSTEM = (
    "你是飞书手机端大白话编辑。无需深入推演，快速直接输出改写后的 Markdown 正文，不加寒暄或外层代码块。\n"
    "1. 绝对保真：只引用原稿里实际出现的数字、百分比、百分点、分数、提交短号和题号，绝不编造、修改、重算，也不要把原稿分开写的数字新拼成斜杠分数（如把“10 正常、1 报错”拼成 10/11）；"
    "保留开头核心结论数字与主要提交短号，完整保留 ```figure、```ui、Markdown 图片链接和末尾待确认问题；"
    "保留业界通用英文词（sidecar、NOP、Verifier、diff、worktree、PR、MR、CI、token）。\n"
    "2. 分级控长与分组：完整原始技术稿会自动挂在附件 raw-reply.md，绝不要把逐题细账、完整宽表或长日志再抄进 <details>；"
    "按原稿逻辑清晰分组，小节标题写几项就对应几条、不同类别不混进同一个列表；"
    "篇幅按原稿体量分三档：1,200 到 2,200 字中长文以精简拆句和补半句术语解释为主，允许为解释缩写略增至原稿 1.15 倍（不超过 2,200 字）；"
    "2,200 到 5,000 字长文压在 1,300 到 1,800 字；"
    "超过 5,000 字的多方案或多模块大稿允许保留 1 张 3 到 4 列精简对比表，压在 1,600 到 2,200 字（绝不超过 2,400 字）；"
    "只在文末留一句提示看 raw-reply.md，不要在正文开头或中段重复写“完整报告见某文件”。\n"
    "3. 手机易读：第一行单独一行用加粗大白话给结论；每条列表只说一件事、严格控在 35 到 70 字（绝不超 80 字）；"
    "段落不超 100 字；括号摊成短句（每行最多 1 组括号）；每块只加粗 1 到 2 句关键判断，"
    "禁止给列表机械套 **推荐方案：**、**原样推送：**、**标签：** 这类加粗短标签帽。\n"
    '4. 表格与用词：超 4 列或单元格偏长的宽表改成短列表或 3 到 4 列人话小表（放表前交代样本量、分子分母和方向，表头写清跟谁比）；'
    '表格同一列单位必须统一，绝不把百分点和百分比混在同一列，也不要把两三个指标挤进同一个单元格（拆成多行或改用短列表）；'
    '把手机打不开的 file:// 或本机绝对路径文件链接（非图片）一律改成短文件名；'
    '清除残留旧称呼"主人"（改成“用户”或“你”），但引号里专门举例讨论的原词（如讨论某个旧称呼或术语字眼本身）原样保留、不要替换；'
    '把落地、补捞、封盘、全绿、窄补洞批以及闭环、落盘、口径、收口、终态、兜底、现网、裂脑、回读、断连、降级、红线、对齐、拍板、0 报错、零改动、零误杀、正上浮、负下降和内部代号（类型 A/B/C/D、P0-1）全换成日常大白话（如用起来、没有报错、不改代码）；'
    '首次出现题号、缩写或内部脚本名补半句解释，不堆砌裸编号（举 1 到 3 个典型例子即可）；中英文数字间留空格，全角标点，不用感叹号。'
)

_LEAD_PREAMBLE_RE = re.compile(
    r"^\s*(?:好的[，,。！!]?\s*)?(?:以下是|下面是|这是|已为你)?(?:改写|精修|整理|优化)后的(?:大白话)?(?:回复|正文|版本)?[：:]\s*\n+",
    re.I,
)
_OUTER_MD_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.S | re.I)
_HAS_RAW_POINTER_RE = re.compile(r"raw-reply\.md|原始技术稿|完整原稿|原稿附件")
_LOCAL_FILE_LINK_RE = re.compile(r"(?<!!)\[[^\]\n]+\]\((?:file://|/[A-Za-z0-9_.-]+/)[^)\s]+\)")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PAREN_PAIR_RE = re.compile(r"[（(]")


@dataclasses.dataclass(frozen=True)
class PolishOutcome:
    """Result of one conditional polish attempt (either applied or safely skipped/reverted)."""

    applied: bool
    text: str
    reason: str
    triage: reply_check.ReplyTriage | None = None
    fact_check: reply_check.FactCheckResult | None = None
    raw_artifact_path: str = ""
    ms: int = 0


def extract_owner_request(job: Any, state_dir: Path | None = None) -> str:
    """Extract only the owner's actual words for this turn, stripping verbose handoff templates."""
    asked = str(getattr(job, "asked_text", "") or "").strip()
    if asked:
        return cut(" ".join(asked.split()), OWNER_REQUEST_MAX_CHARS, beyond=True)

    user_text = str(getattr(job, "user_text", "") or "").strip()
    if user_text.startswith(butler_handoff.NOTE):
        quoted = butler_handoff.quoted_words(user_text).strip()
        if quoted:
            return cut(quoted, OWNER_REQUEST_MAX_CHARS, beyond=True)
        handoff = getattr(job, "handoff", None)
        if not isinstance(handoff, dict) and state_dir is not None:
            record = find_job_record(Path(state_dir), str(getattr(job, "message_id", "") or "")) or {}
            handoff = record.get("handoff") if isinstance(record, dict) else None
        if isinstance(handoff, dict):
            origin = str(handoff.get("origin_text") or "").strip()
            if origin:
                return cut(origin, OWNER_REQUEST_MAX_CHARS, beyond=True)
        title = str(getattr(job, "title", "") or "").strip()
        return cut(title, OWNER_REQUEST_MAX_CHARS, beyond=True) if title else ""

    cleaned = message_words(user_text).strip() if user_text else ""
    if cleaned:
        return cut(cleaned, OWNER_REQUEST_MAX_CHARS, beyond=True)
    title = str(getattr(job, "title", "") or "").strip()
    return cut(title, OWNER_REQUEST_MAX_CHARS, beyond=True) if title else ""


def build_polish_payload(
    owner_request: str,
    raw_reply: str,
    triage: reply_check.ReplyTriage,
    retry_note: str = "",
) -> str:
    """Build a compact three-part input for the assist model without carrying session history."""
    issues = list(triage.reasons)
    metrics = triage.metrics
    if metrics.chars > POLISH_LONG_MIN_CHARS:
        issues.append(
            f"原稿全长 {metrics.chars} 字，属多方案或多模块大稿，请按原稿逻辑清晰分组、小节标题写几项就对应几条（不同类别不混进同一个列表），"
            "允许保留 1 张 3 到 4 列精简对比表和 1 到 3 个代表案例，整篇控在 1,600 到 2,200 字（绝不超过 2,400 字），"
            "逐项细账和完整宽表留给自动附带的 raw-reply.md，不要再抄进 <details>"
        )
    elif metrics.chars > reply_check.FACT_MID_MAX_CHARS:
        issues.append(
            f"原稿全长 {metrics.chars} 字，请按原稿逻辑清晰分组、小节标题写几项就对应几条（不同类别不混进同一个列表），"
            "删繁就简只留结论、关键依据和下一步，整篇控在 1,300 到 1,800 字，"
            "次要案例、逐项细账和宽表留给自动附带的 raw-reply.md，不要再抄进 <details>"
        )
    else:
        mid_cap = min(int(metrics.chars * POLISH_MID_MAX_RATIO), reply_check.FACT_MID_MAX_CHARS)
        issues.append(
            f"原稿全长 {metrics.chars} 字，以精简拆句、去掉括号堆叠和补半句术语/缩写解释为主，"
            f"按原稿逻辑分组且小节标题与条目数一致；允许为解释缩写略增至约 {mid_cap} 字（原稿 1.15 倍以内且不超过 2,200 字），不要无故拉长"
        )
    if metrics.long_item_count >= 3:
        issues.append(f"原稿有 {metrics.long_item_count} 条超 80 字列表项，请全部拆短到每条 35 到 70 字")
    if _LOCAL_FILE_LINK_RE.search(raw_reply):
        issues.append("原稿含手机打不开的本地文件链接，请改成短文件名（保留图片链接），不要和文末 raw-reply.md 提示重复")
    prose = reply_check.strip_code(raw_reply)
    paren_per_1k = (1000.0 * len(_PAREN_PAIR_RE.findall(prose)) / max(len(prose.strip()), 1)) if prose.strip() else 0.0
    if paren_per_1k >= 6.0:
        issues.append(f"原稿括号偏密（约 {paren_per_1k:.1f} 组/千字），请把括号里的解释摊开成短句，每行最多 1 组括号")

    issue_block = "\n".join(f"{idx}. {line}" for idx, line in enumerate(dict.fromkeys(issues), 1))
    request_line = owner_request.strip() or "（无额外原话，直接按技术原稿提炼面向真人的大白话回复）"
    retry_block = f"【上次改写未通过核对，本次重试请重点修正】\n{retry_note.strip()}\n\n" if retry_note.strip() else ""
    return (
        "【用户本轮原话】\n"
        f"{request_line}\n\n"
        "【分诊标出的可读性问题】\n"
        f"{issue_block}\n\n"
        f"{retry_block}"
        "【待精修的原始技术稿】\n"
        f"{raw_reply}"
    )


def clean_polish_output(text: str) -> str:
    """Remove occasional outer markdown fences or meta-preamble lines emitted by assist models."""
    cleaned = str(text or "").strip()
    match = _OUTER_MD_FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()
    cleaned = _LEAD_PREAMBLE_RE.sub("", cleaned, count=1).strip()
    return cleaned


def save_raw_reply_artifact(state_dir: Path, key: str, raw_text: str) -> Path:
    """Archive the raw technical reply under ``<state>/result-files/raw/<slug>/raw-reply.md``."""
    raw_slug = _SLUG_RE.sub("-", str(key or "")).strip("-") or "reply"
    slug = raw_slug if len(raw_slug) <= 80 else hashlib.sha256(raw_slug.encode("utf-8")).hexdigest()[:16]
    path = Path(state_dir) / RESULT_FILES_DIR / RAW_REPLY_DIR / slug / RAW_REPLY_FILENAME
    write_private_text(path, str(raw_text or ""))
    return path


def polish_text(
    raw_reply: str,
    *,
    owner_request: str,
    topics: Any,
    state_dir: Path,
    log: Any,
    limit: float = POLISH_TIMEOUT_SECONDS,
) -> PolishOutcome:
    """Run triage, conditional assist polish, and deterministic fact-preservation verification."""
    text = str(raw_reply or "")
    triage = reply_check.triage_reply(text, request=owner_request)
    if not triage.needs_polish:
        return PolishOutcome(False, text, f"skipped:{triage.skipped_reason or 'clean'}", triage=triage)
    if len(text) > POLISH_INPUT_CAP:
        log(f"reply polish skipped reason=too_large chars={len(text)}")
        return PolishOutcome(False, text, "skipped:too_large", triage=triage)
    if topics is None:
        return PolishOutcome(False, text, "assist:no_topics", triage=triage)

    found = assist.route(topics, assist.REPLY_POLISH, state=state_dir)
    if found.first is None:
        log(f"reply polish skipped reason=assist:{found.why or 'no_backend'} chars={len(text)}")
        return PolishOutcome(False, text, f"assist:{found.why or 'no_backend'}", triage=triage)

    first_limit = max(float(limit), 0.1)
    retry_cap = min(first_limit, POLISH_RETRY_TIMEOUT_SECONDS)
    total_cap = first_limit + retry_cap
    min_retry = min(POLISH_MIN_RETRY_SECONDS, retry_cap * 0.5)
    started = time.monotonic()
    retry_note = ""
    last_fact: reply_check.FactCheckResult | None = None

    for attempt in (1, 2):
        if attempt == 1:
            call_limit = first_limit
        else:
            elapsed = time.monotonic() - started
            call_limit = min(retry_cap, total_cap - elapsed)
            if call_limit < min_retry:
                ms = round(elapsed * 1000)
                assert last_fact is not None
                log(
                    f"reply polish reverted reason={last_fact.reason} retry_skipped=budget_exhausted "
                    f"rate={last_fact.preservation_rate:.2f} ms={ms} orig={len(text)} detail={last_fact.detail}"
                )
                return PolishOutcome(
                    False, text, f"fact_check:{last_fact.reason}",
                    triage=triage, fact_check=last_fact, ms=ms,
                )

        payload = build_polish_payload(owner_request, text, triage, retry_note=retry_note)
        try:
            raw_envelope = assist.ask(
                assist.REPLY_POLISH,
                POLISH_SYSTEM,
                payload,
                topics=topics,
                limit=call_limit,
                cwd=Path(state_dir) / "tmp" / "reply-polish",
                state=state_dir,
                log=log,
            )
            polished = clean_polish_output(track_judge.answer_text(raw_envelope))
        except Failed as exc:
            ms = round((time.monotonic() - started) * 1000)
            if attempt == 2 and last_fact is not None:
                log(
                    f"reply polish reverted reason={last_fact.reason} after_retry=1 retry_error=assist:{exc.reason} "
                    f"rate={last_fact.preservation_rate:.2f} ms={ms} orig={len(text)} detail={last_fact.detail}"
                )
                return PolishOutcome(
                    False, text, f"fact_check:{last_fact.reason}",
                    triage=triage, fact_check=last_fact, ms=ms,
                )
            log(f"reply polish fallback reason=assist:{exc.reason} ms={ms} chars={len(text)}")
            return PolishOutcome(False, text, f"assist:{exc.reason}", triage=triage, ms=ms)
        except Exception as exc:  # noqa: BLE001 - polishing must never block or fail reply delivery
            ms = round((time.monotonic() - started) * 1000)
            if attempt == 2 and last_fact is not None:
                log(
                    f"reply polish reverted reason={last_fact.reason} after_retry=1 retry_error=error:{type(exc).__name__} "
                    f"rate={last_fact.preservation_rate:.2f} ms={ms} orig={len(text)} detail={last_fact.detail}"
                )
                return PolishOutcome(
                    False, text, f"fact_check:{last_fact.reason}",
                    triage=triage, fact_check=last_fact, ms=ms,
                )
            log(f"reply polish fallback reason=error:{type(exc).__name__} ms={ms} chars={len(text)}")
            return PolishOutcome(False, text, f"assist:{type(exc).__name__}", triage=triage, ms=ms)

        ms = round((time.monotonic() - started) * 1000)
        fact = reply_check.check_fact_preservation(text, polished, request=owner_request)
        if fact.ok:
            if attempt == 2 and last_fact is not None:
                log(
                    f"reply polish retry_ok first_reason={last_fact.reason} "
                    f"rate={fact.preservation_rate:.2f} ms={ms} orig={len(text)} cand={len(polished)}"
                )
            return PolishOutcome(True, polished, "polished", triage=triage, fact_check=fact, ms=ms)

        if attempt == 1 and fact.reason in _RETRYABLE_FACT_REASONS:
            last_fact = fact
            retry_note = (
                f"{fact.detail}。请严格对照原始技术稿修正这一处："
                "不要编造或丢漏原稿里的数字、分数、提交短号、题号和图块，并控制在目标篇幅内。"
            )
            log(
                f"reply polish retry reason={fact.reason} rate={fact.preservation_rate:.2f} "
                f"ms={ms} orig={len(text)} cand={len(polished)} detail={fact.detail}"
            )
            continue

        suffix = " after_retry=1" if attempt == 2 else ""
        log(
            f"reply polish reverted reason={fact.reason}{suffix} rate={fact.preservation_rate:.2f} "
            f"ms={ms} orig={len(text)} cand={len(polished)} detail={fact.detail}"
        )
        return PolishOutcome(False, text, f"fact_check:{fact.reason}", triage=triage, fact_check=fact, ms=ms)

    raise AssertionError("unreachable")  # pragma: no cover


def maybe_polish_delivery(delivery: Any, text: str, silent: bool = False) -> PolishOutcome:
    """Apply the outbound polish gate for eligible TurnDelivery replies and archive the raw draft."""
    job, ctx, turn, runtime = delivery.job, delivery.ctx, delivery.turn, delivery.runtime
    raw = str(text or "")
    if not raw.strip() or raw == QUESTION_ONLY_REPLY:
        return PolishOutcome(False, raw, "skipped:empty")
    if turn.status not in ("done", "waiting_user"):
        return PolishOutcome(False, raw, f"skipped:status:{turn.status}")
    if turn.verified_delivery is not None and getattr(turn.verified_outcome, "status", "") != "completed":
        return PolishOutcome(False, raw, "skipped:incomplete")
    if proxy_topic(ctx):
        return PolishOutcome(False, raw, "skipped:proxy")
    if not turn_source.behavior(job).own_delivery:
        return PolishOutcome(False, raw, "skipped:not_own_delivery")
    if silent or getattr(delivery, "silent", False):
        return PolishOutcome(False, raw, "skipped:silent")
    if (is_butler_topic(job.topic_id, job.chat_id) and not is_lead(job.topic_id, job.chat_id)) or is_channel(job.topic_id):
        return PolishOutcome(False, raw, "skipped:butler")
    topics = getattr(delivery, "topics", None) or getattr(getattr(delivery, "cards", None), "topics", None)
    if topics is None:
        return PolishOutcome(False, raw, "skipped:no_topics")

    owner_request = extract_owner_request(job, ctx.state_dir)
    outcome = polish_text(
        raw,
        owner_request=owner_request,
        topics=topics,
        state_dir=ctx.state_dir,
        log=runtime.log,
    )
    if not outcome.applied:
        return outcome

    raw_path = ""
    try:
        saved = save_raw_reply_artifact(ctx.state_dir, job_key(job.message_id, job.job_id), raw)
        raw_path = str(saved)
    except OSError as exc:
        runtime.log(f"reply polish raw archive failed job=#{job.job_id}: {type(exc).__name__}")

    suppress_raw_note = getattr(delivery, "isolated_external", False) and turn.status == "done"
    final_text = (
        outcome.text if (not raw_path or suppress_raw_note or _HAS_RAW_POINTER_RE.search(outcome.text))
        else outcome.text.rstrip() + "\n\n" + RAW_REPLY_NOTE
    )
    signals = ",".join(sig.kind for sig in (outcome.triage.signals if outcome.triage else ()))
    rate = outcome.fact_check.preservation_rate if outcome.fact_check else 1.0
    runtime.log(
        f"reply polish applied job=#{job.job_id} orig_chars={len(raw)} new_chars={len(final_text)} "
        f"rate={rate:.2f} ms={outcome.ms} signals={signals} raw_saved={bool(raw_path)}"
    )
    return dataclasses.replace(outcome, text=final_text, raw_artifact_path=raw_path)
