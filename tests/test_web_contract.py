"""网页接口约定对照台的自检（tests/support/web_contract，用法见 docs/testing.md「网页接口约定对照台」）。

这里不起旧服务端：标准答案和现用服务端对不对得上，由 web/scripts/api-contract.test.mjs 在构建出服务端以后跑。
"""
from __future__ import annotations

import datetime as dt
import importlib
import json
import re
import time
import types
import unittest
from collections.abc import Iterator
from unittest import mock

from support import REPO
from support.web_contract import registry, rules, runner, servers, shapes, state_hooks

BASE = 1_796_000_000  # 随便一个固定的基准时刻。
NOW = BASE + 5.0
WEB_SERVER = REPO / "web" / "server"
STRUCTURED = ("json", "sse")  # 回答读出来是对象或列表的用例；其余是图片、附件和分享页，整段比。
MUTATIONS = {"缺字段": rules.MISSING, "类型不同": rules.TYPE, "值不同": rules.VALUE}
# 类型里有、标准答案里没有的字段和原因。只许变短：样本带上了就从这里删掉。
NOT_CARRIED = {
    "按需取内容的操作（产物、笔记、历史搜索、提炼、云文档、群聊辅助）的回执；接这些操作时再补样本": (
        "ArtifactFetchFallback.*", "ArtifactFetchFile.*", "ArtifactFetchImage.*", "ArtifactFetchText.*", "BranchDistillResult.*",
        "HistorySearchGroup.*", "HistorySearchHit.*", "HistorySearchResult.*", "HistorySearchStopped.*", "ImAssistResult.*",
        "NoteDocComment.*", "NoteDocComments.*", "NoteDocReply.*", "NoteDocView.*", "NoteOpConflict.*", "NoteOpDoc.*",
        "NoteOpResult.*", "ShareDocResult.*", "OutboxStatus.picked_at"),
    "带 wait 参数、等的时候正好有回执才有": ("OutboxResponse.picked_at", "OutboxResponse.waited"),
    "旧服务端拼答案时去掉了，页面收不到": ("SettingsAsks.at",),
    "旧服务端存回执时就去掉了：删掉的条目只留类型和编号": ("SyncDeleted.ver",),
    "话题配置里的开工预选不带设备，旧服务端读的时候去掉；设置里的那份原样透传": ("LaunchPreselect.device",),
    "等用户的话题超过 500 个才有": ("SettingsAsks.waiting_keys_truncated",),
    "只搜一个字、翻了 8000 轮还没翻完才有": ("SearchResult.truncated",),
}
# 可以每次都不一样的位置，一共就这些：别的都是页面要看的内容，登记成随机的就再也比不出来。要加先在这里写上。
MAY_VARY = {
    "$.cursor", "$.synced_at", "$.at", "$.created_at", "$.outbox[*].created_at", "$[*].created_at", "$.expires_at", "$.error.timestamp",  # 时刻
    "$.data_rev", "$.patched.data_rev", "$.questions_hash",  # 库的版本
    "$.seq", "$.outbox[*].seq", "$.id", "$.token", "$[*].token", "$.url", "$[*].url",  # 编号
}


def _generic(path: str) -> str:
    return re.sub(r"\[[^\]]*\]", "[*]", path)


def _places(value: object, path: str = "$") -> Iterator[tuple[str, dict, str]]:
    """``value`` 里每一个对象字段：（不分是列表第几项的路径，所在的对象，字段名）。"""
    if isinstance(value, list):
        for each in value:
            yield from _places(each, f"{path}[*]")
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield f"{path}.{key}", value, key
            yield from _places(inner, f"{path}.{key}")


def _slices(body: object) -> Iterator[object]:
    """``body`` 拆成小块，路径不变：每个字段一块，字段是列表就每一行一块。"""
    if isinstance(body, list):
        yield from ([each] for each in body)
        return
    for key, value in body.items():
        if isinstance(value, list) and value:
            yield from ({key: [each]} for each in value)
        else:
            yield {key: value}


def _mutated(value: object, how: str) -> object:
    if how == "类型不同":
        return 7 if isinstance(value, (str, dict, list)) else "七"
    if isinstance(value, bool):
        return not value
    if isinstance(value, str) and rules.ISO_RE.fullmatch(value):
        return rules.iso(rules.seconds(value) - 3600)  # 早一小时：业务时间差了，“刚才”也不像了。
    if isinstance(value, (int, float)):
        return value - (3_600_000 if value > 1e11 else 3600)  # 毫秒的时刻也早一小时。
    return f"{value}改"


