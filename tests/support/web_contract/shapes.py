"""标准答案有没有把页面用到的字段都带上：照 web/shared 里的 TypeScript 类型，逐个字段看答案里出现过没有。

样本没带的字段，对照时两边都没有，直连服务漏了也看不出来。所以漏带的要么补进样本，要么写进测试里的例外并说明原因。

只认这几份文件里实际用到的写法：接口（带 extends、类型参数）、别名、联合与交叉、写在字段里的对象、Record、Omit、Pick 和只包一层的
工具类型。字段写成 ``接口.字段``；写在字段里的对象没有名字，写成 ``接口.字段.里面的字段``。
"""
from __future__ import annotations

from collections.abc import Iterator
import functools
from pathlib import Path
import re
from typing import NamedTuple

from . import registry, rules

SHARED = Path(__file__).resolve().parents[3] / "web" / "shared"
SOURCES = ("api.interface.ts", "shareHtml.ts")
# 主进程算好、旧服务端整个原样交给页面的数据：里面有什么它不看，不必逐个字段带到。是不是真的原样，测试拿标准答案和样本对。
PASSED_AS_IS = frozenset({"SettingsData", "HomeFiles", "MainMemoryData", "PluginIndexData", "PluginDetailData", "TidyProposal",
                          "TidyLastRun", "UsageReportPeriodData", "UsageReportView", "DeliveryPipeline", "PluginOpResultData"})
_WRAPPERS = ("Array", "Partial", "Readonly", "Required", "NonNullable")  # 只包一层，里面的字段照旧。
_LITERALS = re.compile(r"\|?\s*'[^']*'(?:\s*\|\s*'[^']*')*")


class Shape(NamedTuple):
    """一个对象类型。``fields`` 是（字段，类型，可不可以不带）。"""

    name: str
    fields: tuple[tuple[str, str, bool], ...]

    def fits(self, value: dict) -> bool:
        """``value`` 是不是这个类型：不能少的字段都在，写死的文字也对得上（联合类型靠它分辨是哪一种）。"""
        for name, kind, optional in self.fields:
            if name not in value:
                if not optional:
                    return False
            elif isinstance(value[name], str) and _LITERALS.fullmatch(kind.strip()) and f"'{value[name]}'" not in kind:
                return False
        return True


@functools.cache
def _source() -> str:
    text = "\n".join((SHARED / name).read_text(encoding="utf-8") for name in SOURCES)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _until_closed(text: str, start: int, ends: str) -> int:
    """``text`` 从 ``start`` 起第一个不在括号里的 ``ends`` 字符的位置。"""
    depth = 0
    for at in range(start, len(text)):
        if depth == 0 and text[at] in ends:
            return at
        depth += (text[at] in "{([<") - (text[at] in "})]>" and text[at - 1] != "=")
    return len(text)


def _split(text: str, by: str) -> list[str]:
    out, at = [], 0
    while at < len(text):
        end = _until_closed(text, at, by)
        out.append(text[at:end].strip())
        at = end + 1
    return [each for each in out if each]


def _members(body: str) -> tuple[tuple[str, str, bool], ...]:
    found = (re.match(r"(?:readonly\s+)?(\w+)(\??):\s*(.+)", each, re.S) for each in _split(body, ";"))
    return tuple((each[1], each[3], bool(each[2])) for each in found if each)  # 不匹配的是 [k: string]: unknown。


@functools.cache
def _declared(name: str) -> tuple[str, tuple[str, ...], str, str] | None:
    """``name`` 的声明：interface 或 type、类型参数、继承了谁、正文；没有就是 None。"""
    head = re.search(rf"^(?:export )?(interface|type) {name}(?:<([^{{=]*?(?:=[^{{=]*?)?)>)?(?: extends ([^{{]+))? (?:\{{|=)", _source(), re.M)
    if head is None:
        return None
    params = tuple(re.match(r"\w+", each)[0] for each in _split(head[2] or "", ","))
    end = _until_closed(_source(), head.end(), "}" if head[1] == "interface" else ";")
    return head[1], params, head[3] or "", _source()[head.end():end]


