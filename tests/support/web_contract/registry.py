"""旧前端用到的 43 个接口、每个接口的对照用例，和用例在哪一批由直连服务接上。

清单和 web/server 全部控制器里的路由逐条核对（tests/test_web_contract.py）：旧服务端加、删接口而这里没跟上就不过。不对照的路由
（登录、主进程推送、页面本身）列在 ``NOT_COMPARED``，每条写明为什么。
"""
from __future__ import annotations

import dataclasses

# 用例的先后：先喂 ``items.json``，依次跑 read 和 write（批 1 的写操作）；再喂 ``hot.json``（轮次收尾、状态变化、删除、回执），跑 hot；
# 喂 ``burst.json``（一口气变得比增量一次能回的还多），跑 burst；然后跑 later（批 3 起的写操作），喂 ``settled.json``（它们的回执），
# 跑 settled。后几批的写操作排在前几批的用例后面：接批 1 时答案里不能有批 3 才做的操作留下的内容。
STAGES = ("read", "write", "hot", "burst", "later", "settled")
BATCHES = {
    1: "看得全：设置类和主要查询的读接口、图片、已有的 4 种写操作",
    2: "快且不断：热字段覆盖、状态函数共用",
    3: "写得全：其余写操作、回执带数据、附件、已读水位",
    4: "长尾：搜索、统计、专项报告、插件面板",
    6: "收掉一键部署的那套服务端：分享",
}


@dataclasses.dataclass(frozen=True)
class Endpoint:
    """旧服务端的一个接口：``path`` 照控制器里的写法（``:key`` 是路径参数），``shape`` 是它答的类型
    （照 web/shared 里的写法；那里没给它定类型的留空，如图片、附件和只答一句成没成的）。"""

    method: str
    path: str
    what: str
    shape: str = ""

    @property
    def id(self) -> str:
        return f"{self.method} {self.path}"


@dataclasses.dataclass(frozen=True)
class Case:
    """对一个接口的一次请求。``target`` 和 ``body`` 里的 ``{名字}`` 换成先前用例存下的值（``save``）或喂数据的时刻
    （``{fed_at}``、``{hot_at}``、``{burst_at}``）。``batch`` 是直连服务哪一批要答对它。``read_as`` 是响应怎么读：json、bytes、text、sse；
    sse 的连接不会自己断，读到 ``events`` 条事件就收。``versus`` 每条是（这次回答里的路径，哪个先前的用例，它回答里的路径）：
    两处的编号比起来变了没有，也记进答案。"""

    id: str
    endpoint: str
    batch: int
    target: str
    stage: str = "read"
    body: object = None
    save: tuple[tuple[str, str], ...] = ()
    read_as: str = "json"
    headers: tuple[str, ...] = ()
    events: int = 0
    versus: tuple[tuple[str, str, str], ...] = ()


