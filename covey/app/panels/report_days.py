"""用量战报的逐日账本：``<状态目录>/usage-report/days.json`` 一天一行，记这一天的工时、峰值、新开和做完的轮次、用户亲口的话、
有活的话题数和当天最长不停机的一段，外加跨天的两项纪录：最长不停机（``nonstop``）和最长连续跑通（``streak``），以及到最后
一轮结算为止当前连着跑通的轮数和那一轮结束的时刻（``tail``）。

每 15 分钟重算战报时（app/panels/usage_report.py）从读到的近 30 天记录现算这些天的行（``fresh``），和账本里更早的行合起来
写回（``merged``）：读到的窗口里的天以现算的为准，窗口外的天原样留着，所以纪录不用每次冷读归档。个人纪录墙、全历史最长
不停机和连续跑通、工作日和周末的平均都从它来。账本从第一次写它那天的近 30 天记起，更早的不补；数据和战报一样脱敏，只有
日期和数。

口径（app/panels/report_points.py 也照这个算）：

- 不停机：至少一轮在跑算“在转”，两轮之间空不到 GAP 秒不算停（交接常有不到 1 秒的空档，不容忍会把一段切碎）。
- 连续跑通：后端跑过的轮按执行结束的时刻排，做完的连着数，遇到停住了才断；用户主动停的不算断，也不算数。近 30 天的
  记录只是一段：上次写账本时连着的轮数（``tail``）接上结束得比它那一轮晚的轮，所以一段跨过 30 天的连胜照样接着数，
  窗口里早于那一刻的轮已经数过，不再数一遍。账本在 30 天前就断了档（Bridge 停了一个多月）时接不上，从窗口里重新数。
- 用户亲口的话：``Run.said`` 去重，同一句取最早那一轮的建立时刻。"""
from __future__ import annotations

import bisect
import dataclasses
import threading
import time
from pathlib import Path

from covey.app.panels import report_data
from covey.app.panels.report_data import local
from covey.core.state import Unreadable, read_for_write, read_object, write_json

LEDGER = "days.json"
VERSION = 1
GAP = 60  # 秒：两轮之间空不到这么久不算停机。
WINDOW_DAYS = 30  # 现算的天数，同 report_data.PERIODS 里最长的近 30 天。
ROW_FIELDS = ("hours", "busy", "peak", "created", "done", "stopped", "inputs", "topics", "nonstop")
_lock = threading.Lock()  # 账本的读改写：后台重算和“换一张”可能同时写。


def date_of(at) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


def midnight_of(date) -> float:
    """``2026-12-12`` 那天本地零点。"""
    return local(time.mktime(time.strptime(date, "%Y-%m-%d")) + 43200)


def spans(found, now) -> list:
    """各轮跑过的那一段 (开始, 结束, Run)，还在跑的算到 ``now``，按开始排。"""
    found_spans = [(run.start, run.end if run.end is not None else now, run) for run in found.runs if run.start is not None]
    return sorted((item for item in found_spans if item[1] > item[0]), key=lambda item: item[0])


def clip(items, start, end) -> list:
    """``spans`` 截在 [start, end) 里的 (开始, 结束, Run)。"""
    clipped = []
    for s, e, run in items:
        if s >= end:
            break
        if e > start:
            clipped.append((max(s, start), min(e, end), run))
    return clipped


def longest(items, gap=GAP) -> tuple:
    """``items``（按开始排的 (开始, 结束, …)）连成的最长一段：(秒数, 起, 止)；空的是 (0, None, None)。"""
    best, began, reach = (0.0, None, None), None, None
    for s, e, *_ in items:
        if began is None or s - reach >= gap:
            if began is not None and reach - began > best[0]:
                best = (reach - began, began, reach)
            began, reach = s, e
        else:
            reach = max(reach, e)
    if began is not None and reach - began > best[0]:
        best = (reach - began, began, reach)
    return best


def streaks(runs, base=None) -> tuple:
    """连续跑通：(最长, 最长那段最后一轮结束的时刻, 到最后为止当前连着的, 算到的最后一轮结束的时刻)。``runs`` 是后端跑过的
    轮；``base``（账本的 ``tail``）是它 ``at`` 那一刻已经连着的轮数：从它接着数，只数结束得比它晚的轮。"""
    since, current = (base["at"], base["count"]) if base else (float("-inf"), 0)
    settled = sorted((run for run in runs if run.counted and run.end is not None and run.end > since
                      and run.ended in ("done", "stopped")), key=lambda run: run.end)
    best, best_at = (current, since) if current else (0, None)
    last_at = since if base else None
    for run in settled:
        current = current + 1 if run.ended == "done" else 0
        last_at = run.end
        if current > best:
            best, best_at = current, run.end
    return best, best_at, current, last_at


def said_times(found) -> list:
    """用户亲口的话：每句（``Run.said`` 去重）最早那一轮的建立时刻，从早到晚。"""
    first = {}
    for run in found.runs:
        if run.said and run.created is not None:
            first[run.said] = min(first.get(run.said, run.created), run.created)
    return sorted(first.values())


