"""用量战报 v2.2 起的新看点：在 v2.1 的数（app/panels/report_data.py ``figures``）上加的几组，五期（日报、今日实时、近 7 天、
近 30 天、近 90 天和全部）都有同样的键；v2.1 的字段一个不动。每组都有低用量时的退路：不值得说的组进 ``hidden``，模板遇到
就不画，不拿 0 凑数。后来才开始记的数带覆盖率（``coverage``），不够的也藏起来。

``metrics`` 新加的字段（只有数、时刻和受控的名字，没有话题号、标题、原话和路径）：

- ``busy_hours``、``parallel_avg``、``over10_hours``（report_data ``figures`` 算）、``topics_active``：钟表上至少一轮在跑的
  小时、工时 ÷ 它（平均同时在跑几个）、10 个以上同时跑的累计小时、有活的话题个数。
- ``nonstop`` {hours, from, to, ongoing}：本期最长连续运转的一段（两轮之间空不到 60 秒不算停），``ongoing`` 只在这一期
  还没过完、那一段到现在还在转时为真；``nonstop_record``
  {hours, from, to}：逐日账本记下的全历史最长。时刻写 ``MM-DD HH:MM``。
- ``owner_inputs``、``minutes_per_input``、``rounds_per_input``：用户亲口说的话（按来源去重，重跑的不算），每句换来的
  工时分钟和新开轮次。
- ``sleep`` {date, from, to, away_hours, ai_hours, done, topics}、``sleeps``：睡后交付。前一晚 18:00 到当天 06:00 之间
  用户最后一句话到 06:00 之后第一句话，这段里 AI 的工时、做完的轮次和交了活的话题数；日报是那天早上的一晚，别的期是 AI
  干得最多的一晚，``sleeps`` 是本期每一晚（近 90 天和全部不讲这件事，藏起来）。作息：``last_word_at``（最晚收工，22:00
  以后才有）、``night_share``（0–7 点工时占比）、``weekday_avg``、``weekend_avg``（工作日和周末平均每天的工时：近 30 天，
  比 30 天长的期按本期）。
- ``pass_streak`` {current, best_in_period, record, record_at}：连续跑通（做完的连着数，停住了才断）。
- ``delegation`` {lead_share, leads, dispatches, topics}：负责人派活的轮占工时的比例、几个负责人、派了几次、派给几个话题。
- ``wow``（近 7 天、近 30 天）{hours, created, inputs}，每项 {this, last, change}：这一期和再往前同样长的一段比；前一段
  有一天没记录（刚用不满两期）就不比。亲口的话在轮次来源有了以后换了认法（见 ``coverage``），前一段里有换之前的日子时
  ``inputs`` 的 change 是 None。
- ``deep_think_share``（思考预算 xhigh、max、ultra 的工时占比）、``models_by_hours``（按工时前 3 个模型加其他）、
  ``tokens`` {input, cache_ratio, output, untracked}。
- ``reply`` {count, median_s, p25_s, p75_s, within5_share, fastest_s, slowest_s}：用户亲自答问题卡用了多久；
  ``agree`` {picked, counted}：选了推荐项的题数；``answered_by`` {owner, butler, lead, auto}。
- ``hands`` {commands, failed, edits, files, subagents, untracked}：动手计数（各轮结束时记进任务记录的，含各层子任务；
  ``files`` 是各轮改过的不同文件数相加）；``fiercest`` {commands, subagents, tokens}：命令最多的那一轮。
- ``battlefield`` {by, rows: [{name, code, share}], unassigned, count, hardest: {days, rounds, hours}}：工时按话题用到
  的仓库均摊（``by`` 是 repo），没登记仓库的工时超过三成时改按专项（project）。``name`` 是仓库短名或专项名，``code`` 是
  “仓库 A”这样的代号，隐藏姓名时出图用它；``hardest`` 是投入最多的普通话题，只有天数、轮次和小时。
- ``book`` {rounds, days, hours, since, until}：话题单行本，跨了两天以上的普通话题里投入（工时）最多的那个，只有数和日期，
  不带标题；日报没有。
- ``records`` [{key, value, previous, previous_date}]：这一期刷新的个人纪录（日报：单日工时 hours、新开 created、做完
  done、有活话题 topics、峰值 peak，和这一天之前的比；近 7 天、近 30 天：滚动 N 天的 hours、created，和本期开始前就结束
  的 N 天比）；``near_records`` [{key, value, record, record_date}]：差不到一成没破的，持平不算。逐日账本不满 14 天不比，
  这一期的数不到 ``RECORD_FLOORS`` 的项不比；前面凑不出一整段的（近 90 天、全部）不比，全部看 ``record_wall``。
- ``model_shifts``（近 30 天、近 90 天、全部）{lead_days, swaps, alternation, current, first_seen, week_shift}：各公开模型
  按新开轮数的逐日第一（``lead_days`` 每个模型当了几天第一）、第一换人的那几天（``swaps`` [{date, from, to, rounds:
  [新第一的轮数, 原第一的轮数]}]）、第一从 A 换成 B、不出三天又换回 A 的那一段（``alternation`` {since: 换人前 A
  领跑的那天, until: 换回来的那天, swaps}，中间隔着并列或没数的日子不算）、现在的第一从哪天起没换过（``current``）、
  每个模型在全部记录里第一次出现的那天和那天的轮数（``first_seen``）、相邻两个整周里份额变得最多的那个模型
  （``week_shift``）；只有一个模型占到一成时藏起来。画图的逐日、逐周轮数在 ``series.models``。
- ``milestones`` [{key, value, date}]：新开轮数、工时、已记的 Token 的整数关口（``MARKS``）这一期里第一次跨过的那天；
  ``next_milestones`` [{key, value, left}]：每样下一个关口还差多少。
- ``first_day`` {date, created, hours, models}（全部）：最早有记录的那天；``record_wall`` [{key, value, date, …}]（全部）：
  逐日账本里的单日纪录（工时、新开、做完、亲口的话、话题、峰值）、最猛的连续 7 天（``week_hours``、``week_created``，
  带 since、until）、最长不停机（带 from、to）和最长连续跑通（``pass_streak``）。

``coverage`` {键: {share, since, level}}（和 ``metrics`` 平级）：后来才开始记、或有的轮没记的几组（tokens、
models_by_hours、deep_think_share、hands、fiercest、leverage、sleep、delegation、answered_by、reply、agree、
battlefield）在这一期里有数的比例；``since`` 是从哪天起往后有数的占到九成（就是这一天才开始记的，比本期第一天晚时才有）。
九成以上 ``full`` 照用；五成到九成、又找得到 ``since`` 的 ``aux``，只能当辅证、要标“自某日起”；别的 ``off``，进 ``hidden``。

``hidden`` 新加的键：busy_hours、parallel_avg、over10_hours、topics_active、nonstop、nonstop_record、leverage（亲口的话
不到 3 句）、sleep、last_word_at、night_share、rhythm（工作日或周末不到 3 天）、pass_streak、delegation、wow、
deep_think_share、models_by_hours、tokens、reply、agree、answered_by、hands、fiercest、battlefield、book、records、
near_records、model_shifts、milestones、first_day、record_wall。"""
from __future__ import annotations