ENDPOINTS = (
    Endpoint("GET", "/api/me", "登录的人"),
    Endpoint("GET", "/api/settings", "设置", "SettingsResponse"),
    Endpoint("GET", "/api/home-files", "主目录文件", "HomeFilesResponse"),
    Endpoint("GET", "/api/memory", "记忆", "MainMemoryResponse"),
    Endpoint("GET", "/api/upgrade", "版本与更新", "UpgradeResponse"),
    Endpoint("GET", "/api/quota", "账号与额度", "QuotaResponse"),
    Endpoint("GET", "/api/schedules", "周期任务", "SchedulesResponse"),
    Endpoint("GET", "/api/browser", "网页签", "BrowserResponse"),
    Endpoint("GET", "/api/plugins/index", "插件目录", "PluginIndexResponse"),
    Endpoint("GET", "/api/plugins/dirty", "插件有没有变（长轮询）", "PluginDirtyResponse"),
    Endpoint("GET", "/api/plugins/:pluginId/panels/:panelId/bundle", "插件面板的页面包", "PanelBundleResponse"),
    Endpoint("GET", "/api/topics/:topicKey/panels/:pluginId/:panelId/snapshot", "面板现状", "PanelSnapshotResponse"),
    Endpoint("GET", "/api/topics/:topicKey/panels/:pluginId/:panelId/events", "面板事件（长轮询）", "PanelEventsPollResponse"),
    Endpoint("GET", "/api/topics/:topicKey/panels/:pluginId/:panelId/stream", "面板事件（SSE）"),
    Endpoint("GET", "/api/plugins/:id", "插件详情", "PluginDetailResponse"),
    Endpoint("GET", "/api/tidy", "整理专项的建议", "TidyResponse"),
    Endpoint("GET", "/api/ledger", "话题账", "TopicLedgerResponse"),
    Endpoint("GET", "/api/snapshot", "侧栏、看板和专项列表", "SnapshotReply"),
    Endpoint("GET", "/api/topics/by-number/:number", "按话题号查", "TopicByNumberResponse"),
    Endpoint("GET", "/api/topics/:key/turns", "话题的轮次", "TurnsResponse"),
    Endpoint("GET", "/api/turns/:key/steps", "一轮的执行步骤", "StepsFetchResult"),
    Endpoint("GET", "/api/room", "大厅", "RoomResponse"),
    Endpoint("PUT", "/api/room/read", "大厅已读水位", "RoomReadResponse"),
    Endpoint("GET", "/api/stats", "最近交付", "StatsResponse"),
    Endpoint("GET", "/api/usage", "用量", "UsageResponse"),
    Endpoint("GET", "/api/usage/detail", "用量明细", "UsageDetailResponse"),
    Endpoint("GET", "/api/usage/report", "用量战报", "UsageReportResponse"),
    Endpoint("GET", "/api/projects/:key/report", "专项报告", "ReportResponse"),
    Endpoint("GET", "/api/catalog", "全部话题", "TopicCatalogPage"),
    Endpoint("GET", "/api/search", "搜索", "SearchResult | SearchHit[]"),
    Endpoint("GET", "/api/locate", "按消息或问题找原文", "LocateResponse"),
    Endpoint("GET", "/api/projects/:key", "专项详情", "ProjectDetailResponse"),
    Endpoint("GET", "/api/images/:id", "图片"),
    Endpoint("POST", "/api/uploads", "附件开始上传", "UploadStartResponse"),
    Endpoint("POST", "/api/uploads/:id/parts", "附件一段"),
    Endpoint("POST", "/api/uploads/:id/done", "附件传完", "UploadDoneResponse"),
    Endpoint("GET", "/api/uploads/:id/download", "附件下载"),
    Endpoint("GET", "/api/outbox/:opId", "写操作的回执", "OutboxStatus"),
    Endpoint("POST", "/api/outbox", "写操作", "OutboxResponse"),
    Endpoint("POST", "/api/shares", "建网页分享", "CreateShareResponse"),
    Endpoint("GET", "/api/shares", "网页分享列表", "ShareMeta[]"),
    Endpoint("DELETE", "/api/shares/:token", "撤网页分享"),
    Endpoint("GET", "/share/:token", "分享出去的页面"),
)

_SIGN_IN = "自托管那套登录：直连服务有自己的 /pair 和 /api/v1/auth/*。旧页面的登录页、会话面板还在调它，切换前要改成调直连服务的那套"
_PUSH = "主进程推给旧服务端的入口：直连服务读本机的页面库，没有这一层；对照台拿它喂样本"
_OWN = "自托管服务给本机用的（体检、备份），页面不调"
_PAGE = "页面文件本身，不是数据"
# 旧服务端有、这里不逐个比的路由，和为什么。
NOT_COMPARED = {
    "GET /api/auth/mode": _SIGN_IN,
    "POST /api/auth/login-requests": _SIGN_IN,
    "GET /api/auth/login-requests/:id": _SIGN_IN,
    "GET /api/auth/sessions": _SIGN_IN,
    "POST /api/auth/logout": _SIGN_IN,
    "POST /api/auth/logout-all": _SIGN_IN,
    "POST /openapi/sync/upsert": _PUSH,
    "POST /openapi/sync/image": _PUSH,
    "POST /openapi/sync/images/batch": _PUSH,
    "POST /openapi/sync/images/have": _PUSH,
    "POST /openapi/sync/blobs/backfill": _PUSH,
    "GET /openapi/sync/upload": _PUSH,
    "GET /openapi/sync/upload/part": _PUSH,
    "POST /openapi/sync/upload": _PUSH,
    "POST /openapi/sync/upload/part": _PUSH,
    "POST /openapi/sync/upload/done": _PUSH,
    "GET /openapi/sync/inbox": _PUSH,
    "POST /openapi/sync/ack": _PUSH,
    "GET /pair": _SIGN_IN,
    "GET /healthz": _OWN,
    "GET /openapi/selfhost/backup": _OWN,
    "GET /": _PAGE,
    "GET /*": _PAGE,
}

