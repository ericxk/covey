"""按用例向一台服务发请求，把回答收成可比的答案；读写录下的标准答案。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
from typing import NamedTuple, Protocol

from . import registry, rules

HERE = Path(__file__).resolve().parents[2]
ITEMS = HERE / "fixtures" / "web_contract"
SAMPLES = ("items", "hot", "burst", "settled")  # 依次喂：开始时有的，之后变了的，一口气变得太多的，后几批写操作的回执。
SAMPLE_STAGE = {"items": "read"}  # 每批样本喂在哪个阶段的用例之前；没写的和阶段同名。
ANSWERS = HERE / "golden" / "web_contract"


class Reply(NamedTuple):
    status: int
    headers: dict[str, str]
    body: bytes


class Server(Protocol):
    """一台能对照的服务。"""

    name: str

    def feed(self, batch: dict) -> None:
        """收下一批样本：``items``、``deleted``、``images``，和写操作的回执 ``acks``（随带的条目在 ``ack_items``）。"""

    def request(self, method: str, target: str, body: object = None, events: int = 0) -> Reply:
        """登录着发一个请求。``events`` 不为 0 时回答是事件流，读到这么多条就断开。"""


def sample(name: str) -> dict:
    """``name`` 这批样本。没写 ``rev`` 的用内容的哈希，没写 ``ver`` 的用这一批的序号：回答会原样带出，每次都要一样。"""
    batch = json.loads((ITEMS / f"{name}.json").read_text(encoding="utf-8"))
    order = {"$ms": SAMPLES.index(name)}
    for each in [*batch["items"], *batch.get("ack_items", [])]:
        each.setdefault("rev", hashlib.sha256(json.dumps(each["data"], sort_keys=True).encode()).hexdigest()[:12])
        each.setdefault("ver", order)
    for each in batch.get("deleted", []):
        each.setdefault("ver", order)
    return batch


def answer_of(case: registry.Case, reply: Reply, base: int, now: float, before: dict[str, object] | None = None) -> dict:
    """``reply`` 收成答案：状态码、内容类型、用例点名的响应头和规整过的正文。``before`` 是先前各用例没规整过的正文，
    用例的 ``versus`` 和它们比。"""
    mime = reply.headers.get("content-type", "").split(";")[0].strip()
    out = {"status": reply.status, "type": mime}
    for name in case.headers:
        out[name] = reply.headers.get(name, "")
    if case.versus:
        raw = _json_of(reply)
        out["versus"] = {f"{path} 比 {other} 的 {there}": rules.versus(rules.pick(raw, path), rules.pick((before or {}).get(other), there))
                         for path, other, there in case.versus}
    if mime == "application/json":
        body = rules.normalize(case.endpoint, json.loads(reply.body), base, now)
    elif case.read_as == "sse" and mime == "text/event-stream":
        body = [rules.normalize(case.endpoint, each, base, now) for each in _sse_events(reply.body.decode("utf-8"))]
    elif case.read_as == "text":
        body = rules.normalize_text(case.endpoint, reply.body.decode("utf-8"), now)
    else:
        body = {"bytes": len(reply.body), "sha256": hashlib.sha256(reply.body).hexdigest()}
    return {**out, "body": body}


def _json_of(reply: Reply) -> object:
    return json.loads(reply.body) if reply.headers.get("content-type", "").startswith("application/json") else None


def _sse_events(text: str) -> list[dict]:
    events = []
    for block in text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "data" in fields:
            events.append({**fields, "data": json.loads(fields["data"])})
    return events


def run(server: Server, cases: list[registry.Case]) -> dict[str, dict]:
    """把样本喂给 ``server`` 并依次问 ``cases``，每个用例一份答案。"""
    base = int(time.time())
    known: dict[str, str] = {}
    answers: dict[str, dict] = {}
    said: dict[str, object] = {}
    coming = list(SAMPLES)
    for case in registry.ordered(cases):
        # 不问某个阶段的用例，它那批样本照喂：标准答案是喂过以后录的。
        while coming and registry.STAGES.index(SAMPLE_STAGE.get(coming[0], coming[0])) <= registry.STAGES.index(case.stage):
            name = coming.pop(0)
            known["fed_at" if name == SAMPLES[0] else f"{name}_at"] = rules.iso(time.time())
            server.feed(rules.materialize(sample(name), base))
        target = case.target
        for name, value in known.items():
            target = target.replace(f"{{{name}}}", value)
        method = case.endpoint.split(" ")[0]
        reply = server.request(method, target, rules.materialize(case.body, base), case.events)
        answers[case.id] = answer_of(case, reply, base, time.time(), said)
        said[case.id] = _json_of(reply)
        for name, path in case.save:
            known[name] = str(rules.pick(said[case.id], path) or "")
    return answers


def with_needed(cases: list[registry.Case]) -> list[registry.Case]:
    """``cases`` 加上它们要先跑的：存值给它们用的、拿来比的，和排在前面、改了它们看得到的内容的写操作。

    只带同一批和更早批次的写操作：后几批的接口直连服务还没有，也不该影响前几批的答案（tests/test_web_contract.py 查着先后）。
    """
    by_id, needed, todo = registry.by_id(), {}, list(cases)
    while todo:
        case = todo.pop()
        if case.id in needed:
            continue
        needed[case.id] = case
        used = set(re.findall(r"\{(\w+)\}", case.target))
        todo += [each for each in registry.CASES if used & {name for name, _ in each.save}]
        todo += [by_id[other] for _, other, _ in case.versus]
        todo += [each for each in registry.writes_before(case) if each.batch <= case.batch]
    return [case for case in registry.CASES if case.id in needed]


def answer_path(case_id: str) -> Path:
    return ANSWERS / f"{case_id}.json"


def recorded(case_id: str) -> dict:
    return json.loads(answer_path(case_id).read_text(encoding="utf-8"))


def record(answers: dict[str, dict]) -> None:
    """``answers`` 写成标准答案，一个用例一个文件；用例没了的文件一起删掉。"""
    ANSWERS.mkdir(parents=True, exist_ok=True)
    for path in ANSWERS.glob("*.json"):
        if path.stem not in answers:
            path.unlink()
    for name, answer in answers.items():
        answer_path(name).write_text(json.dumps(answer, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def differences(answers: dict[str, dict]) -> dict[str, list[rules.Diff]]:
    """每个用例和标准答案差在哪，只列有差的。"""
    found = {name: rules.compare(recorded(name), answer) for name, answer in answers.items()}
    return {name: diffs for name, diffs in found.items() if diffs}


def report(found: dict[str, list[rules.Diff]], shown: int = 20) -> str:
    """``found`` 写成逐行的说明，每个用例最多列 ``shown`` 处，余下的写明条数。"""
    lines = []
    for name, diffs in found.items():
        case = registry.by_id()[name]
        lines.append(f"{name}（{case.endpoint}，批 {case.batch}）：{len(diffs)} 处不同")
        lines += [f"  {diff}" for diff in diffs[:shown]]
        if len(diffs) > shown:
            lines.append(f"  …… 另有 {len(diffs) - shown} 处")
    return "\n".join(lines)