import bisect
import collections
import datetime
import string
import time

from covey.app.panels import report_data, report_days
from covey.app.panels.report_data import OTHER_MODEL, local, shares
from covey.core import turn_source

# 退路的门槛。
TOPICS_FLOOR = 3  # 有活的话题不到 3 个不提。
# 最长连续运转：日报不到 6 小时、近 7 天不到 12 小时、更长的期不到 24 小时不提。
NONSTOP_FLOOR = {"daily": 6.0, "weekly_7d": 12.0, "rolling_30d": 24.0, "rolling_90d": 24.0, "all": 24.0}
INPUTS_FLOOR = 3  # 亲口的话不到 3 句不算每句换来多少。
AWAY_FLOOR, AWAY_WORK_FLOOR = 3.0, 1.0  # 睡后：离开不到 3 小时或这段 AI 干不到 1 小时，不算一晚。
EVENING, MORNING, BEDTIME = 18, 6, 22  # 前一晚 18 点到当天 6 点之间的最后一句；6 点后第一句；22 点以后才说“最晚收工”。
SLEEP_DAYS = 31  # 一晚一晚的睡后只算到 30 天这一档：90 天和全部讲的是变化和收藏，不讲哪一晚。
RHYTHM_DAYS, RHYTHM_FLOOR = 30, 3  # 工作日、周末平均：近 30 天（更长的期按本期）里各至少 3 天。
STREAK_SHOWN = 20  # 当前连续跑通不到 20 轮不提当前值。
LEAD_FLOOR = 0.2  # 负责人派活不到两成工时不提。
WOW_FLOOR = 10.0  # 和上一期比：上一期工时不到 10 小时不比。
COMPARED = frozenset({"weekly_7d", "rolling_30d"})  # 和上一段同样长的比：近 90 天还要再往前 90 天，全部没有上一期。
DEEP_FLOOR = 0.5  # 最高几档思考不到一半工时不提。
MODELS_SHOWN = 3
REPLY_FLOOR, AGREE_FLOOR = 5, 10  # 亲自答的卡不到 5 张不出中位数；计入的题不到 10 道不出默契度。
WITHIN = 300  # 秒：五分钟内答完的占比。
COMMANDS_FLOOR = 50  # 命令不到 50 条不出动手画像。
FIERCEST_DAILY_FLOOR = 200  # 日报那一轮命令不到 200 条不提最猛一轮。
UNASSIGNED_CEILING = 0.3  # 没登记仓库的工时超过三成改按专项。
BATTLEFIELD_ROWS = 3
BOOK_FLOOR = 10  # 话题单行本：跨两天以上、这一期开了不到 10 轮的不提。
RECORD_HISTORY = 14  # 逐日账本不满 14 天不比纪录。
NEAR = 0.9  # 到纪录的九成、还没到纪录算“差一点”；持平不算。
# 纪录的最低比较门槛：这一期不到这个数的项不比（“峰值 1，差一点破纪录”说了也没意思）。
RECORD_FLOORS = {"hours": report_data.MIN_DAY_HOURS, "created": 10, "done": 10, "topics": TOPICS_FLOOR,
                 "peak": report_data.PEAK_FLOOR}
