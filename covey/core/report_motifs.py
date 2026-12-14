"""用量战报 v2 的 44 套视觉母题（42 套在役，m20/m22 已从抽签池收起）：元数据（assets/usage_report/v2/motifs.json）、四维确定性种子和防重抽签。

种子是 32 位 FNV-1a 按 UTF-8 字节算 ``owner_seed|period|date_key|nonce``（``seed``）：同一个人、同一期、同一天、同一次重抽，
永远是同一个数。由它起一个 mulberry32 序列（``stream``），依次抽母题、配色变体、图上短句和发群配文；网页照同样的两步
（assets/usage_report/v2/registry.js 的 ``kit.seed``、``kit.stream``）能算出同样的数。

抽母题（``draw``）按五期分别加权（日报、近 7 天周报、近 30 天、近 90 天和全部各自有权重），先按这一期的数据筛掉
已收起、缺必需指标或不满最小天数的母题（``eligible``，口径与共享 registry.js、网页一致），再排开最近 RECENT 次抽过的母题
和上一次的同系列；排完一个不剩就放宽（先放宽系列，再放宽最近几次）。42 套在役里排开 10 套、再排开一个系列，至少还剩
21 套可抽。只用标准库。"""
from __future__ import annotations

import dataclasses
import functools
import json
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "usage_report" / "v2"
PERIODS = ("daily", "weekly_7d", "rolling_30d", "rolling_90d", "all")
RECENT = 10  # 避开最近几次抽过的母题。
FALLBACK = "m01"  # 同 registry.js 的 FALLBACK：抽中的母题还没有模板时用它画。


@dataclasses.dataclass(frozen=True)
class Motif:
    id: str
    series: str
    name: str
    summary: str
    weights: tuple  # 按 PERIODS 的顺序：日报、近 7 天周报、近 30 天、近 90 天和全部的抽签权重。
    variants: int  # 配色变体有几组，变体号从 0 数。
    requires: tuple = ()  # 这一套必须具备的指标或跨天条件（motifs.json 的 requires）。
    min_days: int = 0  # 至少需要几天（motifs.json 的 minDays，没配是 0）。
    retired: bool = False  # True 时移出抽签池，仅保留文件与直接渲染兼容。

    def weight(self, period) -> float:
        return self.weights[PERIODS.index(period if period in PERIODS else "weekly_7d")]


@functools.lru_cache(maxsize=1)
def catalog() -> tuple:
    """44 套母题，按文件里的顺序（m01 到 m44，含 m20/m22 收起项）；每套必须齐备五期权重，缺键读入即报错。"""
    data = json.loads((ASSETS / "motifs.json").read_text(encoding="utf-8"))
    return tuple(Motif(id=m["id"], series=m["series"], name=m["name"], summary=m["summary"],
                       weights=tuple(float(m["weights"][period]) for period in PERIODS),
                       variants=int(m["variants"]),
                       requires=tuple(m.get("requires", ())),
                       min_days=int(m.get("minDays", 0)),
                       retired=bool(m.get("retired", False)))
                 for m in data["motifs"])


@functools.lru_cache(maxsize=1)
def series_names() -> dict:
    """系列的 id 到中文名。"""
    data = json.loads((ASSETS / "motifs.json").read_text(encoding="utf-8"))
    return {entry["id"]: entry["name"] for entry in data["series"]}


def by_id(motif_id) -> Motif | None:
    return next((motif for motif in catalog() if motif.id == motif_id), None)


def painted(motif_id) -> Motif:
    """图上实际画的那套：抽中的 ``motifs/<id>.js`` 还没有时，registry.js 落到 FALLBACK 画，跟用户说母题也得说这套。"""
    return by_id(motif_id if (ASSETS / "motifs" / f"{motif_id}.js").is_file() else FALLBACK)


