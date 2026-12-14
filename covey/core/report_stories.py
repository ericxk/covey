"""用量战报的看点和称号：一期 v2 的数（app/panels/report_points.py ``extend`` 之后的结果）里值得单独讲的几件事，排好序
交给出图和配文挑主角（``stories``），再挑最多两个带依据数的称号（``titles``）。

一条看点有家族（``family``：同一家族的数一张图里只讲一次）和画法（``shape``：big 一个大数、pair 两个数对照、span 一段
时间、rank 排行、grid 格子、record 和纪录比）。每期哪些看点能当主角（main）、哪些只能当辅证（aux）见 ``ROLES``；后来才
开始记的数覆盖率只够辅证档（report_points ``coverage`` 的 aux）时，这条也只能当辅证，带上 ``since``（自哪天起有数）。
排序先主角后辅证，同档按 ``score``：少见的数（破纪录、睡后、一口气）在前，强过门槛越多越靠前；工时只在别的都没有时兜底
（``leads``）。每条有实数版 ``text`` 和匿名版 ``anon``（仓库名、专项名换成代号），都是 {title, sub}：标题一句一个数，
副句最多补一个对照数，可以是空的；用“我”或不带主语，时刻 24 小时制，不用感叹号。

称号（``titles``）只在依据数过了门槛、这组数覆盖率够照用时给，最多两个、家族不重复，按超过门槛的倍数排；每个都带印在
称号下面的那句依据。不给人群排名、百分位、稀有度这类说法。只用标准库。"""
from __future__ import annotations

import dataclasses
import datetime
import types
from collections.abc import Mapping

from covey.core.report_copy import big, count, dotted, one, spaced