DAY_RECORDS = ("hours", "created", "done", "topics", "peak")
WEEK_RECORDS = ("hours", "created")
WALL_KEYS = ("hours", "created", "done", "inputs", "topics", "peak")  # 纪录墙上的单日纪录。
CODE_WORDS = {"repo": "仓库", "project": "专项"}
FULL, PART = 0.9, 0.5  # 覆盖率：九成以上照用；五成到九成只当辅证（要标自哪天起）；不到五成藏起来。
LONG = frozenset({"rolling_30d", "rolling_90d", "all"})  # 有换班线和逐周的期。
MODELS_DRAWN = 4  # 换班线最多画几个模型，别的并进 other。
SHIFT_FLOOR = 0.1  # 第二个模型的新开轮数不到一成，不讲换班。
# 整数关口：先是这几个，再往上每隔一个 step。Token 是已记的输入加输出。
MARKS = {"created": ((100, 1000, 5000), 5000), "hours": ((100, 500, 1000), 1000),
         "tokens": ((10 ** 8, 10 ** 9, 10 ** 10, 10 ** 11), 10 ** 11)}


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


def rhythm(ledger, figures, now) -> tuple:
    """工作日和周末平均每天的工时（不含今天）：近 RHYTHM_DAYS 天，比它长的期按本期；从账本里第一个有活的日子算起，刚用
    几天的不拿前面的空白天摊薄。"""
    today = report_days.date_of(now)
    active = [date for date, row in ledger["rows"].items() if row["hours"] > 0]
    since = min(figures["since"], report_days.date_of(local(now, -RHYTHM_DAYS) + 43200))
    first = max(since, min(active, default=today))
    weekday, weekend = [], []
    for date, row in ledger["rows"].items():
        if first <= date < today:
            (weekend if time.localtime(report_days.midnight_of(date) + 43200).tm_wday >= 5 else weekday).append(row["hours"])
    if len(weekday) < RHYTHM_FLOOR or len(weekend) < RHYTHM_FLOOR:
        return {"weekday_avg": None, "weekend_avg": None}, ["rhythm"]
    return {"weekday_avg": round(sum(weekday) / len(weekday), 1), "weekend_avg": round(sum(weekend) / len(weekend), 1)}, []


def sleep(figures, inputs, all_spans, found, now) -> tuple:
    """睡后交付和作息：日报是那天早上的一晚，别的期挑 AI 干得最多的一晚（一样多挑晚的那天）；比 SLEEP_DAYS 长的期不算。"""
    days = figures["series"]["days"]
    midnights = [report_days.midnight_of(day["date"]) for day in days] if len(days) <= SLEEP_DAYS else []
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