# 样本（tests/fixtures/web_contract/items.json）里的几个 key。
BUTLER = "b0000000000000000000000000000001"
LEAD = "1ead0000000000000000000000000002"
RUNNING = "a1000000000000000000000000000011"
WAITING = "a2000000000000000000000000000012"
DONE = "a3000000000000000000000000000013"
STOPPED = "a5000000000000000000000000000015"
GROUP = "c1000000000000000000000000000021"
PROJECT = "p1a2b3c4d5e6"
GROUPING = "g1b2c3d4e5f6"  # 没有负责人的分组。
PLUGIN = "demo-tool"
PANEL = "main"
IMAGE = "0123456789abcdef0123456789abcdef"
THUMB_ONLY = "fedcba9876543210fedcba9876543210"
UPLOAD_TEXT = "6buY6K6k5YaF5a65Cg=="  # base64，13 字节。


def _say(op_id: str, topic: str, text: str) -> dict:
    return {"op_id": op_id, "kind": "say", "topic_key": topic, "payload": {"text": text}}


def _panel(name: str) -> str:
    return f"GET /api/topics/:topicKey/panels/:pluginId/:panelId/{name}"


CASES = (
    # 批 1：设置类，主进程算好、取出即用。
    Case("me", "GET /api/me", 1, "/api/me"),
    Case("settings", "GET /api/settings", 1, "/api/settings"),
    Case("home-files", "GET /api/home-files", 1, "/api/home-files"),
    Case("memory", "GET /api/memory", 1, "/api/memory"),
    Case("memory.key", "GET /api/memory", 1, "/api/memory?key=memory:global"),
    Case("upgrade", "GET /api/upgrade", 1, "/api/upgrade"),
    Case("quota", "GET /api/quota", 1, "/api/quota"),
    Case("schedules", "GET /api/schedules", 1, "/api/schedules"),
    Case("tidy", "GET /api/tidy", 1, "/api/tidy"),
    Case("ledger", "GET /api/ledger", 1, "/api/ledger"),
    Case("usage", "GET /api/usage", 1, "/api/usage"),
    Case("usage.detail", "GET /api/usage/detail", 1, "/api/usage/detail"),
    Case("usage.report", "GET /api/usage/report", 1, "/api/usage/report"),
    Case("browser", "GET /api/browser", 1, "/api/browser"),
    Case("plugins.index", "GET /api/plugins/index", 1, "/api/plugins/index"),
    Case("plugins.item", "GET /api/plugins/:id", 1, f"/api/plugins/{PLUGIN}"),
    Case("plugins.item.missing", "GET /api/plugins/:id", 1, "/api/plugins/no-such-plugin"),
    Case("steps", "GET /api/turns/:key/steps", 1, f"/api/turns/{RUNNING}:3/steps"),
    Case("steps.missing", "GET /api/turns/:key/steps", 1, f"/api/turns/{RUNNING}:99/steps"),
    # 批 1：要服务端查询或拼装的。
    Case("snapshot", "GET /api/snapshot", 1, "/api/snapshot", headers=("x-covey-web-build",)),
    Case("snapshot.compact", "GET /api/snapshot", 1, "/api/snapshot?compact=1&rev=", save=(("data_rev", "$.data_rev"),)),
    Case("snapshot.unchanged", "GET /api/snapshot", 1, "/api/snapshot?compact=1&rev={data_rev}",
         versus=(("$.data_rev", "snapshot.compact", "$.data_rev"),)),
    Case("snapshot.since", "GET /api/snapshot", 1, "/api/snapshot?compact=1&pinc=1&since={fed_at}",
         save=(("keys_hash", "$.keys_hash"), ("questions_hash", "$.questions_hash")),
         versus=(("$.data_rev", "snapshot.compact", "$.data_rev"),)),
    Case("snapshot.since.same-keys", "GET /api/snapshot", 1,
         "/api/snapshot?compact=1&pinc=1&since={fed_at}&khash={keys_hash}&qhash={questions_hash}",
         versus=(("$.questions_hash", "snapshot.since", "$.questions_hash"),)),
    Case("turns.running", "GET /api/topics/:key/turns", 1, f"/api/topics/{RUNNING}/turns"),
    Case("turns.waiting", "GET /api/topics/:key/turns", 1, f"/api/topics/{WAITING}/turns"),
    Case("turns.done", "GET /api/topics/:key/turns", 1, f"/api/topics/{DONE}/turns"),
    Case("turns.stopped", "GET /api/topics/:key/turns", 1, f"/api/topics/{STOPPED}/turns"),
    Case("turns.group", "GET /api/topics/:key/turns", 1, f"/api/topics/{GROUP}/turns"),
    Case("turns.lead", "GET /api/topics/:key/turns", 1, f"/api/topics/{LEAD}/turns"),
    Case("turns.page", "GET /api/topics/:key/turns", 1, f"/api/topics/{RUNNING}/turns?limit=1"),
    Case("turns.before", "GET /api/topics/:key/turns", 1, f"/api/topics/{RUNNING}/turns?limit=2&before=3"),
    Case("turns.after", "GET /api/topics/:key/turns", 1, f"/api/topics/{RUNNING}/turns?after=2&since={{fed_at}}"),
    Case("turns.missing", "GET /api/topics/:key/turns", 1, "/api/topics/ffffffffffffffff/turns"),
    Case("room", "GET /api/room", 1, "/api/room"),
    Case("room.activity", "GET /api/room", 1, "/api/room?scope=activity&limit=50"),
    Case("room.butler", "GET /api/room", 1, "/api/room?scope=butler&limit=2"),
    Case("room.lead", "GET /api/room", 1, f"/api/room?scope=lead&project={PROJECT}&limit=50"),
    Case("room.topics-only", "GET /api/room", 1, "/api/room?scope=activity&role=topic&limit=50"),
    Case("room.unread", "GET /api/room", 1, "/api/room?scope=activity&unread_only=1&limit=50"),
    Case("room.since", "GET /api/room", 1, "/api/room?after={fed_at}"),
    Case("room.bad-scope", "GET /api/room", 1, "/api/room?scope=nope"),
    Case("project", "GET /api/projects/:key", 1, f"/api/projects/{PROJECT}"),
    Case("project.group", "GET /api/projects/:key", 1, f"/api/projects/{GROUPING}"),
    Case("project.missing", "GET /api/projects/:key", 1, "/api/projects/nope"),
    Case("catalog", "GET /api/catalog", 1, "/api/catalog"),
    Case("catalog.page", "GET /api/catalog", 1, "/api/catalog?limit=3", save=(("next", "$.next"),)),
    Case("catalog.next", "GET /api/catalog", 1, "/api/catalog?limit=3&before={next}"),
    Case("catalog.older", "GET /api/catalog", 1, "/api/catalog?older=1"),
    Case("catalog.project", "GET /api/catalog", 1, f"/api/catalog?project={PROJECT}"),
    Case("catalog.number", "GET /api/catalog", 1, "/api/catalog?number=7"),
    Case("by-number", "GET /api/topics/by-number/:number", 1, "/api/topics/by-number/13"),
    Case("by-number.group", "GET /api/topics/by-number/:number", 1, "/api/topics/by-number/21"),
    Case("by-number.catalog", "GET /api/topics/by-number/:number", 1, "/api/topics/by-number/7"),
    Case("by-number.archive", "GET /api/topics/by-number/:number", 1, "/api/topics/by-number/3"),
    Case("by-number.none", "GET /api/topics/by-number/:number", 1, "/api/topics/by-number/999"),
    Case("by-number.bad", "GET /api/topics/by-number/:number", 1, "/api/topics/by-number/0"),
    Case("image.thumb", "GET /api/images/:id", 1, f"/api/images/{IMAGE}", read_as="bytes", headers=("cache-control", "x-image-variant")),
    Case("image.full", "GET /api/images/:id", 1, f"/api/images/{IMAGE}?v=full", read_as="bytes",
         headers=("cache-control", "x-image-variant")),
    Case("image.full-pending", "GET /api/images/:id", 1, f"/api/images/{THUMB_ONLY}?v=full", read_as="bytes",
         headers=("cache-control", "x-image-variant")),
    Case("image.missing", "GET /api/images/:id", 1, "/api/images/00000000000000000000000000000000"),
    # 批 1：已有的 4 种写操作。
    Case("op.say", "POST /api/outbox", 1, "/api/outbox", "write", _say("op-say-00000001", RUNNING, "再补一组弱网数据")),
    Case("op.say.again", "POST /api/outbox", 1, "/api/outbox", "write", _say("op-say-00000001", RUNNING, "再补一组弱网数据")),
    Case("op.say.butler", "POST /api/outbox", 1, "/api/outbox", "write", _say("op-say-00000002", BUTLER, "图片专项到哪了"),
         headers=("x-covey-web-build",), versus=(("$.seq", "op.say", "$.seq"),)),
    Case("op.stop", "POST /api/outbox", 1, "/api/outbox", "write",
         {"op_id": "op-stop-0000001", "kind": "stop", "topic_key": RUNNING, "payload": {"job_id": "103"}}),
    Case("op.recover", "POST /api/outbox", 1, "/api/outbox", "write",
         {"op_id": "op-recover-0001", "kind": "recover", "topic_key": STOPPED, "payload": {"job_id": "151", "action": "retry"}}),
    Case("op.answer", "POST /api/outbox", 1, "/api/outbox", "write",
         {"op_id": "op-answer-00001", "kind": "answer", "topic_key": WAITING,
          "payload": {"token": "q-open-decision", "answers": {"0": "只发缩略图（推荐）"}}}),
    Case("op.bad-kind", "POST /api/outbox", 1, "/api/outbox", "write", {"op_id": "op-bad-0000001", "kind": "nope", "payload": {}}),
    Case("outbox.new", "GET /api/outbox/:opId", 1, "/api/outbox/op-say-00000001", "write"),
    Case("outbox.missing", "GET /api/outbox/:opId", 1, "/api/outbox/op-none-0000001", "write"),
    Case("turns.with-ops", "GET /api/topics/:key/turns", 1, f"/api/topics/{RUNNING}/turns", "write"),
    Case("room.with-ops", "GET /api/room", 1, "/api/room?scope=butler&limit=2", "write"),
    # 批 2：在跑的那一轮收了尾、问题答了、话题删了，页面拿到的变化。
    Case("hot.snapshot.since", "GET /api/snapshot", 2, "/api/snapshot?compact=1&pinc=1&since={hot_at}", "hot",
         versus=(("$.data_rev", "snapshot.compact", "$.data_rev"), ("$.questions_hash", "snapshot.since", "$.questions_hash"))),
    Case("hot.snapshot", "GET /api/snapshot", 2, "/api/snapshot", "hot"),
    Case("hot.turns.after", "GET /api/topics/:key/turns", 2, f"/api/topics/{RUNNING}/turns?after=3&since={{hot_at}}", "hot"),
    Case("hot.turns", "GET /api/topics/:key/turns", 2, f"/api/topics/{RUNNING}/turns", "hot"),
    Case("hot.steps", "GET /api/turns/:key/steps", 2, f"/api/turns/{RUNNING}:3/steps", "hot"),
    Case("hot.room.since", "GET /api/room", 2, "/api/room?after={hot_at}", "hot"),
    Case("burst.room.since", "GET /api/room", 2, f"/api/room?scope=lead&project={PROJECT}&after={{burst_at}}", "burst"),
    Case("hot.project", "GET /api/projects/:key", 2, f"/api/projects/{PROJECT}", "hot"),
    Case("hot.outbox.done", "GET /api/outbox/:opId", 1, "/api/outbox/op-stop-0000001", "hot",
         versus=(("$.patched.data_rev", "snapshot.compact", "$.data_rev"),)),
    Case("hot.outbox.failed", "GET /api/outbox/:opId", 1, "/api/outbox/op-recover-0001", "hot"),
    # 批 3：其余写操作、回执带数据、附件、已读水位。
    Case("op.topic-pin", "POST /api/outbox", 3, "/api/outbox", "later",
         {"op_id": "op-pin-00000001", "kind": "topic_pin", "topic_key": DONE, "payload": {"pinned": True}}),
    Case("op.steps-fetch", "POST /api/outbox", 3, "/api/outbox", "later",
         {"op_id": "op-steps-000001", "kind": "steps_fetch", "topic_key": DONE, "payload": {"job_id": "131"}}),
    Case("op.project-finish", "POST /api/outbox", 3, "/api/outbox", "later",
         {"op_id": "op-finish-00001", "kind": "project_finish", "project_key": PROJECT, "payload": {}}),
    Case("project.with-ops", "GET /api/projects/:key", 3, f"/api/projects/{PROJECT}", "later"),
    Case("op.plugin-restart", "POST /api/outbox", 3, "/api/outbox", "later",
         {"op_id": "op-plugin-00001", "kind": "plugin_op", "payload": {"action": "restart", "plugin_id": PLUGIN}}),
    # 收到回执 15 秒内再要一次同样的步骤：不另排一次，把上一次的结果直接带回来。排在这一阶段最前面，免得过了时限。
    Case("settled.steps-fetch.reused", "POST /api/outbox", 3, "/api/outbox", "settled",
         {"op_id": "op-steps-000002", "kind": "steps_fetch", "topic_key": DONE, "payload": {"job_id": "131"}},
         versus=(("$.seq", "op.steps-fetch", "$.seq"),)),
    Case("settled.outbox.patched", "GET /api/outbox/:opId", 3, "/api/outbox/op-pin-00000001", "settled",
         versus=(("$.patched.data_rev", "hot.outbox.done", "$.patched.data_rev"),)),
    Case("settled.outbox.data", "GET /api/outbox/:opId", 3, "/api/outbox/op-steps-000001", "settled"),
    Case("settled.outbox.plugin", "GET /api/outbox/:opId", 3, "/api/outbox/op-plugin-00001", "settled"),
    Case("room.read", "PUT /api/room/read", 3, "/api/room/read", "later",
         {"room_key": "butler", "turn_key": f"{BUTLER}:2", "read_at": {"$t": -300}}),
    Case("room.read.batch", "PUT /api/room/read", 3, "/api/room/read", "later", {"items": [
        {"room_key": "butler", "turn_key": f"{BUTLER}:1", "read_at": {"$t": -7000}},
        {"room_key": f"lead:{PROJECT}", "turn_key": f"{LEAD}:2", "read_at": {"$t": -5500}}]}),
    Case("room.read.shown", "GET /api/room", 3, "/api/room?scope=butler&limit=2", "later"),
    Case("room.read.bad", "PUT /api/room/read", 3, "/api/room/read", "later", {"room_key": "nope"}),
    Case("upload.start", "POST /api/uploads", 3, "/api/uploads", "later",
         {"name": "默认内容.txt", "mime": "text/plain", "size": 13}, save=(("upload", "$.id"),)),
    Case("upload.part", "POST /api/uploads/:id/parts", 3, "/api/uploads/{upload}/parts", "later", {"n": 0, "data": UPLOAD_TEXT}),
    Case("upload.part.bad", "POST /api/uploads/:id/parts", 3, "/api/uploads/{upload}/parts", "later", {"n": 9, "data": UPLOAD_TEXT}),
    Case("upload.done", "POST /api/uploads/:id/done", 3, "/api/uploads/{upload}/done", "later", {},
         versus=(("$.id", "upload.start", "$.id"),)),
    Case("upload.download", "GET /api/uploads/:id/download", 3, "/api/uploads/{upload}/download", "later", read_as="bytes",
         headers=("content-disposition", "cache-control")),
    Case("upload.missing", "GET /api/uploads/:id/download", 3, "/api/uploads/00000000000000000000000000000000/download", "later"),
    # 批 4：搜索、统计、专项报告、找原文、插件面板。
    Case("search", "GET /api/search", 4, "/api/search?v=2&q=%E7%BC%A9%E7%95%A5%E5%9B%BE"),
    Case("search.number", "GET /api/search", 4, "/api/search?v=2&q=T21"),
    Case("search.legacy", "GET /api/search", 4, "/api/search?q=%E7%BC%A9%E7%95%A5%E5%9B%BE"),
    Case("search.project", "GET /api/search", 4, "/api/search?v=2&q=%E5%9B%BE%E7%89%87%E4%BD%93%E9%AA%8C"),
    Case("stats", "GET /api/stats", 4, "/api/stats"),
    Case("project.report", "GET /api/projects/:key/report", 4, f"/api/projects/{PROJECT}/report"),
    Case("locate.message", "GET /api/locate", 4, "/api/locate?message_id=om_demo_run_1"),
    Case("locate.question", "GET /api/locate", 4, "/api/locate?question=q-open-decision"),
    Case("locate.missing", "GET /api/locate", 4, "/api/locate?message_id=om_none"),
    Case("plugins.dirty", "GET /api/plugins/dirty", 4, "/api/plugins/dirty"),
    Case("plugins.dirty.since", "GET /api/plugins/dirty", 4, f"/api/plugins/dirty?since=d:{PLUGIN}/inbox=3"),
    Case("panel.bundle", "GET /api/plugins/:pluginId/panels/:panelId/bundle", 4, f"/api/plugins/{PLUGIN}/panels/{PANEL}/bundle"),
    Case("panel.snapshot", _panel("snapshot"), 4, f"/api/topics/{RUNNING}/panels/{PLUGIN}/{PANEL}/snapshot"),
    Case("panel.snapshot.missing", _panel("snapshot"), 4, f"/api/topics/{DONE}/panels/{PLUGIN}/{PANEL}/snapshot"),
    Case("panel.events", _panel("events"), 4, f"/api/topics/{RUNNING}/panels/{PLUGIN}/{PANEL}/events?after_seq=1"),
    Case("panel.events.reset", _panel("events"), 4, f"/api/topics/{RUNNING}/panels/{PLUGIN}/{PANEL}/events?after_seq=99"),
    Case("panel.stream", _panel("stream"), 4, f"/api/topics/{RUNNING}/panels/{PLUGIN}/{PANEL}/stream?after_seq=1", read_as="sse",
         events=3),
    # 批 6：分享。
    Case("share.create", "POST /api/shares", 6, "/api/shares", "later",
         {"title": "缩略图方案", "subtitle": "2 条对话", "expires_days": 0,
          "turns": [{"role": "owner", "who": "我", "time": "10:21", "body": "缩略图发多大合适？"},
                    {"role": "agent", "who": "T13", "time": "10:24", "body": "**240 像素**够用。"}]},
         save=(("share", "$.token"),)),
    Case("share.list", "GET /api/shares", 6, "/api/shares", "later",
         versus=(("$[0].token", "share.create", "$.token"), ("$[0].url", "share.create", "$.url"))),
    Case("share.page", "GET /share/:token", 6, "/share/{share}", "later", read_as="text"),
    Case("share.delete", "DELETE /api/shares/:token", 6, "/api/shares/{share}", "later"),
    Case("share.gone", "GET /share/:token", 6, "/share/{share}", "later", read_as="text"),
    Case("share.create.week", "POST /api/shares", 6, "/api/shares", "later",
         {"title": "只留一周", "expires_days": 7, "turns": [{"role": "owner", "who": "我", "time": "10:21", "body": "一周后自动失效"}]},
         save=(("week_share", "$.token"),), versus=(("$.token", "share.create", "$.token"),)),
    Case("share.page.week", "GET /share/:token", 6, "/share/{week_share}", "later", read_as="text"),
)

