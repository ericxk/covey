"""Deterministic readability triage, jargon/calque guards, and report density checks."""
from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable

from covey.core.text import zi_count

# Shared stripping patterns: keep code blocks, inline code, quoted owner words, URLs, paths and identifiers exempt.
FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
QUOTED_RE = re.compile(r"“[^”\n]*”|「[^」\n]*」|\"[^\"\n]*\"")
LINK_TARGET_RE = re.compile(r"\]\([^)\s]*\)|https?://\S+")
LINK_FULL_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)|https?://\S+")
DETAILS_RE = re.compile(r"<details\b[^>]*>.*?</details>", re.I | re.S)
PATH_RE = re.compile(
    r"(?<![\w\u4e00-\u9fff])(?:~|\.{1,2})?(?:/[A-Za-z0-9_.+-]*[A-Za-z][A-Za-z0-9_.+-]*)(?:/[A-Za-z0-9_.+-]+)+/?(?![\w-])"
    r"|(?<![\w/\u4e00-\u9fff])[A-Za-z0-9_.-]+/[A-Za-z0-9_./+-]+\.[A-Za-z0-9]{1,8}(?![\w-])"
)
IDENT_RE = re.compile(
    r"(?<![\u4e00-\u9fffA-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*(?:_[A-Za-z0-9_]+|\.[A-Za-z_][A-Za-z0-9_]*)+(?:\(\))?(?![A-Za-z0-9_])"
)

# Narrow hard-jargon and tone guards used on lead/butler writes and handoffs.
OLD_OWNER_RE = re.compile(r"(?<![物女男])主人")
HARD_JARGON_RE = re.compile(r"闭环|体检|摸底|墙钟|收官|零缺漏")
PRESSURE_RE = re.compile(r"严禁|务必|红线")

# "零" or Arabic "0" before a failure word squeezes "nothing failed" into a slogan; 清零/零碎/零点/10 报错 are not matched.
HYPE_RE = re.compile(
    r"(?<![0-9A-Za-z_.])(?:零|0[ \t]*)"
    r"(失败|报错|错误|抢占|漂移|丢失|缺漏|异常|中断|告警|超时|回退|触碰|误报|误杀|故障|污染|偏差|占卡|生产变更|改动|降级|断连|回归|冲突)"
)
# Broad jargon & literal-calque patterns used by both readability triage and reply_taste_stats.py.
JARGON_RE = re.compile(r"收口|闭环|口径|终态|摸底|墙钟|收官|零缺漏|回读|体检|抓手|赋能|拉齐")
CALQUE_NON_HYPE_RE = re.compile(
    r"快闸|慢闸|门闸"
    r"|(?:单|双|三|四|五|全量|基线|对照|实验|重构|改动|处理|测试)臂"
    r"|闪断|阻断|落盘|兜底|断连|整体运行平稳|运行平稳"
    r"|边车|新鲜隔离|原地卡死|(?:外置|动态|自治|分级|机队)护栏|外置机队|动态机队"
    r"|幽灵(?:背离|缺口|节点|实例|任务|告警)"
    r"|(?:未解释|混合|接流)背离|(?:单机|双机|边车|实机|独立|联合)?(?:首验|终验)"
)
PLAIN_WORDS: dict[str, str] = {
    "现网": "线上",
    "裂脑": "多机冲突",
    "回读": "读回来核对",
    "主检出": "本地主分支",
    "收口": "收尾",
    "终态": "跑完",
    "口径": "标准或做法",
    "边车": "sidecar",
    "首验": "首次验证",
    "终验": "最终验收",
    "兜底": "备选方案",
    "落盘": "存好文件",
    "断连": "连接断开",
}
PLAIN_RE = re.compile("|".join(PLAIN_WORDS))

# Handoff length & forced wide-table/matrix demand guard.
HANDOFF_LONG_ZI = 1000
WIDE_TABLE_DEMAND_RE = re.compile(
    r"(?:[5-9]|[五六七八九十])[ \t]*[-–—~到至][ \t]*(?:[5-9]|1\d|[五六七八九十])[ \t]*维[^\n，。；]{0,10}(?:对比表|矩阵表?|表)"
    r"|(?:[5-9]|1\d|[五六七八九十])[ \t]*维(?:拍板|核心|大招|方案|对比|量化)?(?:对比表|矩阵表?|表)"
    r"|分类量化表|拍板矩阵表?|多维(?:对比|量化)?矩阵表?|矩阵对比表|矩阵表"
)