def against_last(period, found, start, end, inputs, figures) -> tuple:
    """近 7 天、近 30 天：和再往前同样长的一段比工时、新开轮次和亲口的话；前一段开始时还没有记录（刚用不满两期）不比。"""
    span = report_data.SPANS.get(period)
    if period not in COMPARED or figures["metrics"]["days"] < span:
        return {"wow": None}, ["wow"]
    before, until = local(start, -span), end - (start - local(start, -span))
    if not found.first or found.first > report_days.date_of(before + 43200):
        return {"wow": None}, ["wow"]
    last_hours = report_data.hours_in(found, before, until, end)
    if last_hours < WOW_FLOOR:
        return {"wow": None}, ["wow"]
    last_created = sum(1 for run in found.runs if run.counted and run.created is not None and before <= run.created < until)
    said = change(report_days.count_in(inputs, start, end), report_days.count_in(inputs, before, until))
    stamped = min((run.created for run in found.runs if run.counted and run.created is not None
                   and run.source != turn_source.LEGACY), default=None)
    if stamped is not None and stamped > before:  # 两段的话不是一个认法：只比工时和轮次
        said["change"] = None
    m = figures["metrics"]
    return {"wow": {"hours": change(m["hours"], round(last_hours, 1)), "created": change(m["created"], last_created),
                    "inputs": said}}, []


def engine(spans, tasks, hours) -> tuple:
    """思考预算、模型分工（都按工时）和 token。"""
    by_model, deep = collections.Counter(), 0.0
    for s, e, run in spans:
        by_model[run.model] += e - s
        deep += e - s if run.effort in report_data.DEEP_EFFORTS else 0
    deep_share = deep / 3600 / hours if hours else 0.0
    models = shares(by_model, most=MODELS_SHOWN, other=OTHER_MODEL)
    tracked = [run.tokens for run in tasks if run.tokens is not None]
    inputs, cache, output = (sum(part) for part in zip(*tracked)) if tracked else (0, 0, 0)
    tokens = {"input": inputs, "cache_ratio": round(cache / inputs, 4) if inputs else None, "output": output,
              "untracked": len(tasks) - len(tracked)}
    hidden = [key for key, off in (("deep_think_share", deep_share < DEEP_FLOOR),
                                   ("models_by_hours", not models or models[0]["name"] == OTHER_MODEL),
                                   ("tokens", not inputs)) if off]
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
    """动手计数的合计和命令最多的那一轮；有的轮没记的，覆盖率（``coverage``）不够时藏起来。"""
    tracked = [run for run in tasks if run.hands is not None]
    sums = [sum(part) for part in zip(*(run.hands for run in tracked))] if tracked else [0] * len(report_data.HANDS)
    commands, failed, edits, files, subagents = sums
    top = max(tracked, key=lambda run: (run.hands[0], run.end or 0), default=None)
    fiercest = None if top is None else {"commands": top.hands[0], "subagents": top.hands[4],
                                         "tokens": top.tokens[0] + top.tokens[2] if top.tokens else None}
    hidden = [key for key, off in (("hands", commands < COMMANDS_FLOOR),
                                   ("fiercest", fiercest is None or (period == "daily"
                                                                     and fiercest["commands"] < FIERCEST_DAILY_FLOOR)))
              if off]
    return {"hands": {"commands": commands, "failed": failed, "edits": edits, "files": files, "subagents": subagents,
                      "untracked": len(tasks) - len(tracked)}, "fiercest": fiercest}, hidden


def battlefield(spans, tasks, places, hours, period) -> tuple:
    """主战场：工时按仓库（没登记的超过三成改按专项）分，和投入最多的普通话题；话题单行本（``book``）是跨了两天以上的普通
    话题里投入最多的那个。话题跨的天数按本地零点切开数，一轮从 23 点跑到次日 1 点算两天，恰好在零点结束的不算次日。"""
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
    rounds = collections.Counter(run.topic for run in tasks if run.topic in topic_hours)
    hardest = book = None
    if topic_hours:
        key, amount = topic_hours.most_common(1)[0]
        hardest = {"days": len(topic_days[key]), "rounds": rounds[key], "hours": round(amount, 1)}
    longer = [key for key in topic_hours if len(topic_days[key]) >= 2]
    if longer and period != "daily":
        key = max(longer, key=lambda each: (topic_hours[each], each))
        dates = sorted(topic_days[key])
        book = {"rounds": rounds[key], "days": len(dates), "hours": round(topic_hours[key], 1), "since": dates[0],
                "until": dates[-1]}
    shelf = {"book": book}, [] if book and book["rounds"] >= BOOK_FLOOR else ["book"]
    unassigned_repo = 1 - sum(by_repo.values()) / hours if hours else 1.0
    by, counter = (("repo", by_repo) if by_repo and unassigned_repo <= UNASSIGNED_CEILING
                   else ("project", by_project) if by_project else (None, None))
    if by is None:
        return {"battlefield": None, **shelf[0]}, ["battlefield", *shelf[1]]
    top = counter.most_common(BATTLEFIELD_ROWS)
    rows = [{"name": name, "code": f"{CODE_WORDS[by]} {string.ascii_uppercase[n]}", "share": round(amount / hours, 4)}
            for n, (name, amount) in enumerate(top)]
    return {"battlefield": {"by": by, "rows": rows, "unassigned": round(1 - sum(counter.values()) / hours, 4),
                            "count": len(counter), "hardest": hardest}, **shelf[0]}, shelf[1]


