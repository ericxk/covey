"""两台服务的答案怎么变得可比，又怎么比。

规整只做三件事，别的原样保留：

1. **时刻**写成离基准时刻多少（``{"$t": 秒}``、``{"$ms": 毫秒}``、``{"$iso": 秒}``，翻页游标是 ``{"$at": [秒, 编号]}``）。样本也这样写，
   喂的时候换成真时刻，所以业务时间（开始、结束、提问、更新）照样逐个比，差一秒都看得出。
2. **每次都不一样的字段**照 ``VOLATILE`` 逐条登记：先验它像不像样（是不是刚才的时刻、是不是一串编号、流水号是不是一个比一个大），
   像样才换成占位；不像样就留着原值，比对时照样报出来。没登记的字段一律逐字比。占位看不出“该变的变了没有”，由用例的
   ``versus`` 拿两次回答的原值比（``versus``）。
3. 整数值的小数写成整数（``3600.0`` 和 ``3600`` 在页面里是同一个数）。
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import re

BASE_SPAN = 400 * 86400  # 离基准时刻 400 天内的数才当时刻；样本里别的数都离它很远。
NOW_BEFORE, NOW_AFTER = 120, 10  # “刚才”：请求前 120 秒（游标往前留 60 秒）到请求后 10 秒。
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})\Z")
CURSOR_RE = re.compile(r"(\d{1,12}(?:\.\d{1,9})?)_([^\s_]\S{0,127})\Z")  # 全部话题的翻页游标：最后一行的时刻和编号。
IDENTITY = ("key", "token", "op_id", "id", "topic_key", "name")  # 列表里的对象按哪个字段认行，先到先用。
MISSING, EXTRA, TYPE, VALUE, ORDER = "缺字段", "多字段", "类型不同", "值不同", "顺序不同"


@dataclasses.dataclass(frozen=True)
class Volatile:
    """``endpoint`` 的回答里 ``path`` 这个字段每次都不一样。``kind``：now_iso、now_s、now_ms 是服务端的此刻（now_s+7d 是此刻往后
    7 天），别的是编号要整个匹配的正则（文字和数字的占位不同，类型换了照样报）。"""

    endpoint: str
    path: str
    kind: str
    why: str


HEX32 = "[0-9a-f]{32}"
SHARE_URL = f"/share/{HEX32}"
ROW_WRITTEN = "条目落库的时刻"
OP_TAKEN = "操作收下的时刻"
SERIAL = r"[1-9]\d*"
OP_SERIAL = "发件箱的流水号：重复发被拒的那次也占一个，页面只拿来排先后（先后照样比）"
VOLATILE = (
    Volatile("GET /api/snapshot", "$.cursor", "now_iso", "增量游标：查询时刻往前留 60 秒"),
    Volatile("GET /api/snapshot", "$.synced_at", "now_iso", "主进程上一次推送的时刻"),
    Volatile("GET /api/snapshot", "$.data_rev", r"[0-9A-Za-z_.-]{1,64}", "库的版本号，页面只原样带回"),
    Volatile("GET /api/snapshot", "$.questions_hash", r"[0-9a-f]{1,64}", "按落库时刻算的哈希，页面只原样带回"),
    Volatile("GET /api/topics/:key/turns", "$.cursor", "now_iso", "增量游标"),
    Volatile("GET /api/topics/:key/turns", "$.outbox[*].created_at", "now_iso", OP_TAKEN),
    Volatile("GET /api/topics/:key/turns", "$.outbox[*].seq", SERIAL, OP_SERIAL),
    Volatile("GET /api/room", "$.cursor", "now_iso", "增量游标"),
    Volatile("GET /api/room", "$.outbox[*].created_at", "now_iso", OP_TAKEN),
    Volatile("GET /api/room", "$.outbox[*].seq", SERIAL, OP_SERIAL),
    Volatile("GET /api/projects/:key", "$.synced_at", "now_iso", "主进程上一次推送的时刻"),
    Volatile("GET /api/projects/:key", "$.outbox[*].created_at", "now_iso", OP_TAKEN),
    Volatile("GET /api/projects/:key", "$.outbox[*].seq", SERIAL, OP_SERIAL),
    Volatile("POST /api/outbox", "$.seq", SERIAL, OP_SERIAL),
    Volatile("POST /api/outbox", "$.patched.data_rev", r"[0-9A-Za-z_.-]{1,64}", "库的版本号，页面只原样带回"),
    Volatile("GET /api/outbox/:opId", "$.patched.data_rev", r"[0-9A-Za-z_.-]{1,64}", "库的版本号，页面只原样带回"),
    Volatile("GET /api/settings", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/home-files", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/memory", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/upgrade", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/quota", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/schedules", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/browser", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/plugins/index", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/plugins/:id", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/plugins/dirty", "$.at", "now_iso", ROW_WRITTEN),
    Volatile("GET /api/outbox/:opId", "$.created_at", "now_iso", OP_TAKEN),
    Volatile("POST /api/uploads", "$.id", HEX32, "新附件的编号"),
    Volatile("POST /api/uploads/:id/done", "$.id", HEX32, "新附件的编号"),
    Volatile("POST /api/shares", "$.token", HEX32, "新分享的编号"),
    Volatile("POST /api/shares", "$.url", SHARE_URL, "新分享的编号"),
    Volatile("POST /api/shares", "$.created_at", "now_s", "建分享的时刻"),
    Volatile("POST /api/shares", "$.expires_at", "now_s+7d", "建分享的时刻往后 7 天（样本选的有效期）"),
    Volatile("GET /api/shares", "$[*].token", HEX32, "分享的编号"),
    Volatile("GET /api/shares", "$[*].url", SHARE_URL, "分享的编号"),
    Volatile("GET /api/shares", "$[*].created_at", "now_s", "建分享的时刻"),
    Volatile("*", "$.error.timestamp", "now_ms", "报错的时刻"),
)


# 不是 JSON 的回答里每次都不一样的几处：（接口，找到它的正则，换成什么）。第一组是要换的字，只换那一处，正文里一样的字不动；
# 写成 now 开头的是按北京时间写到分钟的此刻，验过才换，别的照正则认。
VOLATILE_TEXT = (
    ("GET /share/:token", r"<span>导出于 (\d{4}-\d{2}-\d{2} \d{2}:\d{2})</span>", "now"),
    ("GET /share/:token", r"<span>有效期至 (\d{4}-\d{2}-\d{2} \d{2}:\d{2})</span>", "now+7d"),
    ("GET /share/:token", r'<script nonce="([A-Za-z0-9+/]{22}==)">', "一次性编号"),
)


@dataclasses.dataclass(frozen=True)
class Diff:
    path: str
    kind: str
    expected: object
    actual: object

    def __str__(self) -> str:
        want, got = (text if len(text) <= 120 else f"{text[:119]}…" for text in (repr(self.expected), repr(self.actual)))
        if self.kind == MISSING:
            return f"{self.path}  {self.kind}，应为 {want}"
        if self.kind == EXTRA:
            return f"{self.path}  {self.kind}，得到 {got}"
        return f"{self.path}  {self.kind}，应为 {want}，得到 {got}"


def is_token(value: object) -> bool:
    return isinstance(value, dict) and len(value) == 1 and next(iter(value)).startswith("$")


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def seconds(text: str) -> float:
    """``iso`` 反过来，也读得了数据库写的时刻（末尾的 0 省掉了，小数有几位算几位）。Python 3.10 的 fromisoformat 不认末尾的 Z，小数也只认
    3 位和 6 位，先补齐再读。"""
    whole = re.sub(r"\.(\d+)", lambda found: f".{found[1][:6]:0<6}", text.replace("Z", "+00:00"))
    return dt.datetime.fromisoformat(whole).timestamp()


def materialize(value: object, base: int, now: float | None = None, row: int = 0) -> object:
    """样本或标准答案里的时刻记号换成以 ``base`` 为基准的真时刻，占位换成像样的假值（``now`` 是此刻，默认就是基准；``row`` 是
    在列表里第几行，流水号照它递增）。"""
    if isinstance(value, list):
        return [materialize(each, base, now, index) for index, each in enumerate(value)]
    if not isinstance(value, dict):
        return value
    if not is_token(value):
        return {key: materialize(each, base, now, row) for key, each in value.items()}
    name, amount = next(iter(value.items()))
    at = base if now is None else now
    if name == "$t":
        return base + amount
    if name == "$ms":
        return base * 1000 + amount
    if name == "$iso":
        return iso(base + amount)
    if name == "$at":
        return f"{base + amount[0]}_{amount[1]}"
    if name == "$now":
        kind, later = _later(amount)
        return {"now_iso": iso(at + later), "now_s": int(at + later), "now_ms": int((at + later) * 1000)}[kind]
    if name == "$id":
        return f"/share/{'0' * 32}" if amount == SHARE_URL else "0" * 32
    if name == "$n":
        return row + 1
    raise ValueError(f"不认识的记号 {name}")


def normalize(endpoint: str, body: object, base: int, now: float) -> object:
    """``endpoint`` 在 ``now`` 时刻回的 ``body`` 规整成可比的样子。"""
    rules = {rule.path: rule.kind for rule in VOLATILE if rule.endpoint in (endpoint, "*")}
    return _walk(body, "$", rules, base, now)


def normalize_text(endpoint: str, text: str, now: float) -> str:
    """同 ``normalize``，``text`` 是一段文字。"""
    for where, pattern, kind in VOLATILE_TEXT:
        if where != endpoint:
            continue
        for found in reversed([*re.finditer(pattern, text)]):
            shown = f"{found[1].replace(' ', 'T')}:59+08:00"  # 页面只写到分钟，按这一分钟的末尾算。
            if not kind.startswith("now") or _looks_right(shown, kind.replace("now", "now_iso"), now + 60):
                text = f"{text[:found.start(1)]}{{{kind}}}{text[found.end(1):]}"
    return text


def pick(body: object, path: str) -> object:
    """``body`` 里 ``path``（``$.a[0].b``）处的值，没有就是 None。"""
    for name, index in re.findall(r"\.(\w+)|\[(\d+)\]", path):
        inner = body[int(index):int(index) + 1] if index and isinstance(body, list) else \
            [body[name]] if name and isinstance(body, dict) and name in body else []
        if not inner:
            return None
        body = inner[0]
    return body


def versus(value: object, before: object) -> str:
    """两次回答里同一个编号的原值比起来怎样：占位只说它像不像样，该变的变了没有看这里。"""
    if value is None or before is None:
        return "没有"
    if value == before:
        return "没变"
    if isinstance(value, (int, float)) and isinstance(before, (int, float)):
        return "变大" if value > before else "变小"
    return "变了"


def _walk(value: object, path: str, rules: dict[str, str], base: int, now: float) -> object:
    kind = rules.get(path)
    if kind is not None and _looks_right(value, kind, now):
        return {"$now" if kind.startswith("now_") else "$id" if isinstance(value, str) else "$n": kind}
    if isinstance(value, dict):
        return {key: _walk(each, f"{path}.{key}", rules, base, now) for key, each in value.items()}
    if isinstance(value, list):
        serial = f"{path}[*].seq"
        if rules.get(serial) == SERIAL:
            serials = [pick(each, "$.seq") for each in value]
            # 一路变大或一路变小、没有重的才放过，不是就按普通字段比。
            if (not all(isinstance(each, int) for each in serials) or len(set(serials)) != len(serials)
                    or serials not in (sorted(serials), sorted(serials, reverse=True))):
                rules = {name: kind for name, kind in rules.items() if name != serial}
        return [_walk(each, f"{path}[*]", rules, base, now) for each in value]
    if isinstance(value, str):
        if ISO_RE.fullmatch(value):
            return {"$iso": _plain(round(seconds(value) - base, 3))}
        cursor = CURSOR_RE.fullmatch(value)
        if cursor and abs(float(cursor[1]) - base) <= BASE_SPAN:
            return {"$at": [_plain(round(float(cursor[1]) - base, 3)), cursor[2]]}
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if abs(value - base) <= BASE_SPAN:
            return {"$t": _plain(value - base)}
        if abs(value / 1000 - base) <= BASE_SPAN:
            return {"$ms": _plain(value - base * 1000)}
        return _plain(value)
    return value


def _later(kind: str) -> tuple[str, int]:
    """``now_s+7d`` 拆成 now_s 和往后的秒数。"""
    name, _, days = kind.partition("+")
    return name, int(days.removesuffix("d") or 0) * 86400


def _looks_right(value: object, kind: str, now: float) -> bool:
    if not kind.startswith("now_"):
        return isinstance(value, (str, int)) and not isinstance(value, bool) and re.fullmatch(kind, str(value)) is not None
    name, later = _later(kind)
    if name == "now_iso":
        if not isinstance(value, str) or not ISO_RE.fullmatch(value):
            return False
        at = seconds(value)
    else:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        at = value / 1000 if name == "now_ms" else value
    return now - NOW_BEFORE <= at - later <= now + NOW_AFTER


def _plain(number: float) -> int | float:
    return int(number) if isinstance(number, float) and number.is_integer() else number


def _type_of(value: object) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if is_token(value):
        name, amount = next(iter(value.items()))
        return "str" if name in ("$iso", "$at", "$id") or str(amount).startswith("now_iso") else "number"  # 记号代表的原值是什么类型。
    return type(value).__name__


def compare(expected: object, actual: object, path: str = "$") -> list[Diff]:
    """两份规整过的答案差在哪，逐个字段指到路径。列表里的对象按 key 对齐：少一行、换了先后各报一处，不会从那行起处处不同。"""
    if _type_of(expected) != _type_of(actual):
        return [Diff(path, TYPE, expected, actual)]
    if isinstance(expected, list):
        return _compare_lists(expected, actual, path)
    if not isinstance(expected, dict) or is_token(expected):
        return [] if expected == actual else [Diff(path, VALUE, expected, actual)]
    out = []
    for key in sorted(expected.keys() | actual.keys()):
        where = f"{path}.{key}"
        if key not in actual:
            out.append(Diff(where, MISSING, expected[key], None))
        elif key not in expected:
            out.append(Diff(where, EXTRA, None, actual[key]))
        else:
            out += compare(expected[key], actual[key], where)
    return out


def _compare_lists(expected: list, actual: list, path: str) -> list[Diff]:
    name = next((name for name in IDENTITY if _names_each(expected, name) and _names_each(actual, name)), None)
    out = []
    if name is None:
        rows = [(f"{path}[{i}]", expected[i:i + 1], actual[i:i + 1]) for i in range(max(len(expected), len(actual)))]
    else:
        want, got = ({each[name]: each for each in side} for side in (expected, actual))
        shared = [[key for key in side if key in want and key in got] for side in (want, got)]
        if shared[0] != shared[1]:
            out.append(Diff(path, ORDER, *shared))
        rows = [(f"{path}[{name}={key}]", [want[key]] if key in want else [], [got[key]] if key in got else [])
                for key in dict.fromkeys([*want, *got])]
    for where, left, right in rows:
        if not right:
            out.append(Diff(where, MISSING, left[0], None))
        elif not left:
            out.append(Diff(where, EXTRA, None, right[0]))
        else:
            out += compare(left[0], right[0], where)
    return out


def _names_each(rows: list, name: str) -> bool:
    """``rows`` 每一项都是对象，并且 ``name`` 字段各不相同，能拿来认行。"""
    names = [each.get(name) for each in rows if isinstance(each, dict)]
    return len(names) == len(rows) and all(isinstance(each, (str, int)) for each in names) and len(set(names)) == len(names)