def _put(body: object, path: str, value: object) -> None:
    *steps, last = [int(index) if index else name for name, index in re.findall(r"\.(\w+)|\[(\d+)\]", path)]
    for step in steps:
        body = body[step]
    body[last] = value


class _Replay:
    """把标准答案换成真时刻照原样答回去的服务；``spoil`` 是给某个用例的回答动手脚。"""

    name = "replay"

    def __init__(self, cases: list[registry.Case], spoil: dict | None = None):
        self.left = iter(registry.ordered(cases))
        self.spoil = spoil or {}
        self.fed: list[dict] = []
        self.said: dict[str, object] = {}

    def feed(self, batch: dict) -> None:
        self.fed.append(batch)

    def request(self, method: str, target: str, body: object = None, events: int = 0) -> runner.Reply:
        case = next(self.left)
        answer = runner.recorded(case.id)
        now = time.time()
        raw = rules.materialize(answer["body"], self._base(), now)
        for (path, other, there), how in zip(case.versus, answer.get("versus", {}).values()):
            before = rules.pick(self.said[other], there)
            _put(raw, path, {"没变": before, "变了": f"{len(self.said):032x}", "变大": isinstance(before, int) and before + 1}[how])
        self.said[case.id] = raw
        if case.id in self.spoil:
            self.spoil[case.id](raw)
        return runner.Reply(answer["status"], {"content-type": answer["type"], **{name: answer[name] for name in case.headers}},
                            json.dumps(raw).encode() if answer["type"] == "application/json" else b"")

    def _base(self) -> int:
        return self.fed[0]["items"][0]["ver"] // 1000