def rolling(rows, dates, key) -> float:
    return sum(rows[date][key] for date in dates if date in rows)


def records(period, figures, ledger) -> tuple:
    """这一期刷新的个人纪录和差一点的：日报比单日，近 7 天、近 30 天比滚动 N 天，都只和这一期之前的比。"""
    rows, since, until = ledger["rows"], figures["since"], figures["until"]
    earlier = [date for date in rows if date < since]
    span = 1 if period == "daily" else report_data.SPANS[period]
    if span is None or sum(1 for date in earlier if rows[date]["hours"] > 0) < RECORD_HISTORY or until not in rows:
        return {"records": [], "near_records": []}, ["records", "near_records"]
    if period == "daily":
        keys, past = DAY_RECORDS, {date: rows[date] for date in earlier}
        values = {key: rows[until][key] for key in keys}
    else:
        # 滚动 N 天：账本里每个往前凑得满 N 天、在本期开始前就结束的窗口；和本期重叠的窗口比的其实是自己。账本按
        # 连着的行凑 N 天：现算时每天一行，但 Bridge 停机超过 30 天时，存档的老行和新窗口之间会断档，跨断档的窗口会把
        # 不相邻的 N 行当成 N 天，历史值偏大（只会少报破纪录，不会多报）。
        keys, dates, window = WEEK_RECORDS, list(rows), [day["date"] for day in figures["series"]["days"]]
        past = {date: {key: rolling(rows, dates[n - span + 1:n + 1], key) for key in keys}
                for n, date in enumerate(dates) if n >= span - 1 and date < since}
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


def covered(days, window) -> tuple:
    """``days``（日期 -> [有数的量, 总量]）在 ``window``（这一期的日期，从早到晚）里的覆盖率和 ``since``：最早哪天起往后有数的
    占到 FULL、那天自己也有一半以上有数，比第一天晚才算（就是那天才开始记的）。那天自己没数或没活不当起点：不然前面一两天
    空着的会被后面的满数摊薄后算进去，“自某日起”就标早了。没有总量是 (None, None)。"""
    have = [days.get(date, (0.0, 0.0)) for date in window]
    total = sum(amount for _, amount in have)
    if not total:
        return None, None
    since, got, seen = None, 0.0, 0.0
    for date, (part, amount) in reversed(list(zip(window, have))):
        got, seen = got + part, seen + amount
        if amount and part / amount >= PART and got / seen >= FULL:
            since = date
    return sum(part for part, _ in have) / total, since if since != window[0] else None