# Report density and bare-code stacking limits (project_note(report=True) and project_finish).
REPORT_LINE_ZI = 90
REPORT_LINE_DETAILS = 8
REPORT_LINE_BRACKETS = 3
REPORT_DETAILS = 20
REPORT_BRACKETS = 5
REPORT_LINE_BARE_CODES = 3
REPORT_BARE_CODES = 5
_DETAIL_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])|[vV#!]?\d+(?:[.,/:：-]\d+)*%?")
_TOPIC_REF_RE = re.compile(r"(?<![0-9A-Za-z])T\d+")
_INLINE_BARE_UNWRAP_RE = re.compile(
    r"`((?:[A-Za-z]\d+(?:[_/-]\d{1,5})+|(?:b\d+[_/-])?(?:case|task|item|issue|bug|mr|pr|r)[_-]?\d{1,5}(?:/\d{2,5})*|0\d{2,4}))`",
    re.I,
)
BARE_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z_./-])(?:b\d+[_/-])?(?:case|task|item|issue|bug|mr|pr|r)[_-]?\d{1,5}(?![0-9A-Za-z_.-])"
    r"|(?<![0-9A-Za-z_./-])[A-Za-z]\d+(?:[_/-]\d{2,4})+(?![0-9A-Za-z_.-])"
    r"|(?<![0-9A-Za-z_.:：-])0\d{2,4}(?![0-9A-Za-z_.:：%-])",
    re.I,
)
OPAQUE_CLASS_RE = re.compile(
    r"(?:类型|分类|方案|类别|维度)[ \t]*[A-Za-z0-9](?:[ \t]*[/、,，][ \t]*[A-Za-z0-9]){2,}"
    r"|(?<![0-9A-Za-z_])[A-Z]\d+-\d+(?:[ \t]*[/、,，][ \t]*[A-Z]\d+-\d+)+"
    r"|\[\s*\d+(?:\s*,\s*\d+){3,}\s*\]"
    r"|[\u4e00-\u9fff]{1,6}(?:/[\u4e00-\u9fff]{1,6}){2,}"
)

# Readability triage thresholds (fixed constants across all deployments).
TRIAGE_MIN_CHARS = 1200
WIDE_TABLE_MIN_COLS = 5
WIDE_TABLE_CELL_CHARS = 35
JARGON_HIT_THRESHOLD = 2
ZERO_HYPE_THRESHOLD = 1
TRIAGE_LONG_PARA_CHARS = 150
TRIAGE_LONG_ITEM_CHARS = 100
TRIAGE_LONG_ITEM_COUNT = 3
DENSE_PARENS_COUNT = 4
OPAQUE_CODE_THRESHOLD = 3
OPAQUE_BARE_LINE_THRESHOLD = 3
OPAQUE_BARE_TOTAL_THRESHOLD = 5

# Style & structural metrics shared with scripts/reply_taste_stats.py.
BOLD_LIST_RE = re.compile(r"^\s*[-*]\s+\*\*[^*\n：:，。！？；（）()0-9]{1,6}\*\*[：:]", re.M)
BOLD_SPAN_RE = re.compile(r"\*\*[^*\n]+\*\*")
HEADING_LINE_RE = re.compile(r"^\s*#{1,6}\s+\S", re.M)
CN_SECTION_LINE_RE = re.compile(r"^\s{0,3}[一二三四五六七八九十]+、\S")
BOOKKEEPING_RE = re.compile(r"已按规则|未改动其他|零改动|全程未|需要说明的是|仅供参考|特此说明")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
WANT_ENGLISH_RE = re.compile(r"用英文|写英文|英文版|翻译成英|in\s+english|english\s+version", re.I)
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
BLOCK_START_RE = re.compile(r"^\s*(?:[-*]|\d+[.)]|#|>\s|<details|\|)")
FULL_SHA_RE = re.compile(r"(?<![0-9a-f/_=:-])[0-9a-f]{40}(?![0-9a-f/_=:-])")
RAW_ABS_PATH_RE = re.compile(r"(?<![\w.~:/-])/(?:[^\s/'\"|;&<>()`$]+/){3,}[^\s/'\"|;&<>()`$]*")