# 直连服务已经接上的用例。接上一个登记一个：登记了的必须和标准答案一处不差，没登记的直连服务不许悄悄答 200。
HUB_SERVES: frozenset[str] = frozenset()


def by_id() -> dict[str, Case]:
    return {case.id: case for case in CASES}


def ordered(cases) -> list[Case]:
    """``cases`` 照阶段排好，同一阶段内保持登记的先后。"""
    return sorted(cases, key=lambda case: STAGES.index(case.stage))


def _seen_in(case: Case) -> str:
    """``case`` 看的（或改的）是哪一摊：附件和分享各是各的，写操作不影响别的摊。"""
    path = case.endpoint.split(" ")[1]
    return "附件" if path.startswith("/api/uploads") else "分享" if path.startswith(("/api/shares", "/share/")) else "话题"


def writes_before(case: Case) -> list[Case]:
    """排在 ``case`` 前面、它的答案里可能看得到的写操作。"""
    order = [each.id for each in ordered(CASES)]
    before = set(order[:order.index(case.id)])
    return [each for each in CASES if each.id in before and not each.endpoint.startswith("GET ") and _seen_in(each) == _seen_in(case)]


def up_to(batch: int) -> list[Case]:
    """到第 ``batch`` 批为止直连服务都该答对的用例。"""
    return [case for case in CASES if case.batch <= batch]