class RegistryTest(unittest.TestCase):
    def test_every_route_of_the_old_server_is_compared_or_listed_with_why_not(self):
        found = {f"GET /{name}" for name in ("pair", "healthz", "openapi/selfhost/backup")}  # 不走控制器的三个，写在 routes.ts 里。
        plain = (WEB_SERVER / "selfhost" / "routes.ts").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"export function (\w+)Handler\(", plain), ["health", "backup", "pair"])
        for file in WEB_SERVER.rglob("*.controller.ts"):
            prefix = ""
            for kind, paths in re.findall(r"@(Controller|Get|Post|Put|Patch|Delete|All)\(([^)]*)\)", file.read_text(encoding="utf-8")):
                if kind == "Controller":
                    prefix = paths.strip("'")
                    continue
                for path in re.findall(r"'([^']*)'", paths) or [""]:
                    found.add(f"{kind.upper()} /" + "/".join(part.strip("/") for part in (prefix, path) if part.strip("/")))
        compared = {endpoint.id for endpoint in registry.ENDPOINTS}
        self.assertEqual(compared | registry.NOT_COMPARED.keys(), found)
        self.assertEqual(compared & registry.NOT_COMPARED.keys(), set())
        self.assertEqual(len(registry.ENDPOINTS), 43)

    def test_every_endpoint_has_a_case_and_every_case_a_recorded_answer(self):
        self.assertEqual({case.endpoint for case in registry.CASES}, {endpoint.id for endpoint in registry.ENDPOINTS})
        names = [case.id for case in registry.CASES]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), {path.stem for path in runner.ANSWERS.glob("*.json")})
        self.assertLessEqual(registry.HUB_SERVES, set(names))
        for case in registry.CASES:
            self.assertIn(case.batch, registry.BATCHES, case.id)
            self.assertIn(case.stage, registry.STAGES, case.id)

    def test_every_batch_can_be_asked_alone_with_what_it_needs(self):
        for batch in registry.BATCHES:
            cases = [case for case in registry.CASES if case.batch == batch]
            asked = runner.with_needed(cases)
            self.assertTrue({case.id for case in cases} <= {case.id for case in asked})
            known, before = {"fed_at", "hot_at", "burst_at", "settled_at"}, set()
            for case in registry.ordered(asked):
                self.assertLessEqual(set(re.findall(r"\{(\w+)\}", case.target)), known, case.id)
                self.assertLessEqual({other for _, other, _ in case.versus}, before, case.id)
                known |= {name for name, _ in case.save}
                before.add(case.id)

    def test_no_batch_is_asked_with_a_case_of_a_later_one(self):
        """接批 1 时只问批 1 的：批 3、批 6 的写操作直连服务还没有，批 1 的答案里也不能有它们留下的内容。"""
        for batch in registry.BATCHES:
            late = [case.id for case in runner.with_needed(registry.up_to(batch)) if case.batch > batch]
            self.assertEqual(late, [], f"问到批 {batch} 为止，带进了更晚的用例")
        for case in registry.CASES:
            late = [write.id for write in registry.writes_before(case) if write.batch > case.batch]
            self.assertEqual(late, [], f"{case.id}（批 {case.batch}）的答案录在更晚批次的写操作之后")

    def test_the_answers_carry_every_field_the_page_can_get(self):
        missing = shapes.missing({case.id: runner.recorded(case.id) for case in registry.CASES})
        excused = {name for names in NOT_CARRIED.values() for name in names}
        whole = {name.removesuffix(".*") for name in excused if name.endswith(".*")}
        self.assertEqual({name for name in missing if name.split(".")[0] not in whole and name not in excused}, set(), "样本漏带")
        self.assertEqual({name for name in excused if name not in missing and name.removesuffix(".*") not in
                          {each.split(".")[0] for each in missing}}, set(), "样本带上了，从 NOT_CARRIED 里删掉")

    def test_what_is_taken_as_passed_on_whole_really_is(self):
        """不逐个看字段的类型，答案里的每一块都要和样本里的一模一样：旧服务端动过一个字，就不能算原样透传。"""
        def objects(value: object) -> Iterator[str]:
            if isinstance(value, dict):
                yield json.dumps(value, sort_keys=True)
            for each in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
                yield from objects(each)

        fed = {text for name in runner.SAMPLES for text in objects(runner.sample(name))}
        passed = shapes.passed_as_is({case.id: runner.recorded(case.id) for case in registry.CASES})
        self.assertEqual({name for name, _ in passed}, shapes.PASSED_AS_IS, "没有样本的，说不出是不是原样")
        for name, value in passed:
            self.assertIn(json.dumps(value, sort_keys=True), fed, f"{name} 不是原样交出来的，从 PASSED_AS_IS 里删掉")

    def test_the_shapes_are_read_however_the_type_is_written(self):
        """多行的联合、没导出的接口、写在字段里的对象，都要读得到。"""
        self.assertIn("ArtifactFetchBase.ext", {f"{shape.name}.{name}" for shape in shapes.shapes_in("ArtifactFetchBase", "") for name, *_ in shape.fields})
        self.assertGreater(len(shapes.shapes_in("NativeCanvasSpec", "")), 2)
        self.assertIn("RoomReadResponse.items", shapes.reachable("RoomReadResponse"))

    def test_the_samples_write_every_moment_as_one(self):
        """样本里的时刻都要写成记号：直接写成数的，喂的时候不会跟着换，规整时又会被当成时刻，答案一天一个样。"""
        def leaves(value: object) -> Iterator[object]:
            inside = value.values() if isinstance(value, dict) else value if isinstance(value, list) else None
            if inside is None:
                yield value
            for each in inside or ():
                yield from leaves(each)

        for name in runner.SAMPLES:
            for value in leaves(json.loads((runner.ITEMS / f"{name}.json").read_text(encoding="utf-8"))):
                if isinstance(value, str):
                    self.assertFalse(rules.ISO_RE.fullmatch(value) or rules.CURSOR_RE.fullmatch(value), f"{name} 里的 {value}")
                elif isinstance(value, (int, float)):
                    self.assertFalse(1e9 < abs(value) < 4e9 or 1e12 < abs(value) < 4e12, f"{name} 里的 {value}")

    def test_the_sample_topics_read_as_the_main_process_would_write_them(self):
        from covey.app.web import web_collect

        for name in runner.SAMPLES:
            batch = runner.sample(name)
            for item in [*batch["items"], *batch.get("ack_items", [])]:
                if item["type"] != "topic":
                    continue
                data = item["data"]
                with self.subTest(sample=name, topic=item["key"]):
                    self.assertEqual(data["state"], web_collect.STATE_BY_TONE[data["tone"]])
                    self.assertEqual(data["view"], web_collect.topic_view(
                        data["tone"], kind=data["kind"], board=data.get("board"), unseen=data["unseen"],
                        by_member=data.get("started_by", {}).get("by") == "member"))