# Table & skip detectors.
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+\s*\|?\s*$")
_DIFF_HEADER_RE = re.compile(r"^(?:diff --git |@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@)", re.M)
_DIFF_PAIR_RE = re.compile(r"^--- \S+\n\+\+\+ \S+", re.M)
_DIFF_LINE_RE = re.compile(r"^(?:diff --git |index [0-9a-f]+\.\.[0-9a-f]+|--- |(?:\+\+\+ )|@@ |[-+])")
_EXPLAINED_CODE_TAIL_RE = re.compile(r"^[ \t]*[（(][^）)\n]*[\u4e00-\u9fff]")
_ERROR_FALLBACK_RE = re.compile(
    r"^\s*(?:⚠️|❌|\[Bridge[^\]]*\][^\n]{0,30}(?:失败|出错|取消|中断|拒绝|超时)"
    r"|本次任务(?:失败|已取消|被中断|执行出错)|任务(?:失败|已取消|被中断|停住了)"
    r"|执行(?:失败|出错)|请求被上游安全策略拒绝|Traceback \(most recent call last\):)",
    re.M,
)


@dataclasses.dataclass(frozen=True)
class Signal:
    """One deterministic readability finding returned by ``triage_reply``."""

    kind: str
    summary: str
    count: int = 1
    samples: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class TableSummary:
    """Summary of visible Markdown tables in a reply."""

    table_count: int = 0
    max_cols: int = 0
    max_avg_cell_chars: float = 0.0
    wide_table_count: int = 0


@dataclasses.dataclass(frozen=True)
class ReplyMetrics:
    """Readability and AI-taste metrics for one reply."""

    chars: int
    jargon: bool
    calque: bool
    zero_hype: bool
    bold_list: bool
    bookkeeping: bool
    multi_paren: bool
    old_address: bool
    english_drift: bool
    long_para: bool
    long_item: bool
    flat_long: bool
    glued_heading: bool
    details: bool
    raw_path_sha: bool
    wide_table: bool
    opaque_codes: bool
    needs_polish: bool
    table_max_cols: int = 0
    table_max_avg_cell: float = 0.0
    long_item_count: int = 0

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class ReplyTriage:
    """Structured triage decision for deciding whether a reply needs a plain-language polish pass."""

    needs_polish: bool
    skipped_reason: str
    chars: int
    signals: tuple[Signal, ...]
    reasons: tuple[str, ...]
    metrics: ReplyMetrics

    def to_dict(self) -> dict:
        return {
            "needs_polish": self.needs_polish,
            "skipped_reason": self.skipped_reason,
            "chars": self.chars,
            "signals": [dataclasses.asdict(sig) for sig in self.signals],
            "reasons": list(self.reasons),
            "metrics": self.metrics.to_dict(),
        }


def _iter_texts(texts: str | Iterable[str | None]) -> tuple[str, ...]:
    if isinstance(texts, str):
        return (texts,)
    return tuple(str(item or "") for item in (texts or ()))


def _replace_fence(text: str, keep_newlines: bool) -> str:
    if keep_newlines:
        return FENCE_RE.sub(lambda match: "\n" * match.group(0).count("\n"), text)
    return FENCE_RE.sub(" ", text)


def strip_code(text: str) -> str:
    """Strip fenced code blocks, inline code, and URLs/links."""
    return LINK_FULL_RE.sub(" ", INLINE_CODE_RE.sub(" ", FENCE_RE.sub(" ", str(text or ""))))


def clean_prose(text: str, *, keep_newlines: bool = False, strip_quotes: bool = True, strip_idents: bool = True) -> str:
    """Strip fenced/inline code, quoted text, links/URLs, paths, and optionally ASCII identifiers."""
    cleaned = _replace_fence(str(text or ""), keep_newlines=keep_newlines)
    cleaned = INLINE_CODE_RE.sub(" ", cleaned)
    if strip_quotes:
        cleaned = QUOTED_RE.sub(" ", cleaned)
    cleaned = LINK_TARGET_RE.sub(" ", cleaned)
    cleaned = PATH_RE.sub(" ", cleaned)
    if strip_idents:
        cleaned = IDENT_RE.sub(" ", cleaned)
    return cleaned