@functools.cache
def shapes_in(kind: str, where: str) -> tuple[Shape, ...]:
    """写在 ``where`` 的类型 ``kind`` 里提到的对象类型；别名、泛型和工具类型展开成它写的。"""
    out: list[Shape] = []
    at = 0
    while at < len(kind):
        if kind[at] == "{":
            end = _until_closed(kind, at + 1, "}")
            out.append(Shape(where, _members(kind[at + 1:end])))
            at = end + 1
            continue
        word = re.compile(r"'[^']*'|`[^`]*`|[A-Za-z_]\w*").match(kind, at)
        at = word.end() if word else at + 1
        if word is None or not word[0][0].isupper():
            continue
        args: list[str] = []
        if kind[at:at + 1] == "<":
            end = _until_closed(kind, at + 1, ">")
            args, at = _split(kind[at + 1:end], ","), end + 1
        out += _named(word[0], args, where)
    return tuple(out)


def _named(name: str, args: list[str], where: str) -> list[Shape]:
    if name in PASSED_AS_IS:
        return [Shape(name, ())]
    if name in _WRAPPERS:
        return [*shapes_in(args[0], where)]
    if name == "Record":
        return [*shapes_in(args[1], where)]
    if name in ("Omit", "Pick"):
        chosen = set(re.findall(r"'([^']*)'", args[1]))
        return [each._replace(fields=tuple(field for field in each.fields if (field[0] in chosen) == (name == "Pick")))
                for each in shapes_in(args[0], where)]
    found = _declared(name)
    if found is None:
        return []
    keyword, params, bases, body = found
    for param, given in zip(params, args):
        body = re.sub(rf"\b{param}\b", given, body)
    if keyword == "type":
        return [*shapes_in(body, name)]
    fields = {field[0]: field for base in shapes_in(bases, name) for field in base.fields}
    fields |= {field[0]: field for field in _members(body)}
    return [Shape(name, tuple(fields.values()))]


def reachable(kind: str) -> set[str]:
    """从类型 ``kind`` 起能走到的全部字段，写成 ``接口.字段``。"""
    out, todo, seen = set(), [*shapes_in(kind, kind)], set()
    while todo:
        shape = todo.pop()
        if shape in seen:
            continue
        seen.add(shape)
        for name, inner, _ in shape.fields:
            out.add(f"{shape.name}.{name}")
            todo += shapes_in(inner, f"{shape.name}.{name}")
    return out


def _objects(kind: str, value: object, where: str) -> Iterator[tuple[Shape, dict]]:
    """答案 ``value``（写在 ``where`` 的类型 ``kind``）里的每个对象，和它是哪个类型；看不出是哪一种时每种各给一次。"""
    if isinstance(value, list):
        for each in value:
            yield from _objects(kind, each, where)
    if not isinstance(value, dict) or rules.is_token(value):
        return
    fitting = [shape for shape in shapes_in(kind, where) if shape.fits(value)]
    if not fitting:  # Record<编号, 类型>：键是编号，值才是那个类型。
        for inner in value.values():
            yield from _objects(kind, inner, where)
    for shape in fitting:
        yield shape, value
        for name, inner, _ in shape.fields:
            if name in value:
                yield from _objects(inner, value[name], f"{shape.name}.{name}")


def _answered(answers: dict[str, dict]) -> Iterator[tuple[Shape, dict]]:
    """登记过类型的接口，``answers`` 里答成了的每个对象。"""
    kinds = {endpoint.id: endpoint.shape for endpoint in registry.ENDPOINTS if endpoint.shape}
    for case in registry.CASES:
        if case.endpoint in kinds and answers[case.id]["status"] < 300:
            yield from _objects(kinds[case.endpoint], answers[case.id]["body"], kinds[case.endpoint])


def missing(answers: dict[str, dict]) -> set[str]:
    """登记过类型的接口能带、``answers`` 里一次都没带的字段。"""
    want = {field for endpoint in registry.ENDPOINTS if endpoint.shape for field in reachable(endpoint.shape)}
    return want - {f"{shape.name}.{name}" for shape, value in _answered(answers) for name, *_ in shape.fields if name in value}


def passed_as_is(answers: dict[str, dict]) -> list[tuple[str, dict]]:
    """``answers`` 里每一块算作原样交出来的数据：（类型，内容）。"""
    return [(shape.name, value) for shape, value in _answered(answers) if shape.name in PASSED_AS_IS]
