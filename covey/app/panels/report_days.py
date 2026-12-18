"""用量战报的逐日记录：``<状态目录>/usage-report/days.json`` 一天一行，记这一天的工时、峰值、新开和做完的轮次、用户亲口的话、
有活的话题数、当天最长不停机的一段和这一天结算的轮连续跑通的样子（``pass``），外加跨天的两项纪录：最长不停机（``nonstop``）
和最长连续跑通（``streak``，老记录留下的底是 ``streak_floor``），以及按这些行算出的现在连着跑通的轮数（``current``：只是写
出来看的，读时不用）。第 2 版每行再记凌晨 0–7 点的工时（``night``）、高思考档的工时（``deep``）、这天新开的轮报了的 Token
（``tokens``：输入含缓存、其中缓存、输出）和没报的轮数（``untracked``）、各公开模型的新开轮数和工时（``models``：
{名字: [轮数, 小时]}，名字照 app/panels/report_data.py ``model_of``）、动手计数（``hands``）和没记的轮数
（``hands_untracked``）。一天里一轮都没报的，``tokens``、``hands`` 是 null，不写 0；第 1 版留下、记录里已经找不回来的老行，
这几列也是 null，不补不插值。

每 15 分钟重算战报时（app/panels/usage_report.py）从读到的记录现算近 WINDOW_DAYS 天的行（``fresh``），和账本里更早的行
合起来写回（``merged``）：窗口里的天以现算的为准，窗口外的天原样留着，所以纪录、里程碑、模型换班这些跨几十天的看点不用
每次把全部历史按天重切。账本是老版本写的（``VERSION`` 变了，或还没有账本）时，从最早有记录的那天起整本重算一次（回补，
``filled`` 记从哪天补起），以后照旧增量。数据和战报一样脱敏，只有日期、数和公开的模型名。

口径（app/panels/report_points.py 也照这个算）：

- 归属：新开、做完、停住、Token、模型轮数、动手计数按这一轮的建立日期；工时、凌晨、高思考、模型工时、峰值、话题数、
  不停机按跑的那一段切到各天（跨零点的轮两天各算一截）；连续跑通按执行结束的那天。
- 不停机：至少一轮在跑算“在转”，两轮之间空不到 GAP 秒不算停（交接常有不到 1 秒的空档，不容忍会把一段切碎）。
- 连续跑通：后端跑过的轮按执行结束的时刻（同一时刻按任务号）排，做完的连着数，遇到停住了才断；用户主动停的不算断，也不
  算数，还在等回答的轮也先不算。每天一行 ``pass``（``passes``）记这一天结算的轮：第一次停住之前连着做完的、停住过没有、
  最后一次停住之后连着做完的和停住之间最长的一段。当前连着的和全历史最长都按日期把各天的 ``pass`` 接起来数
  （``streaks``），所以一段跨过 30 天的连胜照样接着数；窗口里的天每次重算，一轮等回答后答了继续（算做完）或中断
  （算停住），补录了一轮，下一次重算就改过来，不会把当时的数写死。没有 ``pass`` 的老行和账本断档的日子（Bridge 停了
  一个多月，账本没写到）接不上，从下一天重新数。
- 用户亲口的话：``Run.said`` 去重，同一句取最早那一轮的建立时刻。"""
from __future__ import annotations

import bisect
import dataclasses
import datetime
import threading
import time
from pathlib import Path

from covey.app.panels import report_data
from covey.app.panels.report_data import local
from covey.core.state import Unreadable, read_for_write, read_object, write_json

LEDGER = "days.json"
VERSION = 2  # 每行多了第 2 版的几列：老账本整本回补一次。
GAP = 60  # 秒：两轮之间空不到这么久不算停机。
WINDOW_DAYS = 30  # 每次现算的天数，同 report_data.PERIODS 里最长的近 30 天。
ROW_FIELDS = ("hours", "busy", "peak", "created", "done", "stopped", "inputs", "topics", "nonstop")  # 第 1 版起每行都有
TOKEN_PARTS = ("input", "cache", "output")
HAND_PARTS = ("commands", "failed", "edits", "files", "subagents")  # report_data.HANDS 的次序，用战报上的叫法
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