def bad_tone_words(texts: str | Iterable[str | None], check_pressure: bool = False) -> list[str]:
    """Narrow check for old address, hard jargon, and optional pressure words (code/quotes/paths/identifiers exempt)."""
    hits: list[str] = []
    patterns = (OLD_OWNER_RE, HARD_JARGON_RE, *((PRESSURE_RE,) if check_pressure else ()))
    for raw in _iter_texts(texts):
        cleaned = clean_prose(raw)
        for pattern in patterns:
            for match in pattern.finditer(cleaned):
                word = match.group(0)
                if word not in hits:
                    hits.append(word)
    return hits


def plain_word_swaps(texts: str | Iterable[str | None]) -> list[str]:
    """Everyday-speech replacements for stiff jargon, literal calques, and 0/零+failure slogans."""
    swaps: list[str] = []
    for raw in _iter_texts(texts):
        words = clean_prose(raw, keep_newlines=True)
        hype_spans: list[tuple[int, int]] = []
        for match in HYPE_RE.finditer(words):
            hype_spans.append(match.span())
            word = match.group(1)
            instead = "没有断开连接" if word == "断连" else f"没有{word}"
            swaps.append(f"“{match.group(0)}”写“{instead}”")
        if hype_spans:
            chars = list(words)
            for start, end in hype_spans:
                for pos in range(start, end):
                    chars[pos] = " "
            words = "".join(chars)
        for match in PLAIN_RE.finditer(words):
            found = match.group(0)
            swaps.append(f"“{found}”写“{PLAIN_WORDS[found]}”")
    return list(dict.fromkeys(swaps))


def tone_fix(texts: str | Iterable[str | None], check_pressure: bool = False) -> str:
    """Combined refusal guidance for old address, hard jargon, pressure words, and plain-word swaps; '' when clean."""
    bad = bad_tone_words(texts, check_pressure=check_pressure)
    swaps = plain_word_swaps(texts)
    if not bad and not swaps:
        return ""
    parts: list[str] = []
    if bad:
        kind = "禁用的旧称呼、施压词或黑话" if check_pressure else "禁用的旧称呼或黑话"
        parts.append(f"正文带有{kind}（{'、'.join(bad)}），请改成平实的日常中文。")
    if swaps:
        parts.append("换成日常说法：" + "，".join(swaps) + "。")
    return "".join(parts)


def handoff_fix(texts: str | Iterable[str | None], prompt_text: str = "", check_pressure: bool = True) -> str:
    """Guard for task handoffs (lead & butler): jargon/swaps plus overlong (>1000 zi) with jargon or wide-table demand."""
    all_texts = _iter_texts(texts)
    bad = bad_tone_words(all_texts, check_pressure=check_pressure)
    swaps = plain_word_swaps(all_texts)
    body = str(prompt_text or "")
    body_zi = zi_count(body) if body else 0
    wide_hits = list(dict.fromkeys(m.group(0) for m in WIDE_TABLE_DEMAND_RE.finditer(clean_prose(body)))) if body else []
    overstuffed = body_zi > HANDOFF_LONG_ZI and bool(bad or swaps or wide_hits)
    if not bad and not swaps and not overstuffed:
        return ""
    parts: list[str] = []
    if bad:
        kind = "禁用的旧称呼、施压词或黑话" if check_pressure else "禁用的旧称呼或黑话"
        parts.append(f"派活说明带有{kind}（{'、'.join(bad)}），请改成平实的日常中文。")
    if swaps:
        parts.append("换成日常说法：" + "，".join(swaps) + "。")
    if overstuffed:
        reason = (f"同时要求画多维宽表或矩阵表（{'、'.join(wide_hits[:3])}）"
                  if wide_hits else "同时夹带了黑话或生硬词")
        parts.append(
            f"派活正文有 {body_zi} 字（超过 {HANDOFF_LONG_ZI} 字）且{reason}："
            "请精简任务说明，长背景或旧报告直接写文件路径让下游按需读取，不要给下游硬派多维对比表或矩阵表模板。"
        )
    return "".join(parts)