def coverage(found, tasks, spans, start, end, window, field) -> dict:
    """后来才开始记、或有的轮没记的几组在这一期里的覆盖率（见文首 ``coverage``）。Token、动手计数按新开的轮有没有记，模型、
    思考预算按工时，作答方按答了的卡；轮次来源、负责人派活和推荐项是某天才有的功能，按那天以后的占多少（之前的轮记不下来，
    不是没记；亲口的话之前按老办法认，口径不同）。全部记录里一次都没见过的功能，整期都是老口径，不算缺。"""
    counted = [run for run in found.runs if run.counted and run.created is not None]
    firsts = {key: min(ats) for key, ats in (
        ("leverage", [run.created for run in counted if run.source != turn_source.LEGACY]),
        ("delegation", [run.created for run in counted if run.source == turn_source.LEAD]),
        ("agree", [each.at for each in found.questions if each.counted])) if ats}
    days = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0, 0.0]))

    def add(key, at, have, amount=1.0):
        row = days[key][report_days.date_of(at)]
        row[0] += amount if have else 0.0
        row[1] += amount

    for run in tasks:
        add("tokens", run.created, run.tokens is not None)
        add("hands", run.created, run.hands is not None)
        for key in ("leverage", "delegation"):
            add(key, run.created, key not in firsts or run.created >= firsts[key])
    for s, e, run in spans:
        add("models_by_hours", s, run.model != OTHER_MODEL, e - s)
        add("deep_think_share", s, bool(run.effort), e - s)
    for each in found.questions:
        if start <= each.at < end:
            add("agree", each.at, "agree" not in firsts or each.at >= firsts["agree"])
            if each.answered:
                add("answered_by", each.at, bool(each.by))
    found_coverage = {}
    for key in ("tokens", "models_by_hours", "deep_think_share", "hands", "leverage", "delegation", "answered_by", "agree"):
        share, since = covered(days[key], window)
        if key in firsts:  # 某天才有的功能从上线那天算起，上线在这一期之前的整期都是新口径
            began = report_days.date_of(firsts[key])
            since = began if window[0] < began <= window[-1] else None
        found_coverage[key] = {"share": None if share is None else round(share, 4), "since": since,
                               "level": "off" if share is None else "full" if share >= FULL
                               else "aux" if share >= PART and since else "off"}
    share = None if field is None else 1 - field["unassigned"]
    found_coverage["battlefield"] = {"share": None if share is None else round(share, 4), "since": None,
                                     "level": "off" if share is None else "full" if share >= FULL
                                     else "aux" if share >= PART else "off"}
    # 跟着别的数来的几组：最猛的一轮是动手计数里挑的，睡后是从亲口的话量的，亲自答多久要知道是谁答的。
    for key, source in (("fiercest", "hands"), ("sleep", "leverage"), ("reply", "answered_by")):
        found_coverage[key] = found_coverage[source]
    return found_coverage