def by_day(items, midnights, now) -> list:
    """``spans`` 切到 ``midnights``（相邻各天的本地零点）的各天：每天一串 (开始, 结束, Run)，仍按开始排；跨零点的轮两天
    各算一截，最后一天截到 ``now``。"""
    found = [[] for _ in midnights]
    for s, e, run in items:
        n = max(0, bisect.bisect_right(midnights, s) - 1)
        while n < len(midnights) and midnights[n] < e:
            top = midnights[n + 1] if n + 1 < len(midnights) else min(local(midnights[n], 1), now)
            if min(e, top) > max(s, midnights[n]):
                found[n].append((max(s, midnights[n]), min(e, top), run))
            n += 1
    return found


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


def passes(runs) -> dict:
    """``runs`` 里结算了的轮（后端跑过、做完或停住了）按 (执行结束的时刻, 任务号) 排着数连续跑通：第一次停住之前连着做完的
    （``head``）、停住过没有（``cut``）、最后一次停住之后连着做完的（``tail``）、停住之后的各段里最长的（``best``），各带那段
    最后一轮结束的时刻（``*_at``，没有是 None）。没停住过的，全在 ``head`` 里。"""
    settled = sorted((run for run in runs if run.counted and run.end is not None and run.ended in ("done", "stopped")),
                     key=lambda run: (run.end, run.number))
    found = {"head": 0, "head_at": None, "cut": False, "tail": 0, "tail_at": None, "best": 0, "best_at": None}
    for run in settled:
        if run.ended == "stopped":
            found.update(cut=True, tail=0, tail_at=None)
        elif not found["cut"]:
            found.update(head=found["head"] + 1, head_at=round(run.end))
        else:
            found.update(tail=found["tail"] + 1, tail_at=round(run.end))
            if found["tail"] > found["best"]:
                found.update(best=found["tail"], best_at=round(run.end))
    return found


def streaks(rows) -> tuple:
    """逐日账本的行 ``rows``（日期 -> 行）接起来的连续跑通：(全历史最长, 它最后一轮结束的时刻, 现在连着的)；没有是 (0, None, 0)。
    没有 ``pass`` 的行和前一行不是前一天的行接不上：从它重新数。"""
    best, best_at, current, last = 0, None, 0, None
    for date, row in sorted(rows.items()):
        day = row["pass"]
        if day is None or last is None or date != next_date(last):
            current = 0
        last = date
        if day is None:
            continue
        if day["head"]:
            current += day["head"]
            if current > best:
                best, best_at = current, day["head_at"]
        if day["cut"]:
            if day["best"] > best:
                best, best_at = day["best"], day["best_at"]
            current = day["tail"]
    return best, best_at, current