MAIN, AUX = "main", "aux"
TITLES_SHOWN = 2
# 每期能当主角还是只能当辅证；没写的期不讲这件事。
ROLES = {
    "records": {"daily": MAIN, "weekly_7d": MAIN, "rolling_30d": MAIN},
    "career": {"all": MAIN},
    "sleep": {"daily": MAIN, "weekly_7d": MAIN, "rolling_30d": AUX},
    "record_wall": {"all": MAIN},
    "nonstop": {"daily": MAIN, "weekly_7d": MAIN, "rolling_30d": AUX, "all": MAIN},
    "model_shifts": {"rolling_30d": MAIN, "rolling_90d": MAIN, "all": MAIN},
    "milestone": {"rolling_30d": MAIN, "rolling_90d": MAIN, "all": MAIN},
    "leverage": {"daily": MAIN, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": MAIN, "all": AUX},
    "wow": {"weekly_7d": MAIN, "rolling_30d": MAIN},
    "near_records": {"daily": AUX, "weekly_7d": MAIN, "rolling_30d": MAIN},
    "book": {"weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": MAIN, "all": AUX},
    "pass_streak": {"daily": AUX, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": AUX, "all": MAIN},
    "delegation": {"daily": AUX, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": AUX},
    "fiercest": {"daily": MAIN, "weekly_7d": AUX},
    "battlefield": {"daily": AUX, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": MAIN, "all": MAIN},
    "streak": {"daily": AUX, "weekly_7d": AUX, "rolling_30d": MAIN, "rolling_90d": MAIN, "all": MAIN},
    "agree": {"daily": AUX, "weekly_7d": MAIN, "rolling_30d": AUX},
    "tokens": {"daily": AUX, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": MAIN, "all": AUX},
    "hands": {"daily": MAIN, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": AUX, "all": AUX},
    "peak": {"daily": MAIN, "weekly_7d": AUX, "rolling_30d": AUX, "all": AUX},
    "rhythm": {"weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": AUX},
    "models": {"daily": AUX, "weekly_7d": AUX, "rolling_30d": AUX, "rolling_90d": AUX, "all": MAIN},
    "reply": {"daily": AUX, "weekly_7d": AUX},
    "hours": {"daily": MAIN, "weekly_7d": MAIN, "rolling_30d": MAIN, "rolling_90d": MAIN, "all": MAIN},
}
# 看点 → (家族, 画法, 底分)。底分按这件事少不少见排，同一期里破纪录总比工时值得讲。
KINDS = {
    "records": ("record", "record", 90), "career": ("career", "span", 88), "sleep": ("night", "span", 80),
    "record_wall": ("record", "grid", 76), "nonstop": ("continuous", "span", 72), "model_shifts": ("model", "pair", 70),
    "milestone": ("milestone", "big", 66), "leverage": ("leverage", "big", 64), "wow": ("change", "pair", 60),
    "near_records": ("record", "record", 56), "book": ("book", "span", 54), "pass_streak": ("pass", "big", 50),
    "delegation": ("leverage", "big", 48), "fiercest": ("hands", "big", 46), "battlefield": ("field", "rank", 44),
    "streak": ("continuous", "grid", 42), "agree": ("ask", "pair", 40), "tokens": ("scale", "big", 38),
    "hands": ("hands", "big", 36), "peak": ("parallel", "big", 34), "rhythm": ("hours", "pair", 32),
    "models": ("model", "rank", 30), "reply": ("ask", "big", 28), "hours": ("hours", "big", 0),
}
# 看点 → 它的数在 ``coverage`` 里记在哪一项（后来才开始记、或有的轮没记的几组）。
COVERED = {"tokens": "tokens", "hands": "hands", "fiercest": "fiercest", "leverage": "leverage", "sleep": "sleep",
           "delegation": "delegation", "agree": "agree", "reply": "reply", "models": "models_by_hours",
           "battlefield": "battlefield"}
STRONG = 3.0  # 强过门槛几倍封顶：再强也只多加 BONUS 分，不让一个大数压过少见的看点。
BONUS = 10.0
# 看点自己的门槛（藏起来的规则在 report_points 和 report_data 里，这里是“值得当一条看点讲”的线）。
FIERCEST_FLOOR = {"daily": 200, "weekly_7d": 500}
PASS_FLOOR = 20  # 本期连续跑通不到 20 轮不讲。
WOW_FLOOR = 0.1  # 和上一段比工时变化不到一成不讲。
FULL_WEEK = 7  # 打卡、最猛的一天：这一期不到 7 天不讲（刚用两天说“周二最猛”没意思）。
LEVERAGE_MINUTES, LEAD_SHARE, PEAK_SHOWN = 30, 0.5, 5  # 只拿来算强弱，不是门槛。
RECORD_WORDS = {  # 纪录项 → (一期里怎么说, 单位)。
    "hours": ("跑了 {v} 小时", "小时"), "created": ("开了 {v} 轮", "轮"), "done": ("做完 {v} 轮", "轮"),
    "topics": ("{v} 个话题有活", "个话题"), "peak": ("最多 {v} 个同时在跑", "个"),
}
MARK_WORDS = {"created": ("跨过第 {v} 轮", "轮"), "hours": ("累计跑满 {v} 小时", "小时"),
              "tokens": ("已记的 token 过了 {v}", "")}
MARK_ORDER = {"created": 3, "hours": 2, "tokens": 1}  # 同一天跨过几样关口时讲哪样：轮数比工时好懂，token 最后。
FIELD_WORDS = {"repo": "仓库", "project": "专项"}
OTHER_MODEL = "其他模型"  # 同 app/panels/report_data.py OTHER_MODEL：说不出是哪个模型的工时，不当主力讲。


@dataclasses.dataclass(frozen=True)
class Seen:
    """一期里看点要用的几样：数、各组数的覆盖率、藏起来的键、周期、这一期名义上几天、“今天”“这 7 天”这类说法。"""
    metrics: Mapping
    coverage: Mapping
    hidden: frozenset
    period: str
    span: int | None
    scope: str
    until: str

    def shown(self, key) -> bool:
        return key not in self.hidden and self.metrics[key] is not None


def scope_of(period, relation, days) -> str:
    """一期在句子里怎么叫：日报按 ``relation`` 是今天、昨天或那天，别的是“这 N 天”（实际算了几天）。"""
    if period == "daily":
        return {"today": "今天", "yesterday": "昨天"}.get(relation, "那天")
    return f"这 {days} 天"


def hours_of(value) -> str:
    """小时留一位小数、整数不带 .0，过千加千分位：4,041.5。"""
    return f"{value:,.1f}".removesuffix(".0")


def pct(share) -> str:
    """0.63 → 63%；99% 到 100% 之间留一位，不把 99.6% 写成 100%。"""
    value = share * 100
    return f"{value:.1f}%" if 99 < value < 100 else f"{round(value)}%"


def seconds(value) -> str:
    if value < 60:
        return f"{round(value)} 秒"
    return f"{one(value / 60)} 分钟" if value < 3600 else f"{one(value / 3600)} 小时"


def at(moment, period) -> str:
    """``MM-DD HH:MM`` → 日报只写 ``HH:MM``，别的期写 ``MM.DD HH:MM``。"""
    return moment[6:] if period == "daily" else moment.replace("-", ".", 1)


def strength(value, floor) -> float:
    return value / floor if floor else 1.0


# 一条看点：(用到的数, (标题, 副句), 匿名版或 None（和实数版一样）, 强过门槛几倍)；不值得讲是 None。

def records(s):
    if not s.shown("records") or not s.metrics["records"]:
        return None
    best = max(s.metrics["records"], key=lambda each: strength(each["value"], each["previous"]))
    phrase, unit = RECORD_WORDS[best["key"]]
    shown = hours_of if best["key"] == "hours" else count
    title = f"{s.scope}{phrase.format(v=shown(best['value']))}，新纪录"
    if s.period == "daily":
        sub = f"之前的纪录是 {dotted(best['previous_date'])} 的 {shown(best['previous'])} {unit}"
    else:
        sub = f"之前最多的 {s.span} 天是 {shown(best['previous'])} {unit}，到 {dotted(best['previous_date'])} 为止"
    return best, (title, sub), None, strength(best["value"], best["previous"])


def near_records(s):
    if not s.shown("near_records") or not s.metrics["near_records"]:
        return None
    best = max(s.metrics["near_records"], key=lambda each: strength(each["value"], each["record"]))
    _, unit = RECORD_WORDS[best["key"]]
    shown = hours_of if best["key"] == "hours" else count
    gap = round(best["record"] - best["value"], 1) if best["key"] == "hours" else best["record"] - best["value"]
    if s.period == "daily":
        sub = f"纪录是 {dotted(best['record_date'])} 的 {shown(best['record'])} {unit}"
    else:
        sub = f"纪录是到 {dotted(best['record_date'])} 为止那 {s.span} 天的 {shown(best['record'])} {unit}"
    return best, (f"离纪录还差 {shown(gap)} {unit}", sub), None, 1.0


def sleep(s):
    if not s.shown("sleep"):
        return None
    night = s.metrics["sleep"]
    title = f"{night['from']} 说完最后一句，{night['to']} 才再开口"
    middle = f"中间 {one(night['away_hours'])} 小时，AI 跑了 {one(night['ai_hours'])} 小时"
    sub = middle if s.period == "daily" else f"{dotted(night['date'])} 早上之前，{middle}"
    return night, (title, sub), None, strength(night["ai_hours"], night["away_hours"])


def nonstop(s):
    if not s.shown("nonstop"):
        return None
    run, record = s.metrics["nonstop"], s.metrics["nonstop_record"]
    begin, end = at(run["from"], s.period), at(run["to"], s.period)
    if s.period == "daily" and run["to"][:5] != run["from"][:5]:
        end = "24:00"  # 收版的那天一直转到零点：那一段只算到这天结束，写成次日的 00:00 像是另一天。
    elif run["to"][:5] == run["from"][:5]:
        end = run["to"][6:]  # 同一天里的一段，日期只写一次。
    if s.period == "all":
        title, sub = f"最长一次连转 {hours_of(run['hours'])} 小时", f"{begin} 开始，{end} 才停"
    elif run["ongoing"]:
        title, sub = f"从 {begin} 转到现在，没停过", f"{hours_of(run['hours'])} 小时，还在转"
    else:
        title, sub = f"{begin} 到 {end}，没停过", f"连着转了 {hours_of(run['hours'])} 小时"
    if s.period != "all" and not run["ongoing"] and record and record["hours"] > run["hours"]:
        sub = f"{hours_of(run['hours'])} 小时，历史最长是 {hours_of(record['hours'])} 小时"
    return run, (title, sub), None, strength(run["hours"], 24 if s.period != "daily" else 6)


def leverage(s):
    minutes = s.metrics["minutes_per_input"]
    if "leverage" in s.hidden or minutes is None:
        return None
    title = f"{s.scope}说了 {count(s.metrics['owner_inputs'])} 句话"
    values = {"owner_inputs": s.metrics["owner_inputs"], "minutes_per_input": minutes}
    return values, (title, f"平均一句换来 {round(minutes)} 分钟的活"), None, strength(minutes, LEVERAGE_MINUTES)


def fiercest(s):
    top = s.metrics["fiercest"]
    if not s.shown("fiercest") or top["commands"] < FIERCEST_FLOOR[s.period]:
        return None
    if top["subagents"]:
        sub = f"中途叫了 {top['subagents']} 个子 Agent 帮忙"
    else:
        sub = f"这一轮用掉 {big(top['tokens'])} token" if top["tokens"] else ""
    return top, (f"一轮跑了 {count(top['commands'])} 条命令", sub), None, strength(top["commands"], FIERCEST_FLOOR[s.period])


def hands(s):
    if not s.shown("hands"):
        return None
    done = s.metrics["hands"]
    if done["failed"]:
        sub = f"其中 {count(done['failed'])} 条报错"
    else:
        sub = f"改了 {count(done['files'])} 个文件" if done["files"] else ""
    return done, (f"{s.scope}跑了 {count(done['commands'])} 条命令", sub), None, strength(done["commands"], 1000)


def peak(s):
    if not s.shown("peak") or s.metrics["peak_at"] is None:
        return None
    when = s.metrics["peak_at"].replace("-", ".", 1) if s.period not in ("daily", "weekly_7d") else s.metrics["peak_at"]
    title = f"{when}，{s.metrics['peak']} 个同时在干活"
    sub = f"平均同时开着 {one(s.metrics['parallel_avg'])} 个" if s.shown("parallel_avg") else ""
    values = {"peak": s.metrics["peak"], "peak_at": s.metrics["peak_at"], "parallel_avg": s.metrics["parallel_avg"]}
    return values, (title, sub), None, strength(s.metrics["peak"], PEAK_SHOWN)


def wow(s):
    if not s.shown("wow"):
        return None
    hours, said = s.metrics["wow"]["hours"], s.metrics["wow"]["inputs"]
    moved = hours["change"]
    if moved is None or abs(moved) < WOW_FLOOR:
        return None
    # 亲口的话两段都按轮次来源认才比（app/panels/report_points.py against_last），这一期本身也得整期都是新认法。
    alike = s.coverage["leverage"]["level"] == "full"
    if alike and said["change"] is not None and said["change"] <= -WOW_FLOOR and moved > 0:
        title = f"比上一个 {s.span} 天少说 {pct(-said['change'])} 的话，多跑 {pct(moved)}"
    else:
        title = f"比上一个 {s.span} 天{'多' if moved > 0 else '少'}跑了 {pct(abs(moved))}"
    sub = f"上一个 {s.span} 天是 {hours_of(hours['last'])} 小时"
    return s.metrics["wow"], (title, sub), None, strength(abs(moved), WOW_FLOOR)


def pass_streak(s):
    if not s.shown("pass_streak"):
        return None
    streak = s.metrics["pass_streak"]
    record = streak["record"]
    if s.period == "all":
        if not record or record < PASS_FLOOR:
            return None
        sub = f"{streak['record_at'][:5].replace('-', '.')} 创下" if streak["record_at"] else ""
        return streak, (f"最长连着 {count(record)} 轮一次跑通", sub), None, strength(record, PASS_FLOOR * 5)
    best = streak["best_in_period"]
    if best < PASS_FLOOR:
        return None
    sub = (f"历史最长是 {count(record)} 轮" if record and record > best
           else "这就是历史最长" if record == best else "")
    return streak, (f"连着 {count(best)} 轮一次跑通", sub), None, strength(best, PASS_FLOOR * 5)


def battlefield(s):
    if not s.shown("battlefield") or not s.metrics["battlefield"]["rows"]:
        return None
    field = s.metrics["battlefield"]
    rows, word = field["rows"], FIELD_WORDS[field["by"]]

    def said(name):
        top = rows[0]
        title = (f"碰了 {field['count']} 个{word}，{pct(top['share'])} 的工时在 {top[name]}" if field["count"] > 1
                 else f"{pct(top['share'])} 的工时都在 {top[name]}")
        return title, f"排第二的 {rows[1][name]} 占 {pct(rows[1]['share'])}" if len(rows) > 1 else ""

    return field, said("name"), said("code"), strength(rows[0]["share"], 0.5)


def book(s):
    if not s.shown("book"):
        return None
    shelf = s.metrics["book"]
    sub = f"{dotted(shelf['since'])} 到 {dotted(shelf['until'])}，一共 {count(shelf['rounds'])} 轮"
    return shelf, (f"一个话题追了 {shelf['days']} 天", sub), None, strength(shelf["days"], 7)


def delegation(s):
    if not s.shown("delegation"):
        return None
    lead = s.metrics["delegation"]
    title = f"{pct(lead['lead_share'])} 的工时花在负责人派的活上"
    sub = f"{lead['leads']} 个负责人一共派了 {count(lead['dispatches'])} 次"
    return lead, (title, sub), None, strength(lead["lead_share"], LEAD_SHARE)


def agree(s):
    if not s.shown("agree"):
        return None
    picked = s.metrics["agree"]
    reply = s.metrics["reply"]
    sub = f"一半的题 {seconds(reply['median_s'])} 内答完" if s.shown("reply") and reply["median_s"] is not None else ""
    title = f"它问的 {count(picked['counted'])} 道题，{count(picked['picked'])} 道我选了它推荐的"
    return picked, (title, sub), None, strength(picked["picked"] / picked["counted"], 0.75)


def reply(s):
    answer = s.metrics["reply"]
    if not s.shown("reply") or answer["within5_share"] is None:
        return None
    title = f"{pct(answer['within5_share'])} 的题 5 分钟内答完"
    sub = f"一共 {answer['count']} 道，最快 {seconds(answer['fastest_s'])}"
    return answer, (title, sub), None, strength(answer["within5_share"], 0.6)


def tokens(s):
    used = s.metrics["tokens"]
    if not s.shown("tokens") or not used["input"]:
        return None
    sub = f"{pct(used['cache_ratio'])} 是从缓存里直接拿的" if used["cache_ratio"] is not None else ""
    return used, (f"{s.scope}喂进去 {big(used['input'])} token", sub), None, 1.0


def models(s):
    rows = [row for row in s.metrics["models_by_hours"] if row["name"] != OTHER_MODEL]
    if not s.shown("models_by_hours") or not rows:
        return None
    if s.period == "all":
        title = "主演：" + "、".join(row["name"] for row in rows[:3])
        sub = f"按工时排，{rows[0]['name']} 占 {pct(rows[0]['share'])}"
    else:
        title = f"{pct(rows[0]['share'])} 的工时交给了 {rows[0]['name']}"
        sub = f"{rows[1]['name']} 占 {pct(rows[1]['share'])}" if len(rows) > 1 else ""
    return {"models_by_hours": rows}, (title, sub), None, strength(rows[0]["share"], 0.5)


def model_shifts(s):
    if not s.shown("model_shifts"):
        return None
    shifts = s.metrics["model_shifts"]
    swaps, current, turn = shifts["swaps"], shifts["current"], shifts["alternation"]
    rule = "按每天新开的轮数算"
    if turn:
        first = turn["swaps"][0]
        days = (datetime.date.fromisoformat(turn["until"]) - datetime.date.fromisoformat(turn["since"])).days + 1
        title = f"{first['from']} 和 {first['to']} {days} 天里换了两回第一"
        return shifts, (title, f"{dotted(turn['since'])} 到 {dotted(turn['until'])}，{rule}"), None, 2.0
    if current and swaps and swaps[-1]["date"] == current["since"]:
        title = f"从 {dotted(current['since'])} 起，{current['name']} 一直排第一"
        return shifts, (title, f"之前是 {swaps[-1]['from']}，{rule}"), None, 1.5
    moved = shifts["week_shift"]
    if moved:
        title = f"{moved['name']} 的份额从 {pct(moved['from']['share'])} 变到 {pct(moved['to']['share'])}"
        sub = f"{dotted(moved['from']['since'])} 那周到 {dotted(moved['to']['since'])} 那周，{rule}"
        return shifts, (title, sub), None, 1.0
    return None


def rhythm(s):
    best = s.metrics["best_day"]
    if best["hours"] <= 0 or s.metrics["days"] < FULL_WEEK:
        return None
    when = best["weekday"] if s.period == "weekly_7d" else dotted(best["date"])
    average = s.metrics["hours"] / s.metrics["days"]
    if "rhythm" not in s.hidden:
        sub = f"工作日平均一天 {hours_of(s.metrics['weekday_avg'])} 小时，周末 {hours_of(s.metrics['weekend_avg'])} 小时"
    else:
        sub = f"平均一天 {hours_of(average)} 小时"
    return best, (f"{when} 最猛，一天 {hours_of(best['hours'])} 小时", sub), None, strength(best["hours"], average or 1)


def streak(s):
    days, active, run = s.metrics["days"], s.metrics["active_days"], s.metrics["streak"]
    if days < FULL_WEEK or not active:
        return None
    values = {"days": days, "active_days": active, "streak": run}
    if s.period == "all" and "streak" not in s.hidden:
        began = datetime.date.fromisoformat(s.until) - datetime.timedelta(days=run - 1)
        return values, (f"连着 {run} 天没断", f"从 {dotted(began.isoformat())} 起，每天都有活在跑"), None, strength(run, 30)
    title = f"{days} 天，天天有活" if active == days else f"{days} 天里 {active} 天有活"
    sub = f"连着跑到第 {run} 天了" if "streak" not in s.hidden else ""
    return values, (title, sub), None, strength(active, days)


def mark_text(key, value) -> str:
    return hours_of(value) if key == "hours" else big(value) if key == "tokens" else count(value)


def milestone(s):
    if not s.shown("milestones") or not s.metrics["milestones"]:
        return None
    last = max(s.metrics["milestones"], key=lambda each: (each["date"], MARK_ORDER[each["key"]], each["value"]))
    phrase, unit = MARK_WORDS[last["key"]]
    upcoming = next((each for each in s.metrics["next_milestones"] if each["key"] == last["key"]), None)
    sub = (f"离 {mark_text(last['key'], upcoming['value'])} 还差 {mark_text(last['key'], upcoming['left'])} {unit}".rstrip()
           if upcoming else "")
    return last, (f"{dotted(last['date'])}，{phrase.format(v=mark_text(last['key'], last['value']))}", sub), None, 1.0


def career(s):
    if not s.shown("first_day"):
        return None
    first = s.metrics["first_day"]
    title = f"第 {s.metrics['days']} 天，{count(s.metrics['created'])} 轮"
    sub = (f"从 {dotted(first['date'])} 开始，一共 {count(s.metrics['topics_active'])} 个话题"
           if "topics_active" not in s.hidden else f"从 {dotted(first['date'])} 开始")
    return {"first_day": first, "days": s.metrics["days"], "created": s.metrics["created"]}, (title, sub), None, 1.0


def record_wall(s):
    wall = {each["key"]: each for each in s.metrics["record_wall"]}
    if "record_wall" in s.hidden or "hours" not in wall:
        return None
    day = wall["hours"]
    title = f"最猛的一天是 {dotted(day['date'])}，{hours_of(day['value'])} 小时"
    week = wall.get("week_hours")
    sub = f"最猛的 7 天是 {dotted(week['since'])}–{dotted(week['until'])}，{hours_of(week['value'])} 小时" if week else ""
    return {"record_wall": s.metrics["record_wall"]}, (title, sub), None, 1.0


def hours(s):
    if not s.metrics["hours"]:
        return None
    values = {"hours": s.metrics["hours"], "workdays": s.metrics["workdays"]}
    title = f"{s.scope} AI 跑了 {hours_of(s.metrics['hours'])} 小时"
    return values, (title, f"折合 {hours_of(s.metrics['workdays'])} 个工作日"), None, 1.0


BUILDERS = {"records": records, "career": career, "sleep": sleep, "record_wall": record_wall, "nonstop": nonstop,
            "model_shifts": model_shifts, "milestone": milestone, "leverage": leverage, "wow": wow,
            "near_records": near_records, "book": book, "pass_streak": pass_streak, "delegation": delegation,
            "fiercest": fiercest, "battlefield": battlefield, "streak": streak, "agree": agree, "tokens": tokens,
            "hands": hands, "peak": peak, "rhythm": rhythm, "models": models, "reply": reply, "hours": hours}


def seen_of(figures, period, relation) -> Seen:
    m = figures["metrics"]
    return Seen(metrics=types.MappingProxyType(m), coverage=types.MappingProxyType(figures["coverage"]),
                hidden=frozenset(figures["hidden"]), period=period, span=figures["span_days"],
                scope=scope_of(period, relation, m["days"]), until=figures["until"])


def stories(figures, period, relation="") -> list:
    """这一期的看点，主角在前、辅证在后，同档按 ``score`` 从高到低：[{key, family, shape, role, score, since, values,
    text: {title, sub}, anon: {title, sub}}]。``relation`` 同 app/panels/report_view.py ``relation_of``。"""
    seen, coverage, found = seen_of(figures, period, relation), figures["coverage"], []
    for key, build in BUILDERS.items():
        role = ROLES[key].get(period)
        made = build(seen) if role else None
        covered = coverage[COVERED[key]] if key in COVERED else None
        if made is None or (covered is not None and covered["level"] == "off"):
            continue
        values, (title, sub), anon, power = made
        aux = covered is not None and covered["level"] == "aux"
        family, shape, base = KINDS[key]
        text = {"title": spaced(title), "sub": spaced(sub)}
        found.append({"key": key, "family": family, "shape": shape, "role": AUX if aux else role,
                      "score": round(base + BONUS * min(max(power - 1, 0.0), STRONG - 1) / (STRONG - 1), 2),
                      "since": covered["since"] if aux else None, "values": values, "text": text,
                      "anon": text if anon is None else {"title": spaced(anon[0]), "sub": spaced(anon[1])}})
    return sorted(found, key=lambda each: (each["role"] != MAIN, -each["score"], each["key"]))


def leads(found) -> list:
    """能当主角的看点 key，从强到弱；工时只在别的都没有时兜底。"""
    main = [each["key"] for each in found if each["role"] == MAIN]
    return [key for key in main if key != "hours"] or main


# 称号 ----------------------------------------------------------------------------------------------------------------

def title_checks(s) -> list:
    """每个称号：(key, 称号, 家族, 依据数, 门槛, 依据那句, 匿名版那句)；依据数没有或这组数覆盖率不够照用的不列。"""
    m, found = s.metrics, []

    def full(key):
        return s.coverage[key]["level"] == "full"

    if s.shown("delegation") and full("delegation"):
        share = m["delegation"]["lead_share"]
        found.append(("hands_off", "甩手掌柜", "leverage", share, LEAD_SHARE, f"{pct(share)} 的工时花在负责人派的活上", None))
    if m["minutes_per_input"] is not None and "leverage" not in s.hidden and full("leverage"):
        minutes = m["minutes_per_input"]
        found.append(("few_words", "话少活多", "leverage", minutes, LEVERAGE_MINUTES,
                      f"一句话换来 {round(minutes)} 分钟的活", None))
    if s.shown("parallel_avg"):
        found.append(("many_at_once", "一心多用", "parallel", m["parallel_avg"], 4, f"平均 {one(m['parallel_avg'])} 个同时在跑",
                      None))
    if s.shown("nonstop"):
        found.append(("one_breath", "一口气", "continuous", m["nonstop"]["hours"], 12 if s.period == "daily" else 24,
                      f"最长连着转了 {hours_of(m['nonstop']['hours'])} 小时", None))
    if s.shown("agree") and full("agree"):
        picked = m["agree"]
        found.append(("trusted", "信得过", "ask", picked["picked"] / picked["counted"], 0.75,
                      f"{count(picked['counted'])} 道题，{count(picked['picked'])} 道选了它推荐的", None))
    if s.shown("reply") and full("reply") and m["reply"]["within5_share"] is not None:
        share = m["reply"]["within5_share"]
        found.append(("quick", "回得快", "ask", share, 0.6, f"{pct(share)} 的题 5 分钟内答完", None))
    if s.shown("battlefield") and full("battlefield") and m["battlefield"]["rows"]:
        field = m["battlefield"]
        top = field["rows"][0]
        found.append(("stay", "钉子户", "field", top["share"], 0.6, f"{pct(top['share'])} 的工时都在 {top['name']}",
                      f"{pct(top['share'])} 的工时都在 {top['code']}"))
        found.append(("roam", "满地跑", "field", field["count"], 15, f"{field['count']} 个{FIELD_WORDS[field['by']]}都碰过",
                      None))
    if s.shown("deep_think_share") and full("deep_think_share"):
        share = m["deep_think_share"]
        found.append(("deep", "想得深", "model", share, 0.9, f"{pct(share)} 的工时开着最高几档思考", None))
    if s.shown("book") and m["book"]["rounds"] >= 50:
        shelf = m["book"]
        found.append(("serial", "连载作者", "book", shelf["days"], 7,
                      f"一个话题追了 {shelf['days']} 天、{count(shelf['rounds'])} 轮", None))
    if s.shown("model_shifts") and m["model_shifts"]["alternation"]:
        turn = m["model_shifts"]["alternation"]
        found.append(("shift_clerk", "换班记录员", "model", 1, 1,
                      f"{dotted(turn['since'])} 到 {dotted(turn['until'])}，第一换了两回", None))
    if s.shown("milestones"):
        crossed = [each for each in m["milestones"] if each["key"] == "created" and each["value"] % 10000 == 0]
        if crossed:
            last = crossed[-1]
            found.append(("ten_k", "万轮留念", "milestone", 1, 1, f"{dotted(last['date'])} 跨过第 {count(last['value'])} 轮",
                          None))
    return found


def titles(figures, period) -> list:
    """最多 TITLES_SHOWN 个称号，按依据数超过门槛的倍数排、家族不重复：[{key, name, family, ratio, text, anon}]，
    ``text``、``anon`` 是印在称号下面的那句依据（实数版、匿名版）。"""
    seen = seen_of(figures, period, "")
    passed = sorted(((value / floor, key, name, family, basis, anon)
                     for key, name, family, value, floor, basis, anon in title_checks(seen)
                     if value >= floor), key=lambda each: (-each[0], each[1]))
    shown, families = [], set()
    for ratio, key, name, family, basis, anon in passed:
        if family in families:
            continue
        families.add(family)
        shown.append({"key": key, "name": name, "family": family, "ratio": round(ratio, 2), "text": spaced(basis),
                      "anon": spaced(anon if anon is not None else basis)})
        if len(shown) == TITLES_SHOWN:
            break
    return shown