def _bare_codes_per_line(body: str) -> tuple[list[tuple[int, list[str]]], list[str]]:
    """Return per-line bare code hits and all bare code hits (fenced code, URLs, paths, quotes, Tnnn, explained codes exempt)."""
    unwrapped = _INLINE_BARE_UNWRAP_RE.sub(r"\1", body)
    cleaned = _TOPIC_REF_RE.sub(" ", clean_prose(unwrapped, keep_newlines=True, strip_quotes=True, strip_idents=False))
    per_line: list[tuple[int, list[str]]] = []
    total: list[str] = []
    for lineno, line in enumerate(cleaned.split("\n"), 1):
        found = [
            m.group(0)
            for m in BARE_CODE_RE.finditer(line)
            if not _EXPLAINED_CODE_TAIL_RE.match(line[m.end():])
        ]
        if found:
            per_line.append((lineno, found))
            total.extend(found)
    return per_line, total


def report_fix(text: str) -> str:
    """Guidance for a lead's owner-facing report (project_note report=True, project_finish); '' when clean."""
    body = _replace_fence(str(text or ""), keep_newlines=True)
    swaps = plain_word_swaps(body)
    counted = _TOPIC_REF_RE.sub(" ", LINK_TARGET_RE.sub(" ", QUOTED_RE.sub(" ", INLINE_CODE_RE.sub(" 0 ", body))))
    rows: list[str] = []
    details, brackets = 0, 0
    for at, (line, seen) in enumerate(zip(counted.split("\n"), body.split("\n")), 1):
        found = len(_DETAIL_RE.findall(line))
        opened = line.count("（") + line.count("(")
        details += found
        brackets += opened
        if zi_count(seen) > REPORT_LINE_ZI and (found >= REPORT_LINE_DETAILS or opened >= REPORT_LINE_BRACKETS):
            rows.append(f"第 {at} 行 {zi_count(seen)} 字里有 {found} 个编号和数字、{opened} 组括号")

    bare_by_line, bare_all = _bare_codes_per_line(body)
    dense_bare_rows = [
        f"第 {lineno} 行堆了 {len(codes)} 个裸编号（{'、'.join(codes[:4])}{' 等' if len(codes) > 4 else ''}）"
        for lineno, codes in bare_by_line
        if len(codes) >= REPORT_LINE_BARE_CODES
    ]

    parts: list[str] = []
    if rows or details >= REPORT_DETAILS or brackets >= REPORT_BRACKETS:
        where = "；".join(rows) or f"整条有 {details} 个编号和数字、{brackets} 组括号"
        parts.append(
            f"这条塞了太多细账（{where}）。主动发给用户的只写结论、关键变化和下一步：结论单独一行，下面两三条短列表，"
            "每条一句话；部署号、合约号、各档测试数和括号注释留在话题里，写一句“明细在 T12”。"
        )
    if dense_bare_rows or len(bare_all) >= REPORT_BARE_CODES:
        sample_list = list(dict.fromkeys(bare_all))
        where = (
            "；".join(dense_bare_rows)
            or f"整条堆了 {len(bare_all)} 个未解释的裸编号（{'、'.join(sample_list[:5])}{' 等' if len(sample_list) > 5 else ''}）"
        )
        parts.append(
            f"这条不带说明地堆了太多题号或编号（{where}）。面向用户的汇报直接讲出了什么事和怎么处理，"
            "题号和分批明细留在话题里，写一句“明细在 T12”。"
        )
    if swaps:
        parts.append("换成日常说法：" + "，".join(swaps) + "。")
    return "".join(parts)


def match_terms(text: str) -> dict[str, list[str]]:
    """Match jargon, non-hype calques, and 0/零+failure slogans in prose (code and URLs excluded)."""
    prose = strip_code(str(text or ""))
    zero_hype = sorted({m.group(0) for m in HYPE_RE.finditer(prose)})
    calque = sorted({*zero_hype, *(m.group(0) for m in CALQUE_NON_HYPE_RE.finditer(prose))})
    jargon = sorted({m.group(0) for m in JARGON_RE.finditer(prose)})
    return {"jargon": jargon, "calque": calque, "zero_hype": zero_hype}


