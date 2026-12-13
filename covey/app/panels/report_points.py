"""用量战报 v2.2 的新看点：在 v2.1 的数（app/panels/report_data.py ``figures``）上加 12 组，日报、今日实时和近 7 天周报
都有；v2.1 的字段一个不动。每组都有低用量时的退路：不值得说的组进 ``hidden``，模板遇到就不画，不拿 0 凑数。

``metrics`` 新加的字段（只有数、时刻和受控的名字，没有话题号、标题、原话和路径）：

- ``busy_hours``、``parallel_avg``、``over10_hours``（report_data ``figures`` 算）、``topics_active``：钟表上至少一轮在跑的
  小时、工时 ÷ 它（平均同时在跑几个）、10 个以上同时跑的累计小时、有活的话题个数。
- ``nonstop`` {hours, from, to, ongoing}：本期最长连续运转的一段（两轮之间空不到 60 秒不算停），``ongoing`` 只在这一期
  还没过完、那一段到现在还在转时为真；``nonstop_record``
  {hours, from, to}：逐日账本记下的全历史最长。时刻写 ``MM-DD HH:MM``。
- ``owner_inputs``、``minutes_per_input``、``rounds_per_input``：用户亲口说的话（按来源去重，重跑的不算），每句换来的
  工时分钟和新开轮次。
- ``sleep`` {date, from, to, away_hours, ai_hours, done, topics}、``sleeps``：睡后交付。前一晚 18:00 到当天 06:00 之间
  用户最后一句话到 06:00 之后第一句话，这段里 AI 的工时、做完的轮次和交了活的话题数；日报是那天早上的一晚，周报是 AI
  干得最多的一晚，``sleeps`` 是本期每一晚。作息：``last_word_at``（最晚收工，22:00 以后才有）、``night_share``（0–7 点
  工时占比）、``weekday_avg``、``weekend_avg``（近 30 天工作日和周末平均每天的工时）。
- ``pass_streak`` {current, best_in_period, record, record_at}：连续跑通（做完的连着数，停住了才断）。
- ``delegation`` {lead_share, leads, dispatches, topics}：负责人派活的轮占工时的比例、几个负责人、派了几次、派给几个话题。
- ``wow``（周报）{hours, created, inputs}，每项 {this, last, change}：这 7 天和再往前 7 天同一段比。
- ``deep_think_share``（思考预算 xhigh、max、ultra 的工时占比）、``models_by_hours``（按工时前 3 个模型加其他）、
  ``tokens`` {input, cache_ratio, output, untracked}。
- ``reply`` {count, median_s, p25_s, p75_s, within5_share, fastest_s, slowest_s}：用户亲自答问题卡用了多久；
  ``agree`` {picked, counted}：选了推荐项的题数；``answered_by`` {owner, butler, lead, auto}。
- ``hands`` {commands, failed, edits, files, subagents, untracked}：动手计数（各轮结束时记进任务记录的，含各层子任务；
  ``files`` 是各轮改过的不同文件数相加）；``fiercest`` {commands, subagents, tokens}：命令最多的那一轮。
- ``battlefield`` {by, rows: [{name, code, share}], unassigned, count, hardest: {days, rounds, hours}}：工时按话题用到
  的仓库均摊（``by`` 是 repo），没登记仓库的工时超过三成时改按专项（project）。``name`` 是仓库短名或专项名，``code`` 是
  “仓库 A”这样的代号，隐藏姓名时出图用它；``hardest`` 是投入最多的普通话题，只有天数、轮次和小时。
- ``records`` [{key, value, previous, previous_date}]：这一期刷新的个人纪录（日报：单日工时 hours、新开 created、做完
  done、有活话题 topics、峰值 peak，和这一天之前的比；周报：滚动 7 天的 hours、created，和本期开始前就结束的 7 天比）；
  ``near_records`` [{key, value, record, record_date}]：差不到一成没破的，持平不算。逐日账本不满 14 天不比，这一期的数
  不到 ``RECORD_FLOORS`` 的项不比。

``hidden`` 新加的键：busy_hours、parallel_avg、over10_hours、topics_active、nonstop、nonstop_record、leverage（亲口的话
不到 3 句）、sleep、last_word_at、night_share、rhythm（工作日或周末不到 3 天）、pass_streak、delegation、wow、
deep_think_share、models_by_hours、tokens、reply、agree、answered_by、hands、fiercest、battlefield、records、near_records。"""
from __future__ import annotations