def model_lines(period, figures, ledger) -> tuple:
    """近 30 天、近 90 天和全部的模型换班：逐日账本里各公开模型的新开轮数，画图的逐日、逐周（``series.models``）和文首说的
    ``model_shifts``。账本里没有模型这一列的日子（第 1 版留下的老行）``rounds`` 是 None，不当成没跑；一天里第一并列时
    ``lead`` 是 None，不暗挑一个。"""
    if period not in LONG:
        return None, {"model_shifts": None}, ["model_shifts"]
    dates, rows = [day["date"] for day in figures["series"]["days"]], ledger["rows"]
    per_day, totals = [], collections.Counter()
    for date in dates:
        models = rows[date]["models"] if date in rows else None
        counts = None if models is None else {name: pair[0] for name, pair in models.items()
                                              if name != OTHER_MODEL and pair[0] > 0}
        per_day.append(counts)
        totals.update(counts or {})
    names = [name for name, _ in sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:MODELS_DRAWN]]
    days = []
    for date, counts in zip(dates, per_day):
        top = max((counts or {}).values(), default=0)
        tops = [name for name, n in (counts or {}).items() if n == top]
        days.append({"date": date, "rounds": None if counts is None else {name: counts.get(name, 0) for name in names},
                     "other": None if counts is None else sum(n for name, n in counts.items() if name not in names),
                     "lead": tops[0] if len(tops) == 1 else None})
    weeks = []
    for at in range(len(days), 0, -7):
        known = [day for day in days[max(0, at - 7):at] if day["rounds"] is not None]
        rounds = {name: sum(day["rounds"][name] for day in known) for name in names}
        best = max(rounds.values(), default=0)
        tops = [name for name in names if rounds[name] == best and best]
        weeks.insert(0, {"since": days[max(0, at - 7)]["date"], "until": days[at - 1]["date"],
                         "days": at - max(0, at - 7), "rounds": rounds,
                         "total": sum(rounds.values()) + sum(day["other"] for day in known),
                         "lead": tops[0] if len(tops) == 1 else None})
    swaps, after, previous, last = [], [], None, None  # after[n]：第 n 次换人前，被换下的那个最后领跑的一天
    for day, counts in zip(days, per_day):
        lead = day["lead"]
        if lead is None:
            continue
        if previous is not None and lead != previous:
            swaps.append({"date": day["date"], "from": previous, "to": lead, "rounds": [counts[lead], counts.get(previous, 0)]})
            after.append(last)
        previous, last = lead, day["date"]
    # 最近的一段来回：A 领跑到某天，第二天换成 B，从 A 领跑的那天算起不出三天又换回 A。两次换人都得紧接着头一天的领跑，
    # 中间隔着并列或没数的日子看不出是谁在前面，不算；三个模型轮着来（A 换 B、B 换 C）也不算。天数按自然日数。
    ordinal = {date: datetime.date.fromisoformat(date).toordinal() for date in dates}
    alternation = None
    for n in range(1, len(swaps)):
        older, newer, since = swaps[n - 1], swaps[n], after[n - 1]
        if (newer["to"] == older["from"] and ordinal[older["date"]] - ordinal[since] == 1
                and ordinal[newer["date"]] - ordinal[after[n]] == 1 and ordinal[newer["date"]] - ordinal[since] <= 3):
            alternation = {"since": since, "until": newer["date"], "swaps": [older, newer]}
    current = None
    for day in reversed(days):
        if day["lead"] is None or (current is not None and day["lead"] != current["name"]):
            break
        current = {"name": day["lead"], "since": day["date"], "days": (current["days"] if current else 0) + 1}
    first_seen = []
    for name in names:
        date = next(date for date, row in sorted(rows.items()) if (row["models"] or {}).get(name, [0])[0] > 0)
        first_seen.append({"name": name, "date": date, "rounds": rows[date]["models"][name][0],
                           "in_period": date >= dates[0]})
    week_shift, moved = None, 0.0
    full = [week for week in weeks if week["days"] == 7 and week["total"]]
    for older, newer in zip(full, full[1:]):
        for name in names:
            before, after = older["rounds"][name] / older["total"], newer["rounds"][name] / newer["total"]
            if abs(after - before) > moved:
                moved = abs(after - before)
                week_shift = {"name": name, "from": {"since": older["since"], "until": older["until"],
                                                     "share": round(before, 4)},
                              "to": {"since": newer["since"], "until": newer["until"], "share": round(after, 4)}}
    shifts = {"lead_days": dict(collections.Counter(day["lead"] for day in days if day["lead"])), "swaps": swaps,
              "alternation": alternation, "current": current, "first_seen": first_seen, "week_shift": week_shift}
    second = sorted(totals.values(), reverse=True)[1:2]
    enough = bool(second) and second[0] / sum(totals.values()) >= SHIFT_FLOOR
    return ({"names": names, "days": days, "weeks": weeks}, {"model_shifts": shifts if enough else None},
            [] if enough else ["model_shifts"])