class CompareTest(unittest.TestCase):
    def test_a_recorded_answer_survives_the_round_trip(self):
        for case in registry.CASES:
            body = runner.recorded(case.id)["body"]
            if case.read_as in STRUCTURED:
                self.assertEqual(rules.compare(body, rules.normalize(case.endpoint, rules.materialize(body, BASE, NOW), BASE, NOW)), [], case.id)

    def test_a_change_to_any_field_of_any_answer_is_reported_where_it_is(self):
        """必败：每个接口的回答里每一个字段，少了、类型变了、值变了，都要报出来，并且报在它自己的位置上。"""
        tried = dict.fromkeys(MUTATIONS, 0)
        seen = set()
        for case in registry.CASES:
            if case.read_as not in STRUCTURED:
                continue
            for expected in _slices(runner.recorded(case.id)["body"]):
                raw = rules.materialize(expected, BASE, NOW)
                for path, owner, key in list(_places(raw)):
                    if (case.endpoint, path) not in seen:
                        seen.add((case.endpoint, path))
                        self._spoil(case, expected, raw, path, owner, key, tried)
        self.assertGreater(min(tried.values()), 1000, tried)

    def _spoil(self, case: registry.Case, expected: object, raw: object, path: str, owner: dict, key: str, tried: dict) -> None:
        kept, order = owner[key], list(owner.items())
        for how, kind in MUTATIONS.items():
            if how == "值不同" and (kept is None or isinstance(kept, (dict, list))):
                continue  # 空值没有别的同类值；对象和列表的值在它们里面的字段上变。
            if how == "缺字段":
                del owner[key]
            else:
                owner[key] = _mutated(kept, how)
            diffs = rules.compare(expected, rules.normalize(case.endpoint, raw, BASE, NOW))
            owner.clear()
            owner.update(order)
            where = [(_generic(diff.path), diff.kind) for diff in diffs]
            tried[how] += 1
            # 改了列表里拿来认行的那个字段，报的是这一行没了、多了一行。
            if (path, kind) not in where and not any(at.endswith("[*]") and path.startswith(at) for at, _ in where):
                self.fail(f"{case.id} 的 {path} {how}，没有报在原处：{where}")

    def test_the_kinds_of_difference_read_as_what_went_wrong(self):
        expected = {"at": {"$t": -300}, "asked": {"$iso": -60}, "n": 3, "gone": "x"}
        actual = rules.normalize("GET /api/me", {"at": str(BASE - 300), "asked": rules.iso(BASE - 61), "n": 3.0, "more": []}, BASE, NOW)
        self.assertEqual([str(diff) for diff in rules.compare(expected, actual)], [
            "$.asked  值不同，应为 {'$iso': -60}，得到 {'$iso': -61}",
            "$.at  类型不同，应为 {'$t': -300}，得到 '1795999700'",
            "$.gone  缺字段，应为 'x'",
            "$.more  多字段，得到 []",
        ])

    def test_status_type_headers_files_and_pages_are_compared_too(self):
        by_id = registry.by_id()
        plain = {"content-type": "image/png", "cache-control": "private", "x-image-variant": "thumb"}
        for case, headers, body in ((by_id["image.thumb"], plain, b"\x89PNG1"), (by_id["share.page"], {"content-type": "text/html"}, b"<p>1</p>")):
            good = runner.answer_of(case, runner.Reply(200, headers, body), BASE, NOW)
            wrong = [(404, headers, body), (200, headers, body + b"!"), *((200, {**headers, name: "text/plain"}, body) for name in headers)]
            for status, changed, sent in wrong:
                got = runner.answer_of(case, runner.Reply(status, changed, sent), BASE, NOW)
                self.assertNotEqual(rules.compare(good, got), [], (case.id, status, changed, sent))

    def test_rows_dropped_added_or_swapped_are_told_apart(self):
        rows = [{"key": "a", "seq": 1}, {"key": "b", "seq": 2}, {"key": "c", "seq": 3}]
        found = [(diff.path, diff.kind) for diff in rules.compare(rows, [rows[0], rows[2]])]
        self.assertEqual(found, [("$[key=b]", rules.MISSING)])
        self.assertEqual([(diff.path, diff.kind) for diff in rules.compare(rows[:2], rows)], [("$[key=c]", rules.EXTRA)])
        self.assertEqual([(diff.path, diff.kind) for diff in rules.compare(rows, rows[::-1])], [("$", rules.ORDER)])

    def test_a_volatile_field_is_let_through_only_when_it_looks_right(self):
        bad = {"now_iso": (rules.iso(NOW - 3600), rules.iso(NOW + 3600), "", None, NOW), "now_s": (NOW - 3600, str(int(NOW)), None, True),
               "now_ms": (NOW, rules.iso(NOW), None)}
        for rule in rules.VOLATILE:
            endpoint = registry.CASES[0].endpoint if rule.endpoint == "*" else rule.endpoint
            for value in bad.get(rule.kind, ("", "带空格 的", None, True, [])):
                body = value
                for part in reversed(re.findall(r"\.(\w+)|(\[\*\])", rule.path)):
                    body = [body] if part[1] else {part[0]: body}
                self.assertNotRegex(json.dumps(rules.normalize(endpoint, body, BASE, NOW)), r'"\$(now|id|n)"', f"{rule} 放过了 {value!r}")

    def test_only_the_registered_fields_are_volatile_and_only_where_that_is_agreed(self):
        used = set()
        for case in registry.CASES:
            body = runner.recorded(case.id)["body"]
            for path, owner, key in _places(body):
                if rules.is_token(owner[key]) and next(iter(owner[key])) in ("$now", "$id", "$n"):
                    used |= {(rule.endpoint, rule.path) for rule in rules.VOLATILE if rule.endpoint in (case.endpoint, "*") and rule.path == path}
        self.assertEqual({(rule.endpoint, rule.path) for rule in rules.VOLATILE}, used, "没用上的规则删掉")
        self.assertEqual({rule.path for rule in rules.VOLATILE}, MAY_VARY)

    def test_the_answers_say_whether_each_number_changed_when_it_should(self):
        said = [(case.id, path, how) for case in registry.CASES if case.versus
                for path, how in runner.recorded(case.id)["versus"].items()]
        self.assertEqual([each for each in said if each[2] not in ("没变", "变了", "变大")], [])
        self.assertEqual((rules.versus("a", "a"), rules.versus("a", "b"), rules.versus(2, 1), rules.versus(1, 2), rules.versus(None, 1)),
                         ("没变", "变了", "变大", "变小", "没有"))

    def test_serial_numbers_of_a_list_must_keep_going_one_way(self):
        def normal(*serials: object) -> list:
            body = {"outbox": [{"op_id": f"op-{index}", "seq": each} for index, each in enumerate(serials)]}
            return [each["seq"] for each in rules.normalize("GET /api/room", body, BASE, NOW)["outbox"]]

        taken = {"$n": rules.SERIAL}
        self.assertEqual((normal(3, 5, 9), normal(9, 5)), ([taken] * 3, [taken] * 2))
        for serials in ((1, 1), (3, 5, 4), (3, None)):
            self.assertEqual(normal(*serials), [*serials])

    def test_a_share_pages_moments_are_taken_out_only_where_they_stand(self):
        at = dt.datetime.fromtimestamp(NOW, dt.timezone(dt.timedelta(hours=8)))
        now, week, wrong = (f"{at + dt.timedelta(days=days):%Y-%m-%d %H:%M}" for days in (0, 7, 8))
        page = "<span>导出于 {}</span><span>有效期至 {}</span><p>会议 {} 开始</p>"
        self.assertEqual(rules.normalize_text("GET /share/:token", page.format(now, week, now), NOW), page.format("{now}", "{now+7d}", now))
        self.assertEqual(rules.normalize_text("GET /share/:token", page.format(wrong, wrong, now), NOW), page.format(wrong, wrong, now))

    def test_moments_are_read_the_way_python_3_10_can(self):
        def strict(text: str) -> dt.datetime:
            self.assertRegex(text, r"T\d{2}:\d{2}:\d{2}(\.\d{3}|\.\d{6})?[+-]\d{2}:\d{2}\Z", "3.10 的 fromisoformat 只认这几种写法")
            return dt.datetime.fromisoformat(text)

        moments = types.SimpleNamespace(datetime=mock.Mock(wraps=dt.datetime), timezone=dt.timezone)
        moments.datetime.fromisoformat.side_effect = strict
        with mock.patch.object(rules, "dt", moments):
            for tail in ("Z", ".5Z", ".65+00:00", ".123+00:00", ".123456+00:00", ".1234567Z"):  # 数据库写的会省掉末尾的 0。
                text = dt.datetime.fromtimestamp(NOW, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + tail
                self.assertEqual(rules.normalize("GET /api/room", {"cursor": text}, BASE, NOW), {"cursor": {"$now": "now_iso"}}, text)
        self.assertEqual(moments.datetime.fromisoformat.call_count, 6)


class RunnerTest(unittest.TestCase):
    CASES = [case for case in registry.CASES if case.read_as == "json"]

    def test_a_server_that_answers_the_same_passes_and_one_wrong_field_fails_its_case(self):
        self.assertEqual(runner.differences(runner.run(_Replay(self.CASES), self.CASES)), {})
        spoil = {
            "snapshot": lambda body: body["topics"][0].update(state="做完了"),
            "turns.running": lambda body: body["turns"][-1].update(seq="3"),
            "project": lambda body: body.pop("checklist"),
            "turns.waiting": lambda body: body["question"].update(state="answered"),
            "hot.snapshot.since": lambda body: body.update(data_rev="0" * 32),  # 变过了还是老版本号：页面会以为没有新内容。
        }
        found = runner.differences(runner.run(_Replay(self.CASES, spoil), self.CASES))
        self.assertEqual({name: [(_generic(diff.path), diff.kind) for diff in diffs] for name, diffs in found.items()}, {
            "snapshot": [("$.body.topics[*].state", rules.VALUE)],
            "turns.running": [("$.body.turns[*].seq", rules.TYPE)],
            "project": [("$.body.checklist", rules.MISSING)],
            "turns.waiting": [("$.body.question.state", rules.VALUE)],
            "hot.snapshot.since": [("$.versus.$.data_rev 比 snapshot.compact 的 $.data_rev", rules.VALUE)],
        })
        self.assertIn("turns.running（GET /api/topics/:key/turns，批 1）：1 处不同", runner.report(found))


class HubTest(unittest.TestCase):
    def test_the_hub_serves_what_is_registered_and_nothing_silently(self):
        """接上一个用例就登记一个：登记了的和标准答案一处不差；没登记的，直连服务要答“没有这个接口”，不是别的。

        只看状态码不够：库里没有样本，已经做了的接口也会答 404（没这个话题），崩了是 500。所以认它分发请求时的那句话。
        """
        served = [case for case in registry.CASES if case.id in registry.HUB_SERVES]
        with servers.HubServer() as hub:
            for case in registry.CASES:
                if case.id in registry.HUB_SERVES:
                    continue
                target = re.sub(r"\{\w+\}", "0" * 32, case.target)
                reply = hub.request(case.endpoint.split(" ")[0], target, rules.materialize(case.body, BASE))
                self.assertEqual((reply.status, json.loads(reply.body)["message"]), (404, f"not found: {target.split('?')[0]}"),
                                 f"{case.id} 直连服务已经在答了，对照过以后登记进 HUB_SERVES")
            if served:
                answers = runner.run(hub, runner.with_needed(served))
                found = runner.differences({case.id: answers[case.id] for case in served})
                self.assertEqual(found, {}, runner.report(found))
        self.assertFalse(hub.page_dir.exists(), "页面库建在家目录里，跑完要删")


class StateHookTest(unittest.TestCase):
    def test_the_two_state_computations_differ_exactly_where_listed(self):
        self.assertEqual(state_hooks.differences(), state_hooks.KNOWN_DIFFERENCES)

    def test_every_hook_names_functions_that_exist(self):
        for hook in state_hooks.HOOKS:
            for place in filter(None, (hook.main, hook.hub)):
                with self.subTest(hook=hook.id, place=place):
                    module, name = place.split(":")
                    if module.endswith(".ts"):
                        self.assertIn(f"export function {name}(", (REPO / module).read_text(encoding="utf-8"))
                        continue
                    found = importlib.import_module(module)
                    for part in name.split("."):
                        found = getattr(found, part)
            self.assertEqual(hook.hub_says is None, not hook.hub, hook.id)
            self.assertLessEqual(set(hook.only), {case.id for case in state_hooks.SITUATIONS}, hook.id)

    def test_they_are_brought_together_in_the_batch_the_registry_says(self):
        self.assertIn("状态函数共用", registry.BATCHES[state_hooks.BATCH])

    def test_every_state_the_page_shows_has_a_situation(self):
        from covey.core import look

        tones = {next(hook for hook in state_hooks.HOOKS if hook.id == "tone").main_says(case) for case in state_hooks.SITUATIONS}
        self.assertEqual(tones, set(look.STATES))


if __name__ == "__main__":
    unittest.main()