import bisect
import collections
import string
import time

from covey.app.panels import report_data, report_days
from covey.app.panels.report_data import OTHER_MODEL, local, shares
from covey.core import turn_source

# 退路的门槛。
TOPICS_FLOOR = 3  # 有活的话题不到 3 个不提。
NONSTOP_FLOOR = {"daily": 6.0, "weekly_7d": 12.0}  # 最长连续运转：日报不到 6 小时、周报不到 12 小时不提。
INPUTS_FLOOR = 3  # 亲口的话不到 3 句不算每句换来多少。
AWAY_FLOOR, AWAY_WORK_FLOOR = 3.0, 1.0  # 睡后：离开不到 3 小时或这段 AI 干不到 1 小时，不算一晚。
EVENING, MORNING, BEDTIME = 18, 6, 22  # 前一晚 18 点到当天 6 点之间的最后一句；6 点后第一句；22 点以后才说“最晚收工”。
RHYTHM_DAYS, RHYTHM_FLOOR = 30, 3  # 工作日、周末平均：近 30 天里各至少 3 天。
STREAK_SHOWN = 20  # 当前连续跑通不到 20 轮不提当前值。
LEAD_FLOOR = 0.2  # 负责人派活不到两成工时不提。
WOW_FLOOR = 10.0  # 周对比：上一个 7 天工时不到 10 小时不比。
DEEP_EFFORTS = frozenset({"xhigh", "max", "ultra"})
DEEP_FLOOR = 0.5  # 最高几档思考不到一半工时不提。
MODELS_SHOWN = 3
UNTRACKED_CEILING = 0.1  # 没报 token、没记动手计数的轮超过一成，这一组不出。
REPLY_FLOOR, AGREE_FLOOR = 5, 10  # 亲自答的卡不到 5 张不出中位数；计入的题不到 10 道不出默契度。
WITHIN = 300  # 秒：五分钟内答完的占比。
COMMANDS_FLOOR = 50  # 命令不到 50 条不出动手画像。
FIERCEST_DAILY_FLOOR = 200  # 日报那一轮命令不到 200 条不提最猛一轮。
UNASSIGNED_CEILING = 0.3  # 没登记仓库的工时超过三成改按专项。
BATTLEFIELD_ROWS = 3
RECORD_HISTORY = 14  # 逐日账本不满 14 天不比纪录。
NEAR = 0.9  # 到纪录的九成、还没到纪录算“差一点”；持平不算。
# 纪录的最低比较门槛：这一期不到这个数的项不比（“峰值 1，差一点破纪录”说了也没意思）。
RECORD_FLOORS = {"hours": report_data.MIN_DAY_HOURS, "created": 10, "done": 10, "topics": TOPICS_FLOOR,
                 "peak": report_data.PEAK_FLOOR}
DAY_RECORDS = ("hours", "created", "done", "topics", "peak")
WEEK_RECORDS = ("hours", "created")
CODE_WORDS = {"repo": "仓库", "project": "专项"}


def moment(at) -> str | None:
    return None if at is None else time.strftime("%m-%d %H:%M", time.localtime(at))


def clock(at) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def bounds_of(figures, now) -> tuple:
    """``figures`` 这一期的起止（epoch 秒，左闭右开）：从 ``since`` 那天零点到 ``until`` 第二天零点，没过完的截到现在。"""
    start = report_days.midnight_of(figures["since"])
    return start, now if figures["partial"] else local(report_days.midnight_of(figures["until"]), 1)


def quantile(values, q) -> float:
    """排好序的 ``values`` 的 ``q`` 分位（线性插值）。"""
    at = (len(values) - 1) * q
    low = int(at)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (at - low)


def between(times, start, end) -> list:
    """排好序的 ``times`` 里落在 [start, end) 的那一截。"""
    return times[bisect.bisect_left(times, start):bisect.bisect_left(times, end)]


def change(this, last) -> dict:
    return {"this": this, "last": last, "change": round(this / last - 1, 4) if last else None}