def fnv1a32(text) -> int:
    """32 位 FNV-1a，按 UTF-8 字节。"""
    value = 0x811C9DC5
    for byte in str(text).encode("utf-8"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return value


def seed(owner_seed, period, date_key, nonce) -> int:
    """四维种子：``owner_seed|period|date_key|nonce``。"""
    return fnv1a32(f"{owner_seed}|{period}|{date_key}|{nonce}")


def stream(value):
    """mulberry32：从 32 位种子起的 [0, 1) 序列，逐位对得上网页里 Math.imul 的写法。"""
    state = value & 0xFFFFFFFF
    while True:
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = ((state ^ (state >> 15)) * (state | 1)) & 0xFFFFFFFF
        t ^= (t + ((t ^ (t >> 7)) * (t | 61))) & 0xFFFFFFFF
        yield ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296


def _has_key(key, hidden, coverage) -> bool:
    if key in hidden:
        return False
    cov = coverage.get(key)
    return not (isinstance(cov, dict) and cov.get("level") == "off")


def eligible(motif, period, figures=None) -> bool:
    """``motif`` 在 ``period`` 和这一期数据 ``figures`` 下是否合格（与 registry.js、usageReportV2.ts 口径一致）。"""
    if motif.retired or motif.weight(period) <= 0:
        return False
    if figures is None:
        return True
    metrics = figures["metrics"]
    series = figures["series"]
    days = series["days"]
    hidden = set(figures["hidden"])
    coverage = figures.get("coverage") or {}
    if motif.min_days > 1 and (period == "daily" or int(metrics["days"] or 0) < motif.min_days or len(days) < motif.min_days):
        return False
    for req in motif.requires:
        if not _has_key(req, hidden, coverage):
            return False
        if req == "multi_day":
            if period == "daily" or int(metrics["days"] or 0) < 2 or len(days) < 2:
                return False
        elif req == "leverage":
            if not (float(metrics.get("owner_inputs") or 0) >= 3 and float(metrics.get("minutes_per_input") or 0) > 0):
                return False
        elif req == "nonstop":
            nonstop = metrics.get("nonstop")
            floor = 6 if period == "daily" else 12
            if not (isinstance(nonstop, dict) and float(nonstop.get("hours") or 0) >= floor):
                return False
        elif req == "hands":
            hands = metrics.get("hands")
            if not (isinstance(hands, dict) and float(hands.get("commands") or 0) > 0):
                return False
        elif req == "tokens":
            tokens = metrics.get("tokens")
            if not (isinstance(tokens, dict) and float(tokens.get("input") or 0) > 0):
                return False
        elif req == "book":
            book = metrics.get("book")
            if not (isinstance(book, dict) and float(book.get("days") or 0) >= 2 and float(book.get("rounds") or 0) > 0):
                return False
        elif req == "sleep":
            sleep = metrics.get("sleep")
            sleeps = metrics.get("sleeps") or ()
            has_one = isinstance(sleep, dict) and float(sleep.get("ai_hours") or 0) > 0
            has_many = any(isinstance(item, dict) and float(item.get("ai_hours") or 0) > 0 for item in sleeps)
            if not (has_one or has_many):
                return False
        elif req == "model_shifts":
            ms = metrics.get("model_shifts")
            m_days = (series.get("models") or {}).get("days") if isinstance(series.get("models"), dict) else None
            has_story = isinstance(ms, dict) and (bool(ms.get("swaps")) or bool(ms.get("week_shift")) or bool(ms.get("current")))
            if not (has_story and isinstance(m_days, list) and len(m_days) >= 2):
                return False
        elif req == "milestones":
            milestones = metrics.get("milestones")
            if not (isinstance(milestones, list) and len(milestones) > 0):
                return False
        elif req == "record_board":
            has_wall = _has_key("record_wall", hidden, coverage) and bool(metrics.get("record_wall"))
            has_rec = _has_key("records", hidden, coverage) and bool(metrics.get("records"))
            has_near = _has_key("near_records", hidden, coverage) and bool(metrics.get("near_records"))
            if not (has_wall or has_rec or has_near):
                return False
        elif req == "first_day":
            fd = metrics.get("first_day")
            if not (isinstance(fd, dict) and bool(fd.get("date"))):
                return False
        elif req == "checkup":
            if float(metrics.get("done") or 0) < 10 and float(metrics.get("created") or 0) < 10:
                return False
            ag = metrics.get("agree")
            ps = metrics.get("pass_streak")
            sl = metrics.get("sleep")
            has_agree = _has_key("agree", hidden, coverage) and isinstance(ag, dict) and float(ag.get("counted") or 0) >= 3
            ps_val = 0.0
            if isinstance(ps, dict):
                ps_key = "record" if period == "all" else "best_in_period"
                ps_val = float(ps.get(ps_key) or 0)
            has_pass = _has_key("pass_streak", hidden, coverage) and ps_val >= 10
            has_sleep = _has_key("sleep", hidden, coverage) and isinstance(sl, dict) and float(sl.get("ai_hours") or 0) >= 1
            if not (has_agree or has_pass or has_sleep):
                return False
            rows = int(has_agree) + int(has_pass) + int(has_sleep)
            rp = metrics.get("reply")
            if _has_key("reply", hidden, coverage) and isinstance(rp, dict) and float(rp.get("count") or 0) >= 3:
                rows += 1
            if _has_key("night_hours", hidden, coverage) and float(metrics.get("night_hours") or 0) > 0:
                rows += 1
            if _has_key("deep_think_share", hidden, coverage) and float(metrics.get("deep_think_share") or 0) > 0:
                rows += 1
            if (_has_key("leverage", hidden, coverage) and float(metrics.get("owner_inputs") or 0) >= 3
                    and float(metrics.get("minutes_per_input") or 0) > 0):
                rows += 1
            if rows < 3:
                return False
        elif req == "titles":
            titles = figures.get("titles")
            if not (isinstance(titles, list) and len(titles) >= 1):
                return False
        elif req == "ticker":
            wow = metrics.get("wow")
            wow_hours = wow.get("hours") if isinstance(wow, dict) else None
            has_wow = (_has_key("wow", hidden, coverage) and isinstance(wow_hours, dict)
                       and wow_hours.get("change") is not None)
            tk = metrics.get("tokens")
            has_tok = _has_key("tokens", hidden, coverage) and isinstance(tk, dict) and float(tk.get("input") or 0) > 0
            if not (has_wow or has_tok):
                return False
    return True


def draw(period, numbers, recent=(), last_series="", figures=None) -> tuple:
    """抽一套母题和它的配色变体：(Motif, 变体号)。``numbers`` 是 ``stream`` 的序列（用掉两个数），``recent`` 最近抽过的
    母题 id，``last_series`` 上一次的系列，``figures`` 是这一期的数据（传入时先筛掉已收起、缺指标或不满天数的母题）。"""
    active = [motif for motif in catalog() if not motif.retired]
    pool = [motif for motif in active if eligible(motif, period, figures)] or active or list(catalog())
    fresh = [motif for motif in pool if motif.id not in recent] or pool
    apart = [motif for motif in fresh if motif.series != last_series] or fresh
    left = next(numbers) * sum(motif.weight(period) for motif in apart)
    chosen = apart[-1]  # 浮点累减到最后也没小于 0 时落在最后一套。
    for motif in apart:
        left -= motif.weight(period)
        if left < 0:
            chosen = motif
            break
    return chosen, min(int(next(numbers) * chosen.variants), chosen.variants - 1)