def english_drift(request: str, reply: str) -> bool:
    """Whether a Chinese request was answered predominantly in English prose."""
    if len(CJK_RE.findall(request)) < 2 or WANT_ENGLISH_RE.search(request):
        return False
    prose = "".join(strip_code(reply).split())
    if len(prose) < 200:
        return False
    return (len(CJK_RE.findall(prose)) / len(prose)) < 0.15 and (len(ASCII_LETTER_RE.findall(prose)) / len(prose)) > 0.50


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def inspect_tables(text: str, include_details: bool = False) -> TableSummary:
    """Inspect Markdown tables for column count and average cell length."""
    cleaned = _replace_fence(str(text or ""), keep_newlines=True)
    if not include_details:
        cleaned = DETAILS_RE.sub(" ", cleaned)
    lines = cleaned.splitlines()
    table_count = 0
    max_cols = 0
    max_avg = 0.0
    wide_count = 0
    idx = 0
    while idx < len(lines) - 1:
        line = lines[idx]
        nxt = lines[idx + 1]
        if "|" in line and _TABLE_SEP_RE.match(nxt):
            header = _split_table_row(line)
            sep = _split_table_row(nxt)
            cols = max(len(header), len(sep))
            if cols >= 2 and abs(len(header) - len(sep)) <= 1:
                data_cells: list[str] = []
                row_idx = idx + 2
                while row_idx < len(lines) and "|" in lines[row_idx] and lines[row_idx].strip():
                    if _TABLE_SEP_RE.match(lines[row_idx]):
                        break
                    cells = _split_table_row(lines[row_idx])
                    cols = max(cols, len(cells))
                    data_cells.extend(re.sub(r"[`*]+", "", cell).strip() for cell in cells)
                    row_idx += 1
                if data_cells:
                    table_count += 1
                    avg_len = sum(len(cell) for cell in data_cells) / len(data_cells)
                    max_cols = max(max_cols, cols)
                    max_avg = max(max_avg, round(avg_len, 1))
                    if cols >= WIDE_TABLE_MIN_COLS or avg_len > WIDE_TABLE_CELL_CHARS:
                        wide_count += 1
                idx = row_idx
                continue
        idx += 1
    return TableSummary(table_count=table_count, max_cols=max_cols, max_avg_cell_chars=max_avg, wide_table_count=wide_count)


def _skip_reason(reply: str) -> str:
    stripped = reply.strip()
    if len(stripped) <= TRIAGE_MIN_CHARS:
        return "short"
    head = "\n".join(stripped.splitlines()[:6])
    if _ERROR_FALLBACK_RE.search(head) or "Traceback (most recent call last):" in stripped:
        non_code_prose = CJK_RE.findall(strip_code(stripped))
        if len(non_code_prose) < 250 or "Traceback (most recent call last):" in stripped:
            return "error_fallback"
    fenced_chars = sum(len(m.group(0)) for m in FENCE_RE.finditer(stripped))
    if fenced_chars / len(stripped) >= 0.70:
        return "code_or_diff"
    if _DIFF_HEADER_RE.search(stripped) or _DIFF_PAIR_RE.search(stripped):
        non_empty = [line for line in stripped.splitlines() if line.strip()]
        if non_empty:
            diff_lines = sum(1 for line in non_empty if _DIFF_LINE_RE.match(line))
            if diff_lines / len(non_empty) >= 0.50:
                return "code_or_diff"
    return ""