def activity(spans, period, partial) -> tuple:
    """有活的话题个数和本期最长连续运转的一段。``ongoing`` 只在这一期还没过完（``partial``）、那一段到现在还有一轮在跑时
    成立：已收版的那天，跨过零点还在跑的轮也只算到那天结束。"""
    topics = len({run.topic for _, _, run in spans if run.topic})
    seconds, began, reach = report_days.longest(spans)
    ongoing = partial and reach is not None and any(run.end is None for _, e, run in spans if e == reach)
    nonstop = {"hours": round(seconds / 3600, 1), "from": moment(began), "to": moment(reach), "ongoing": ongoing}
    hidden = [key for key, off in (("topics_active", topics < TOPICS_FLOOR),
                                   ("nonstop", seconds / 3600 < NONSTOP_FLOOR[period])) if off]
    return {"topics_active": topics, "nonstop": nonstop}, hidden


def record_of(ledger) -> tuple:
    """全历史最长不停机（逐日账本），不满 RECORD_HISTORY 天不出。"""
    best = ledger["nonstop"]
    enough = sum(1 for row in ledger["rows"].values() if row["hours"] > 0) >= RECORD_HISTORY
    if best is None or not enough:
        return {"nonstop_record": None}, ["nonstop_record"]
    return {"nonstop_record": {"hours": round(best["hours"], 1), "from": moment(best["from"]), "to": moment(best["to"])}}, []


def leverage(inputs, start, end, hours, created) -> tuple:
    """用户亲口说的话和每句换来的工时、轮次。"""
    said = report_days.count_in(inputs, start, end)
    enough = said >= INPUTS_FLOOR
    return ({"owner_inputs": said, "minutes_per_input": round(hours * 60 / said, 1) if enough else None,
             "rounds_per_input": round(created / said, 1) if enough else None}, [] if enough else ["leverage"])


def night(midnight, inputs, all_spans, runs, now) -> dict | None:
    """``midnight`` 那天早上的一晚（睡后交付），算不出或不够一晚是 None。"""
    morning = local(midnight, 0, MORNING)
    last = between(inputs, local(midnight, -1, EVENING), morning)
    first = between(inputs, morning, min(local(midnight, 1), now))
    if not last or not first:
        return None
    began, back = last[-1], first[0]
    work = sum(e - s for s, e, _ in report_days.clip(all_spans, began, back)) / 3600
    done = [run for run in runs if run.counted and run.ended == "done" and run.end is not None and began <= run.end < back]
    if (back - began) / 3600 < AWAY_FLOOR or work < AWAY_WORK_FLOOR:
        return None
    return {"date": report_days.date_of(midnight + 43200), "from": clock(began), "to": clock(back),
            "away_hours": round((back - began) / 3600, 1), "ai_hours": round(work, 1), "done": len(done),
            "topics": len({run.topic for run in done if run.topic})}


def latest_word(midnights, inputs) -> str | None:
    """这几晚里最晚的那句“最后一句话”（18 点以后算起），22 点以前的不算“最晚收工”。"""
    found = []
    for midnight in midnights:
        evening = local(midnight, -1, EVENING)
        last = between(inputs, evening, local(midnight, 0, MORNING))
        if last:
            found.append((last[-1] - evening, last[-1]))
    if not found:
        return None
    offset, at = max(found)
    return clock(at) if offset >= (BEDTIME - EVENING) * 3600 else None


def rhythm(ledger, now) -> tuple:
    """近 RHYTHM_DAYS 天（不含今天）工作日和周末平均每天的工时，从账本里第一个有活的日子算起：刚用几天的不拿前面的
    空白天摊薄。"""
    today = report_days.date_of(now)
    active = [date for date, row in ledger["rows"].items() if row["hours"] > 0]
    first = max(report_days.date_of(local(now, -RHYTHM_DAYS) + 43200), min(active, default=today))
    weekday, weekend = [], []
    for date, row in ledger["rows"].items():
        if first <= date < today:
            (weekend if time.localtime(report_days.midnight_of(date) + 43200).tm_wday >= 5 else weekday).append(row["hours"])
    if len(weekday) < RHYTHM_FLOOR or len(weekend) < RHYTHM_FLOOR:
        return {"weekday_avg": None, "weekend_avg": None}, ["rhythm"]
    return {"weekday_avg": round(sum(weekday) / len(weekday), 1), "weekend_avg": round(sum(weekend) / len(weekend), 1)}, []