def next_mark(key, total) -> float:
    """``key`` 的整数关口（``MARKS``）里比 ``total`` 大的第一个。"""
    first, step = MARKS[key]
    return next((mark for mark in first if mark > total), (total // step + 1) * step)


def milestones(period, figures, ledger) -> tuple:
    """新开轮数、工时、已记 Token 按日期从早到晚加起来，第一次跨过整数关口的那天（逐日账本）：这一期里跨过的（全部是所有
    跨过的），和每样下一个关口截至这一期最后一天还差多少（昨天那份不算进今天的）。没记 Token 的日子不加，所以 Token 的
    关口说的是“已记的”。"""
    totals, reached = dict.fromkeys(MARKS, 0.0), []
    for date, row in sorted(ledger["rows"].items()):
        if date > figures["until"]:
            break
        tokens = row["tokens"]
        for key, amount in (("created", row["created"]), ("hours", row["hours"]),
                            ("tokens", tokens["input"] + tokens["output"] if tokens else 0)):
            mark = next_mark(key, totals[key])
            totals[key] += amount
            while mark <= totals[key]:
                reached.append({"key": key, "value": int(mark), "date": date})
                mark = next_mark(key, mark)
    shown = [each for each in reached if period == "all" or figures["since"] <= each["date"] <= figures["until"]]
    upcoming = [{"key": key, "value": int(next_mark(key, total)),
                 "left": round(next_mark(key, total) - total, 1) if key == "hours" else int(next_mark(key, total) - total)}
                for key, total in totals.items() if total]
    return {"milestones": shown, "next_milestones": upcoming}, [] if shown else ["milestones"]


def career(period, ledger) -> tuple:
    """全部：最早有记录的那天（``first_day``）和纪录墙（``record_wall``），都从逐日账本来；别的期藏起来。"""
    rows = {date: row for date, row in sorted(ledger["rows"].items())}
    first = next((date for date, row in rows.items() if row["created"]), None)
    if period != "all" or first is None:
        return {"first_day": None, "record_wall": []}, ["first_day", "record_wall"]
    row = rows[first]
    models = row["models"]
    first_day = {"date": first, "created": row["created"], "hours": round(row["hours"], 1),
                 "models": None if models is None else [name for name, _ in sorted(
                     ((name, pair[0]) for name, pair in models.items() if pair[0] and name != OTHER_MODEL),
                     key=lambda item: (-item[1], item[0]))]}
    wall = []
    for key in WALL_KEYS:
        date = max(rows, key=lambda each: (rows[each][key], -report_days.midnight_of(each)))
        if rows[date][key]:
            wall.append({"key": key, "value": round(rows[date][key], 1) if key == "hours" else rows[date][key],
                         "date": date})
    dates = [date for date in rows if date >= first]  # 补出来的空行不算：头一天前面的不凑进最猛的 7 天，不满 7 天不比
    for key in ("hours", "created"):
        sums = [(rolling(rows, dates[n - 6:n + 1], key), dates[n]) for n in range(6, len(dates))]
        if sums:
            value, until = max(sums, key=lambda item: (item[0], item[1]))
            wall.append({"key": f"week_{key}", "value": round(value, 1) if key == "hours" else value,
                         "since": dates[dates.index(until) - 6], "until": until, "date": until})
    if ledger["nonstop"]:
        best = ledger["nonstop"]
        wall.append({"key": "nonstop", "value": round(best["hours"], 1), "date": report_days.date_of(best["from"]),
                     "from": moment(best["from"]), "to": moment(best["to"])})
    if ledger["streak"]:
        wall.append({"key": "pass_streak", "value": ledger["streak"]["count"],
                     "date": report_days.date_of(ledger["streak"]["at"])})
    return {"first_day": first_day, "record_wall": wall}, []


def weekly(days) -> list:
    """逐日（``series.days``）从最后一天往前每 7 天并成一周：工时、新开、做完、亲口的话；最前面不满 7 天的那周 ``days`` 少几天。"""
    weeks = []
    for at in range(len(days), 0, -7):
        chunk = days[max(0, at - 7):at]
        weeks.insert(0, {"since": chunk[0]["date"], "until": chunk[-1]["date"], "days": len(chunk),
                         "hours": round(sum(day["hours"] for day in chunk), 1),
                         **{key: sum(day[key] for day in chunk) for key in ("created", "done", "inputs")}})
    return weeks


def extend(figures, period, now, found) -> dict:
    """``figures``（report_data ``figures`` 的一期）加上 v2.2 起的新看点：``metrics`` 和 ``hidden`` 各添一截，``coverage``
    是新的一项；``series.days`` 每天添上亲口的话（``inputs``），长周期的 ``series`` 再添逐周（``weeks``）和模型换班线
    （``models``）。``found`` 没接上逐日账本（report_days ``attach``）时，纪录只看现算的近 30 天。"""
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
                               sleep(figures, inputs, all_spans, found, now), rhythm(ledger, figures, now),
                               pass_streak(found, start, end, ledger), delegation(spans, found, start, end, hours),
                               against_last(period, found, start, end, inputs, figures), engine(spans, tasks, hours),
                               questions(found, start, end), hands(tasks, period),
                               battlefield(spans, tasks, dict(found.places), hours, period),
                               records(period, figures, ledger), milestones(period, figures, ledger),
                               career(period, ledger)):
        added.update(found_metrics)
        hidden.extend(off)
    lines, shifts, off = model_lines(period, figures, ledger)
    added.update(shifts)
    hidden.extend(off)
    window = [day["date"] for day in figures["series"]["days"]]
    found_coverage = coverage(found, tasks, spans, start, end, window, added["battlefield"])
    hidden.extend(key for key, entry in found_coverage.items() if entry["level"] == "off" and key not in hidden)
    days = [{**day, "inputs": report_days.count_in(inputs, report_days.midnight_of(day["date"]),
                                                   local(report_days.midnight_of(day["date"]), 1))}
            for day in figures["series"]["days"]]
    series = {**figures["series"], "days": days}
    if period in LONG:
        series.update(weeks=weekly(days), models=lines)
    return {**figures, "metrics": {**m, **added}, "hidden": [*figures["hidden"], *hidden], "coverage": found_coverage,
            "series": series}