def _triage_signals(reply: str) -> tuple[list[Signal], TableSummary, bool, int]:
    """Compute readability signals for a reply (shared between ``triage_reply`` and ``analyze_reply``)."""
    has_details = "<details" in reply.lower()
    visible = DETAILS_RE.sub(" ", _replace_fence(reply, keep_newlines=True))
    tables = inspect_tables(reply, include_details=False)

    signals: list[Signal] = []

    if tables.wide_table_count > 0:
        if tables.max_cols >= WIDE_TABLE_MIN_COLS:
            summary = f"正文含 {tables.max_cols} 列宽表（单元格均长 {tables.max_avg_cell_chars:.0f} 字），建议拆成短列表或收进 <details>"
        else:
            summary = f"正文表格单元格偏长（均长 {tables.max_avg_cell_chars:.0f} 字），建议精简或收进 <details>"
        signals.append(Signal(kind="wide_table", summary=summary, count=tables.wide_table_count))

    prose_clean = clean_prose(visible, keep_newlines=True, strip_quotes=True)
    hype_matches = [m.group(0) for m in HYPE_RE.finditer(prose_clean)]
    if len(hype_matches) >= ZERO_HYPE_THRESHOLD:
        uniq = tuple(dict.fromkeys(hype_matches))
        shown = "、".join(uniq[:4]) + (" 等" if len(uniq) > 4 else "")
        signals.append(Signal(
            kind="zero_hype",
            summary=f"出现 {len(hype_matches)} 处“0/零+故障词”写法（{shown}），建议直接写成“没有报错”等日常说法",
            count=len(hype_matches),
            samples=uniq[:6],
        ))

    non_hype_hits: list[str] = []
    for pattern in (HARD_JARGON_RE, PLAIN_RE, CALQUE_NON_HYPE_RE):
        non_hype_hits.extend(m.group(0) for m in pattern.finditer(prose_clean))
    # Deduplicate overlapping matches by using matched spans on a single merged scan.
    merged_jargon_hits: list[str] = []
    if non_hype_hits:
        merged_re = re.compile(f"{HARD_JARGON_RE.pattern}|{PLAIN_RE.pattern}|{CALQUE_NON_HYPE_RE.pattern}")
        merged_jargon_hits = [m.group(0) for m in merged_re.finditer(prose_clean)]
    if len(merged_jargon_hits) >= JARGON_HIT_THRESHOLD:
        uniq = tuple(dict.fromkeys(merged_jargon_hits))
        shown = "、".join(uniq[:5]) + (" 等" if len(uniq) > 5 else "")
        signals.append(Signal(
            kind="jargon_calque",
            summary=f"出现 {len(merged_jargon_hits)} 处黑话或硬译词（{shown}），建议改成日常大白话",
            count=len(merged_jargon_hits),
            samples=uniq[:6],
        ))

    paras = [p.strip() for p in re.split(r"\n\s*\n", visible) if p.strip()]
    long_paras = [p for p in paras if not BLOCK_START_RE.match(p) and len(p) > TRIAGE_LONG_PARA_CHARS]
    long_items = [line.strip() for line in visible.splitlines() if LIST_ITEM_RE.match(line) and len(line.strip()) > TRIAGE_LONG_ITEM_CHARS]
    if long_paras or len(long_items) >= TRIAGE_LONG_ITEM_COUNT:
        bits = []
        if long_paras:
            bits.append(f"{len(long_paras)} 段超 {TRIAGE_LONG_PARA_CHARS} 字长段落")
        if len(long_items) >= TRIAGE_LONG_ITEM_COUNT:
            bits.append(f"{len(long_items)} 条超 {TRIAGE_LONG_ITEM_CHARS} 字长列表项")
        signals.append(Signal(
            kind="long_block",
            summary=f"正文含 {'、'.join(bits)}，建议拆短或将明细收进 <details>",
            count=len(long_paras) + len(long_items),
        ))

    prose_no_links = LINK_FULL_RE.sub(" ", INLINE_CODE_RE.sub(" ", visible))
    max_parens = max(
        ((line.count("（") + line.count("(")) for line in prose_no_links.splitlines() if line.strip()),
        default=0,
    )
    if not has_details and max_parens >= DENSE_PARENS_COUNT:
        signals.append(Signal(
            kind="dense_parens",
            summary=f"单行括号密集（最多 {max_parens} 组）且未使用 <details> 折叠，建议拆分细节或折叠明细",
            count=max_parens,
        ))

    class_hits = [m.group(0) for m in OPAQUE_CLASS_RE.finditer(prose_clean)]
    bare_by_line, bare_all = _bare_codes_per_line(visible)
    has_dense_bare = any(len(codes) >= OPAQUE_BARE_LINE_THRESHOLD for _, codes in bare_by_line) or len(bare_all) >= OPAQUE_BARE_TOTAL_THRESHOLD
    opaque_hit = len(class_hits) >= OPAQUE_CODE_THRESHOLD or has_dense_bare
    if opaque_hit:
        combined = tuple(dict.fromkeys([*class_hits, *bare_all]))
        shown = "、".join(combined[:5]) + (" 等" if len(combined) > 5 else "")
        signals.append(Signal(
            kind="opaque_codes",
            summary=f"密集出现未解释分类代号或裸题号堆叠（{shown}），建议首次出现补半句说明或把清单放进本地报告",
            count=len(class_hits) + len(bare_all),
            samples=combined[:6],
        ))

    return signals, tables, opaque_hit, len(long_items)