def sleep(figures, inputs, all_spans, found, now) -> tuple:
    """睡后交付和作息：日报是那天早上的一晚，周报挑 AI 干得最多的一晚（一样多挑晚的那天）。"""
    midnights = [report_days.midnight_of(day["date"]) for day in figures["series"]["days"]]
    nights = [each for each in (night(midnight, inputs, all_spans, found.runs, now) for midnight in midnights) if each]
    shown = max(nights, key=lambda each: (each["ai_hours"], each["date"]), default=None)
    m = figures["metrics"]
    last_word = latest_word(midnights, inputs)
    found_metrics = {"sleep": shown, "sleeps": nights, "last_word_at": last_word,
                     "night_share": round(m["night_hours"] / m["hours"], 4) if m["hours"] else None}
    hidden = [key for key, off in (("sleep", shown is None), ("last_word_at", last_word is None),
                                   ("night_share", "night_hours" in figures["hidden"])) if off]
    return found_metrics, hidden


def pass_streak(found, start, end, ledger) -> tuple:
    """连续跑通：现在连着的（账本按天接起来的：report_days ``streaks``）、本期里最长的、全历史最长和它结束的时刻。"""
    current = ledger["current"]
    period = report_days.passes([run for run in found.runs if run.end is not None and start <= run.end < end])
    best = max(period["head"], period["best"])
    record = ledger["streak"]
    return ({"pass_streak": {"current": current if current >= STREAK_SHOWN else None, "best_in_period": best,
                             "record": record["count"] if record else None,
                             "record_at": moment(record["at"]) if record else None}},
            [] if best else ["pass_streak"])


def delegation(spans, found, start, end, hours) -> tuple:
    """负责人派活：这些轮的工时占比、几个负责人、派了几次、派给几个话题。"""
    lead_hours = sum(e - s for s, e, run in spans if run.source == turn_source.LEAD) / 3600
    sent = [run for run in found.runs if run.counted and run.source == turn_source.LEAD and run.created is not None
            and start <= run.created < end]
    share = lead_hours / hours if hours else 0.0
    found_metrics = {"lead_share": round(share, 4), "leads": len({run.lead for run in sent if run.lead}),
                     "dispatches": len(sent), "topics": len({run.topic for run in sent if run.topic})}
    return {"delegation": found_metrics}, [] if sent and share >= LEAD_FLOOR else ["delegation"]


def week_over_week(period, found, start, end, inputs, figures) -> tuple:
    """周报：这 7 天和再往前 7 天的同一段比工时、新开轮次和亲口的话。"""
    shift = start - local(start, -7)
    before, until = start - shift, end - shift
    first = min(found.days, default="")
    if period != "weekly_7d" or figures["metrics"]["days"] < 7 or not first or first > report_days.date_of(before + 43200):
        return {"wow": None}, ["wow"]
    last_hours = report_data.hours_in(found, before, until, end)
    if last_hours < WOW_FLOOR:
        return {"wow": None}, ["wow"]
    last_created = sum(1 for run in found.runs if run.counted and run.created is not None and before <= run.created < until)
    m = figures["metrics"]
    return {"wow": {"hours": change(m["hours"], round(last_hours, 1)), "created": change(m["created"], last_created),
                    "inputs": change(report_days.count_in(inputs, start, end), report_days.count_in(inputs, before, until))}}, []


def engine(spans, tasks, hours) -> tuple:
    """思考预算、模型分工（都按工时）和 token。"""
    by_model, deep = collections.Counter(), 0.0
    for s, e, run in spans:
        by_model[run.model] += e - s
        deep += e - s if run.effort in DEEP_EFFORTS else 0
    deep_share = deep / 3600 / hours if hours else 0.0
    models = shares(by_model, most=MODELS_SHOWN, other=OTHER_MODEL)
    tracked = [run.tokens for run in tasks if run.tokens is not None]
    inputs, cache, output = (sum(part) for part in zip(*tracked)) if tracked else (0, 0, 0)
    untracked = len(tasks) - len(tracked)
    tokens = {"input": inputs, "cache_ratio": round(cache / inputs, 4) if inputs else None, "output": output,
              "untracked": untracked}
    hidden = [key for key, off in (("deep_think_share", deep_share < DEEP_FLOOR),
                                   ("models_by_hours", not models or models[0]["name"] == OTHER_MODEL),
                                   ("tokens", not inputs or untracked > UNTRACKED_CEILING * len(tasks))) if off]
    return {"deep_think_share": round(deep_share, 4), "models_by_hours": models, "tokens": tokens}, hidden