def count_in(times, start, end) -> int:
    """排好序的 ``times`` 里落在 [start, end) 的个数。"""
    return bisect.bisect_left(times, end) - bisect.bisect_left(times, start)


def row_of(items, tasks, inputs, midnight, now) -> dict:
    """``midnight`` 那天的一行（``ROW_FIELDS``）；今天截到 ``now``。``tasks`` 是这天新开、后端跑过的轮。"""
    end = min(local(midnight, 1), now)
    day = clip(items, midnight, end)
    lines = report_data.sweep([(s, e) for s, e, _ in day], midnight, end, [midnight])
    return {"hours": round(sum(e - s for s, e, _ in day) / 3600, 3), "busy": round(lines["busy"] / 3600, 3),
            "peak": lines["peak"], "created": len(tasks), "done": sum(run.ended == "done" for run in tasks),
            "stopped": sum(run.ended == "stopped" for run in tasks), "inputs": count_in(inputs, midnight, end),
            "topics": len({run.topic for _, _, run in day if run.topic}), "nonstop": round(longest(day)[0] / 3600, 3)}


def fresh(found, now, tail=None) -> dict:
    """读到的近 WINDOW_DAYS 天现算的账本：每天一行，加上这段时间里的最长不停机、最长连续跑通和当前连着的（``tail``）。
    ``tail``：账本里存的那个，结束时刻在窗口里（窗口里比它晚结束的轮都读到了）才接着它数。"""
    items, inputs, by_day = spans(found, now), said_times(found), {}
    for run in found.runs:
        if run.counted and run.created is not None:
            by_day.setdefault(date_of(run.created), []).append(run)
    rows, midnight = {}, local(now, 1 - WINDOW_DAYS)
    while midnight < now:
        date = date_of(midnight + 43200)
        rows[date] = row_of(items, by_day.get(date, []), inputs, midnight, now)
        midnight = local(midnight, 1)
    seconds, began, reach = longest(items)
    joined = tail if tail is not None and tail["at"] >= local(now, 1 - WINDOW_DAYS) else None
    best, best_at, current, last_at = streaks(found.runs, joined)
    return {"v": VERSION, "rows": rows,
            "nonstop": {"hours": round(seconds / 3600, 3), "from": round(began), "to": round(reach)} if began else None,
            "streak": {"count": best, "at": round(best_at)} if best_at else None,
            # 不取整：接着数时比的是轮结束的时刻，取整会把同一秒里结束的那轮再数一遍。
            "tail": {"count": current, "at": last_at} if last_at is not None else None}


def numbers(value, keys) -> bool:
    """``value`` 是不是一个 ``keys`` 都是数的 dict。"""
    return isinstance(value, dict) and all(isinstance(value.get(key), (int, float)) and not isinstance(value.get(key), bool)
                                           for key in keys)


def parsed(data) -> dict:
    """账本 ``data`` 里能用的：字段齐、类型对的行和纪录，别的不要。"""
    rows = data.get("rows") if isinstance(data.get("rows"), dict) else {}
    nonstop, streak, tail = data.get("nonstop"), data.get("streak"), data.get("tail")
    return {"v": VERSION, "rows": {date: {key: row[key] for key in ROW_FIELDS} for date, row in rows.items()
                                   if numbers(row, ROW_FIELDS)},
            "nonstop": nonstop if numbers(nonstop, ("hours", "from", "to")) else None,
            "streak": streak if numbers(streak, ("count", "at")) else None,
            "tail": tail if numbers(tail, ("count", "at")) else None}


def merged(stored, current) -> dict:
    """``stored``（``read``）和 ``current``（``fresh``，从 ``stored`` 的 ``tail`` 接着数的）合起来：现算的天盖过账本里的同一天，
    纪录取大的那个，当前连着的用现算的。"""
    def bigger(key, field):
        found = [value for value in (stored[key], current[key]) if value is not None]
        return max(found, key=lambda value: value[field]) if found else None

    rows = {**stored["rows"], **current["rows"]}
    return {"v": VERSION, "rows": dict(sorted(rows.items())), "nonstop": bigger("nonstop", "hours"),
            "streak": bigger("streak", "count"), "tail": current["tail"]}


def attach(folder, found, now):
    """``found`` 带上合好的账本（report_data ``Scan.ledger``）：``folder``（``<状态目录>/usage-report``）里存的加上现算的。
    只读：读不出就只有现算的近 30 天。"""
    stored = parsed(read_object(Path(folder) / LEDGER))
    return dataclasses.replace(found, ledger=merged(stored, fresh(found, now, stored["tail"])))


def keep(folder, found, now, log) -> report_data.Scan:
    """``attach`` 并把合好的账本写回 ``folder``。账本在却读不出时不写（不拿近 30 天盖掉更早的行），记一行日志，这一次
    只用现算的。"""
    path = Path(folder) / LEDGER
    with _lock:
        try:
            stored = parsed(read_for_write(path))
        except Unreadable as exc:
            log(f"usage report ledger not written: {exc}")
            return dataclasses.replace(found, ledger=merged(parsed({}), fresh(found, now)))
        ledger = merged(stored, fresh(found, now, stored["tail"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, ledger)
    return dataclasses.replace(found, ledger=ledger)
