"""用量战报 v2 的 36 套视觉母题：元数据（assets/usage_report/v2/motifs.json）、四维确定性种子和防重抽签。

种子是 32 位 FNV-1a 按 UTF-8 字节算 ``owner_seed|period|date_key|nonce``（``seed``）：同一个人、同一期、同一天、同一次重抽，
永远是同一个数。由它起一个 mulberry32 序列（``stream``），依次抽母题、配色变体、图上短句和发群配文；网页照同样的两步
（assets/usage_report/v2/registry.js 的 ``kit.seed``、``kit.stream``）能算出同样的数。

抽母题（``draw``）按五期分别加权（日报、近 7 天周报、近 30 天、近 90 天和全部各自有权重），先按这一期的数据筛掉
缺必需指标或不满最小天数的母题（``eligible``，口径与共享 registry.js、网页一致），再排开最近 RECENT 次抽过的母题
和上一次的同系列；排完一个不剩就放宽（先放宽系列，再放宽最近几次）。36 套里排开 10 套、再排开一个系列，至少还剩
17 套可抽。只用标准库。"""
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

    def weight(self, period) -> float:
        return self.weights[PERIODS.index(period if period in PERIODS else "weekly_7d")]


@functools.lru_cache(maxsize=1)
def catalog() -> tuple:
    """36 套母题，按文件里的顺序（m01 到 m36）；每套必须齐备五期权重，缺键读入即报错。"""
    data = json.loads((ASSETS / "motifs.json").read_text(encoding="utf-8"))
    return tuple(Motif(id=m["id"], series=m["series"], name=m["name"], summary=m["summary"],
                       weights=tuple(float(m["weights"][period]) for period in PERIODS),
                       variants=int(m["variants"]),
                       requires=tuple(m.get("requires", ())),
                       min_days=int(m.get("minDays", 0)))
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


def eligible(motif, period, figures=None) -> bool:
    """``motif`` 在 ``period`` 和这一期数据 ``figures`` 下是否合格（与 registry.js、usageReportV2.ts 口径一致）。"""
    if motif.weight(period) <= 0:
        return False
    if figures is None:
        return True
    metrics = figures["metrics"]
    days = figures["series"]["days"]
    hidden = set(figures["hidden"])
    coverage = figures.get("coverage") or {}
    if motif.min_days > 1 and (period == "daily" or int(metrics["days"] or 0) < motif.min_days or len(days) < motif.min_days):
        return False
    for req in motif.requires:
        if req in hidden:
            return False
        cov = coverage.get(req)
        if isinstance(cov, dict) and cov.get("level") == "off":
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
    return True


def draw(period, numbers, recent=(), last_series="", figures=None) -> tuple:
    """抽一套母题和它的配色变体：(Motif, 变体号)。``numbers`` 是 ``stream`` 的序列（用掉两个数），``recent`` 最近抽过的
    母题 id，``last_series`` 上一次的系列，``figures`` 是这一期的数据（传入时先筛掉缺指标或不满天数的母题）。"""
    pool = [motif for motif in catalog() if eligible(motif, period, figures)] or list(catalog())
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