def questions(found, start, end) -> tuple:
    """问题卡：用户亲自答花了多久、选没选推荐项、谁答的。"""
    asked = [each for each in found.questions if start <= each.at < end]
    replies = sorted(each.reply for each in asked if each.reply is not None)
    reply = {"count": len(replies), "median_s": None, "p25_s": None, "p75_s": None, "within5_share": None,
             "fastest_s": None, "slowest_s": None}
    if replies:
        reply.update(median_s=round(quantile(replies, 0.5), 1), p25_s=round(quantile(replies, 0.25), 1),
                     p75_s=round(quantile(replies, 0.75), 1),
                     within5_share=round(sum(1 for each in replies if each <= WITHIN) / len(replies), 4),
                     fastest_s=round(replies[0], 1), slowest_s=round(replies[-1], 1))
    by = collections.Counter(each.by for each in asked)
    answered = {"owner": by[turn_source.PARTY_OWNER], "butler": by[turn_source.PARTY_BUTLER],
                "lead": by[turn_source.PARTY_LEAD], "auto": by[turn_source.PARTY_BRIDGE]}
    agree = {"picked": sum(each.picked for each in asked), "counted": sum(each.counted for each in asked)}
    hidden = [key for key, off in (("reply", len(replies) < REPLY_FLOOR), ("agree", agree["counted"] < AGREE_FLOOR),
                                   ("answered_by", not (answered["butler"] or answered["lead"] or answered["auto"])))
              if off]
    return {"reply": reply, "agree": agree, "answered_by": answered}, hidden


def hands(tasks, period) -> tuple:
    """动手计数的合计和命令最多的那一轮。"""
    tracked = [run for run in tasks if run.hands is not None]
    sums = [sum(part) for part in zip(*(run.hands for run in tracked))] if tracked else [0] * len(report_data.HANDS)
    commands, failed, edits, files, subagents = sums
    untracked = len(tasks) - len(tracked)
    top = max(tracked, key=lambda run: (run.hands[0], run.end or 0), default=None)
    fiercest = None if top is None else {"commands": top.hands[0], "subagents": top.hands[4],
                                         "tokens": top.tokens[0] + top.tokens[2] if top.tokens else None}
    hidden = [key for key, off in (("hands", commands < COMMANDS_FLOOR or untracked > UNTRACKED_CEILING * len(tasks)),
                                   ("fiercest", fiercest is None or (period == "daily"
                                                                     and fiercest["commands"] < FIERCEST_DAILY_FLOOR)))
              if off]
    return {"hands": {"commands": commands, "failed": failed, "edits": edits, "files": files, "subagents": subagents,
                      "untracked": untracked}, "fiercest": fiercest}, hidden


def battlefield(spans, tasks, places, hours) -> tuple:
    """主战场：工时按仓库（没登记的超过三成改按专项）分，和投入最多的普通话题；它跨的天数按本地零点切开数，一轮从 23 点
    跑到次日 1 点算两天，恰好在零点结束的不算次日。"""
    by_repo, by_project, topic_hours, topic_days = collections.Counter(), collections.Counter(), collections.Counter(), {}
    for s, e, run in spans:
        place = places.get(run.topic)
        amount = (e - s) / 3600
        for name in place.repos if place else ():
            by_repo[name] += amount / len(place.repos)
        if place and place.project:
            by_project[place.project] += amount
        if place and place.role == "topic":
            topic_hours[run.topic] += amount
            day = s
            while day < e:
                topic_days.setdefault(run.topic, set()).add(report_days.date_of(day))
                day = local(day, 1)
    if not hours:
        return {"battlefield": None}, ["battlefield"]
    unassigned_repo = 1 - sum(by_repo.values()) / hours
    by, counter = (("repo", by_repo) if by_repo and unassigned_repo <= UNASSIGNED_CEILING
                   else ("project", by_project) if by_project else (None, None))
    if by is None:
        return {"battlefield": None}, ["battlefield"]
    top = counter.most_common(BATTLEFIELD_ROWS)
    rows = [{"name": name, "code": f"{CODE_WORDS[by]} {string.ascii_uppercase[n]}", "share": round(amount / hours, 4)}
            for n, (name, amount) in enumerate(top)]
    hardest = None
    if topic_hours:
        key, amount = topic_hours.most_common(1)[0]
        hardest = {"days": len(topic_days[key]), "rounds": sum(1 for run in tasks if run.topic == key),
                   "hours": round(amount, 1)}
    return {"battlefield": {"by": by, "rows": rows, "unassigned": round(1 - sum(counter.values()) / hours, 4),
                            "count": len(counter), "hardest": hardest}}, []