def _analyze_with_signals(text: str, request: str = "") -> tuple[ReplyMetrics, str, tuple[Signal, ...]]:
    reply = str(text or "")
    no_fence = FENCE_RE.sub(" ", reply)
    prose = strip_code(reply)
    terms = match_terms(reply)
    multi_paren = any((para.count("（") + para.count("(")) >= 4 for para in prose.split("\n") if para.strip())
    paras = [p.strip() for p in re.split(r"\n\s*\n", no_fence) if p.strip()]
    long_para = any(len(p) > 120 for p in paras if not BLOCK_START_RE.match(p))
    no_fence_lines = no_fence.splitlines()
    long_items_80 = [line for line in no_fence_lines if LIST_ITEM_RE.match(line) and len(line.strip()) > 80]
    flat_long = len(prose.strip()) >= 250 and not BOLD_SPAN_RE.search(no_fence) and not HEADING_LINE_RE.search(no_fence)
    glued_heading = any(
        LIST_ITEM_RE.match(no_fence_lines[i]) and CN_SECTION_LINE_RE.match(no_fence_lines[i + 1])
        for i in range(len(no_fence_lines) - 1)
    )
    no_links = LINK_FULL_RE.sub(" ", no_fence)
    has_sha = any(
        any(c.isdigit() for c in m.group(0)) and any("a" <= c <= "f" for c in m.group(0))
        for m in FULL_SHA_RE.finditer(no_links)
    )
    has_raw_path = any(len(m.group(0)) >= 45 for m in RAW_ABS_PATH_RE.finditer(no_links))

    signals, tables, opaque_hit, _ = _triage_signals(reply)
    skipped = _skip_reason(reply)
    sig_tuple = () if skipped else tuple(signals)
    needs_polish = bool(sig_tuple)

    metrics = ReplyMetrics(
        chars=len(reply),
        jargon=bool(terms["jargon"]),
        calque=bool(terms["calque"]),
        zero_hype=bool(terms["zero_hype"]),
        bold_list=bool(BOLD_LIST_RE.search(reply)),
        bookkeeping=bool(BOOKKEEPING_RE.search(prose)),
        multi_paren=multi_paren,
        old_address=bool(OLD_OWNER_RE.search(prose)),
        english_drift=english_drift(request, reply),
        long_para=long_para,
        long_item=bool(long_items_80),
        flat_long=flat_long,
        glued_heading=glued_heading,
        details="<details" in reply.lower(),
        raw_path_sha=has_sha or has_raw_path,
        wide_table=tables.wide_table_count > 0,
        opaque_codes=opaque_hit,
        needs_polish=needs_polish,
        table_max_cols=tables.max_cols,
        table_max_avg_cell=tables.max_avg_cell_chars,
        long_item_count=len(long_items_80),
    )
    return metrics, skipped, sig_tuple


def analyze_reply(text: str, request: str = "") -> ReplyMetrics:
    """Compute both historical reply_taste_stats metrics and new structural readability metrics."""
    return _analyze_with_signals(text, request=request)[0]


def triage_reply(text: str, request: str = "") -> ReplyTriage:
    """Decide deterministically whether ``text`` should enter the plain-language polish step."""
    reply = str(text or "")
    metrics, skipped, sig_tuple = _analyze_with_signals(reply, request=request)
    return ReplyTriage(
        needs_polish=bool(sig_tuple),
        skipped_reason=skipped,
        chars=len(reply),
        signals=sig_tuple,
        reasons=tuple(sig.summary for sig in sig_tuple),
        metrics=metrics,
    )