def next_date(date) -> str:
    """``2026-12-12`` 的下一天。"""
    return (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat()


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


def row_of(day, tasks, inputs, midnight, end, ended) -> dict:
    """``midnight`` 那天的一行（``ROW_FIELDS``、第 2 版的几列和 ``pass``），算到 ``end``（今天是现在）。``day`` 是这天跑的
    那几段（``by_day``），``tasks`` 是这天新开、后端跑过的轮，``ended`` 是这天执行结束的轮。"""
    lines = report_data.sweep([(s, e) for s, e, _ in day], midnight, end, [midnight])
    dawn = local(midnight, 0, report_data.NIGHT_END)
    tracked = [run.tokens for run in tasks if run.tokens is not None]
    handed = [run.hands for run in tasks if run.hands is not None]
    models = {}
    for run in tasks:
        models.setdefault(run.model, [0, 0.0])[0] += 1
    for s, e, run in day:
        models.setdefault(run.model, [0, 0.0])[1] += (e - s) / 3600
    return {"hours": round(sum(e - s for s, e, _ in day) / 3600, 3), "busy": round(lines["busy"] / 3600, 3),
            "peak": lines["peak"], "created": len(tasks), "done": sum(run.ended == "done" for run in tasks),
            "stopped": sum(run.ended == "stopped" for run in tasks), "inputs": count_in(inputs, midnight, end),
            "topics": len({run.topic for _, _, run in day if run.topic}), "nonstop": round(longest(day)[0] / 3600, 3),
            "night": round(sum(min(e, dawn) - s for s, e, _ in day if s < dawn) / 3600, 3),
            "deep": round(sum(e - s for s, e, run in day if run.effort in report_data.DEEP_EFFORTS) / 3600, 3),
            "tokens": dict(zip(TOKEN_PARTS, (sum(part) for part in zip(*tracked)))) if tracked else None,
            "untracked": len(tasks) - len(tracked),
            "models": {name: [rounds, round(hours, 3)] for name, (rounds, hours) in sorted(models.items())},
            "hands": dict(zip(HAND_PARTS, (sum(part) for part in zip(*handed)))) if handed else None,
            "hands_untracked": len(tasks) - len(handed),
            "pass": passes(ended)}


def fresh(found, now, since=None) -> dict:
    """读到的记录现算的账本：近 WINDOW_DAYS 天每天一行，``since``（``2026-10-17``，回补时是最早有记录的那天）更早时从那天起；
    加上读到的记录里的最长不停机（纪录要和账本合起来才算：``merged``）。"""
    items, inputs, by_created, by_end = spans(found, now), said_times(found), {}, {}
    for run in found.runs:
        if run.counted and run.created is not None:
            by_created.setdefault(date_of(run.created), []).append(run)
        if run.end is not None:
            by_end.setdefault(date_of(run.end), []).append(run)
    first = local(now, 1 - WINDOW_DAYS)
    if since:
        first = min(first, midnight_of(since))
    midnights = [first]
    while (midnight := local(first, len(midnights))) < now:
        midnights.append(midnight)
    rows = {}
    for midnight, day in zip(midnights, by_day(items, midnights, now)):
        date = date_of(midnight + 43200)
        rows[date] = row_of(day, by_created.get(date, []), inputs, midnight, min(local(midnight, 1), now),
                            by_end.get(date, []))
    seconds, began, reach = longest(items)
    return {"v": VERSION, "rows": rows,
            "nonstop": {"hours": round(seconds / 3600, 3), "from": round(began), "to": round(reach)} if began else None,
            "since": first, "filled": since or None}


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def numbers(value, keys) -> bool:
    """``value`` 是不是一个 ``keys`` 都是数的 dict。"""
    return isinstance(value, dict) and all(number(value.get(key)) for key in keys)


def pass_of(value) -> dict | None:
    """一行的 ``pass``（``passes``）：字段齐、类型对时是它，否则 None（这一天接不上）。"""
    keys = ("head", "head_at", "cut", "tail", "tail_at", "best", "best_at")
    if not numbers(value, ("head", "tail", "best")) or not isinstance(value.get("cut"), bool):
        return None
    if any(value.get(key) is not None and not numbers(value, (key,)) for key in ("head_at", "tail_at", "best_at")):
        return None
    return {key: value.get(key) for key in keys}


def stored_row(row) -> dict:
    """账本里存的一行（``ROW_FIELDS`` 都是数）：第 2 版的几列没有（第 1 版的行）或格式不对时是 None，不当 0；``models`` 里
    格式不对的那个模型不要。"""
    models = row.get("models")
    return {**{key: row[key] for key in ROW_FIELDS},
            **{key: row[key] if number(row.get(key)) else None for key in ("night", "deep", "untracked", "hands_untracked")},
            "tokens": {key: row["tokens"][key] for key in TOKEN_PARTS} if numbers(row.get("tokens"), TOKEN_PARTS) else None,
            "hands": {key: row["hands"][key] for key in HAND_PARTS} if numbers(row.get("hands"), HAND_PARTS) else None,
            "models": {name: list(pair) for name, pair in models.items()
                       if isinstance(pair, list) and len(pair) == 2 and all(number(part) for part in pair)}
            if isinstance(models, dict) else None,
            "pass": pass_of(row.get("pass"))}


def parsed(data) -> dict:
    """账本 ``data`` 里能用的：字段齐、类型对的行和纪录，别的不要；``v`` 是它是哪一版写的（没写是 0）。一本还没有 ``pass`` 的
    老账本，它的最长连续跑通从行里接不回来，记成 ``streak_floor``，以后一直留作底（不然升级后头一次重算，窗口里接不全的那段
    会把纪录算小）。"""
    rows = data.get("rows") if isinstance(data.get("rows"), dict) else {}
    nonstop, streak = data.get("nonstop"), data.get("streak")
    streak = streak if numbers(streak, ("count", "at")) else None
    older = not any(isinstance(row, dict) and "pass" in row for row in rows.values())
    floor = streak if older else data.get("streak_floor")
    return {"v": data["v"] if type(data.get("v")) is int else 0,
            "rows": {date: stored_row(row) for date, row in rows.items() if numbers(row, ROW_FIELDS)},
            "nonstop": nonstop if numbers(nonstop, ("hours", "from", "to")) else None,
            "streak": streak, "streak_floor": floor if numbers(floor, ("count", "at")) else None,
            "filled": data["filled"] if isinstance(data.get("filled"), str) else None}


def merged(stored, current) -> dict:
    """``stored``（``parsed``）和 ``current``（``fresh``）合起来：现算的天盖过账本里的同一天，最长不停机取大的那个；最长连续跑通
    和现在连着的（``current``）按合好的行重新接（``streaks``）。存着的最长连续跑通只在它结束在窗口之前时留作底（那几天不再
    重算），结束在窗口里的以重算的为准：一轮后来改成停住，纪录跟着改；没有 ``pass`` 的老账本的纪录（``streak_floor``）也留作底。"""
    found = [value for value in (stored["nonstop"], current["nonstop"]) if value is not None]
    rows = dict(sorted({**stored["rows"], **current["rows"]}.items()))
    best, best_at, now_on = streaks(rows)
    streak = {"count": best, "at": best_at} if best_at is not None else None
    before = stored["streak"] if stored["streak"] is not None and stored["streak"]["at"] < current["since"] else None
    for kept in (before, stored["streak_floor"]):
        if kept is not None and (streak is None or kept["count"] > streak["count"]):
            streak = kept
    return {"v": VERSION, "rows": rows, "nonstop": max(found, key=lambda value: value["hours"]) if found else None,
            "streak": streak, "streak_floor": stored["streak_floor"], "current": now_on,
            "filled": current["filled"] or stored["filled"]}


def since_of(stored, found) -> str | None:
    """这次现算从哪天起：账本是这一版写的只算近 WINDOW_DAYS 天（None）；老版本写的、还没有的，从最早有记录的那天起整本回补。"""
    return None if stored["v"] == VERSION else found.first or None


def attach(folder, found, now):
    """``found`` 带上合好的账本（report_data ``Scan.ledger``）：``folder``（``<状态目录>/usage-report``）里存的加上现算的。
    只读：读不出就只有现算的；账本是老版本的，在内存里回补，不写回。"""
    stored = parsed(read_object(Path(folder) / LEDGER))
    return dataclasses.replace(found, ledger=merged(stored, fresh(found, now, since_of(stored, found))))


def keep(folder, found, now, log) -> report_data.Scan:
    """``attach`` 并把合好的账本写回 ``folder``。账本在却读不出时不写（不拿现算的盖掉更早的行），记一行日志，这一次
    只用从记录里整本现算的。老版本的账本要整本回补时，归档清单这次没读全（``Scan.archive_whole``，网络盘一时出错）也不写：
    写下去版本号就升了，以后只算近 WINDOW_DAYS 天，漏掉的那些归档记录的老行再也补不回来；这次只在内存里回补，下次读全了再写。"""
    path = Path(folder) / LEDGER
    with _lock:
        try:
            stored = parsed(read_for_write(path))
        except Unreadable as exc:
            log(f"usage report ledger not written: {exc}")
            return dataclasses.replace(found, ledger=merged(parsed({}), fresh(found, now, found.first or None)))
        ledger = merged(stored, fresh(found, now, since_of(stored, found)))
        if stored["v"] != VERSION and not found.archive_whole:
            log(f"usage report ledger not upgraded from version {stored['v']}: the job archive was not read whole")
            return dataclasses.replace(found, ledger=ledger)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, ledger)
    return dataclasses.replace(found, ledger=ledger)