def rolling(rows, dates, key) -> float:
    return sum(rows[date][key] for date in dates if date in rows)


def records(period, figures, ledger) -> tuple:
    """这一期刷新的个人纪录和差一点的：日报比单日，周报比滚动 7 天，都只和这一期之前的比。"""
    rows, since, until = ledger["rows"], figures["since"], figures["until"]
    earlier = [date for date in rows if date < since]
    if sum(1 for date in earlier if rows[date]["hours"] > 0) < RECORD_HISTORY or until not in rows:
        return {"records": [], "near_records": []}, ["records", "near_records"]
    if period == "daily":
        keys, past = DAY_RECORDS, {date: rows[date] for date in earlier}
        values = {key: rows[until][key] for key in keys}
    else:
        # 滚动 7 天：账本里每个往前凑得满 7 天、在本期开始前就结束的窗口；和本期重叠的窗口比的其实是自己。账本按
        # 连着的行凑 7 天：现算时每天一行，但 Bridge 停机超过 30 天时，存档的老行和新窗口之间会断档，跨断档的窗口会把
        # 不相邻的 7 行当成 7 天，历史值偏大（只会少报破纪录，不会多报）。
        keys, dates, window = WEEK_RECORDS, list(rows), [day["date"] for day in figures["series"]["days"]]
        past = {date: {key: rolling(rows, dates[n - 6:n + 1], key) for key in keys}
                for n, date in enumerate(dates) if n >= 6 and date < since}
        values = {key: rolling(rows, window, key) for key in keys}
    broken, near = [], []
    for key in keys:
        value = values[key]
        if not past or value < RECORD_FLOORS[key]:
            continue
        best_date = max(past, key=lambda date: (past[date][key], date))
        best = past[best_date][key]
        value, best = (round(value, 1), round(best, 1)) if key == "hours" else (value, best)
        if value > best:
            broken.append({"key": key, "value": value, "previous": best, "previous_date": best_date})
        elif best * NEAR <= value < best:
            near.append({"key": key, "value": value, "record": best, "record_date": best_date})
    hidden = [key for key, off in (("records", not broken), ("near_records", not near)) if off]
    return {"records": broken, "near_records": near}, hidden


def extend(figures, period, now, found) -> dict:
    """``figures``（report_data ``figures`` 的一期）加上 v2.2 的新看点：``metrics`` 和 ``hidden`` 各添一截，别的原样。
    ``found`` 没接上逐日账本（report_days ``attach``）时，纪录只看现算的近 30 天。"""
    start, end = bounds_of(figures, now)
    ledger = found.ledger
    if ledger is None:
        ledger = report_days.merged(report_days.parsed({}), report_days.fresh(found, now))
    all_spans = report_days.spans(found, now)
    spans = report_days.clip(all_spans, start, end)
    tasks = [run for run in found.runs if run.counted and run.created is not None and start <= run.created < end]
    inputs = report_days.said_times(found)
    hours = sum(e - s for s, e, _ in spans) / 3600
    m = figures["metrics"]
    added, hidden = {}, []
    for found_metrics, off in (activity(spans, period, figures["partial"]), record_of(ledger), leverage(inputs, start, end, hours, m["created"]),
                               sleep(figures, inputs, all_spans, found, now), rhythm(ledger, now),
                               pass_streak(found, start, end, ledger), delegation(spans, found, start, end, hours),
                               week_over_week(period, found, start, end, inputs, figures), engine(spans, tasks, hours),
                               questions(found, start, end), hands(tasks, period),
                               battlefield(spans, tasks, dict(found.places), hours), records(period, figures, ledger)):
        added.update(found_metrics)
        hidden.extend(off)
    return {**figures, "metrics": {**m, **added}, "hidden": [*figures["hidden"], *hidden]}
