"""主进程新页面收件消费（Covey 2.0）：监听本机页面库 ``workflows(kind='page_op')`` 变更并按序执行。

核心约定：
- 取到 ``accepted`` 操作后，先以 ``expect_rev`` CAS 原子更新为 ``running`` 落库成功，才调用 ``Ops.run``。
- 在共享 ``OpLanes`` 内套 ``card_lanes.collecting()`` 执行：同步跑完 ``primary``（含答题续跑入队与落盘）
  后即写终态；``beside``（飞书卡片重画）全部投递到异步 ``beside:`` 车道，不阻塞同话题后续 ``stop``。
- ``say``、``recover`` 及普通 ``answer`` 在 ``accepted`` 等待超过 10 分钟自动标 ``expired``；
  ``stop``（含撤回排队）与托管止损（``hold_auto`` / ``stop_auto``）永不作废，且 ``stop`` 经 ``put_front`` 插队。
- 启动顺序位于接回在跑任务与 ``recover_question_delivery`` 之后、自动重试与定时线程之前：
  先消化所有 ``stop``，再按单调序号 ``n`` 升序处理其余未完结收件，并补全全部 ``running`` 重启查重分支。
- 与旧网页 ``web_op`` 账本完全隔离，从不写入旧账本。"""
from __future__ import annotations

import copy
import functools
import json
import threading
import time
from pathlib import Path
from typing import Any

from covey.app import card_lanes, runner_ipc
from covey.app.access import topic_feishu_deliverable
from covey.app.project import topic_stop
from covey.app.turns import detached
from covey.app.web import web_ops
from covey.cards.question_cards import SET_ASIDE
from covey.core import (
    agent_command,
    butler_tracks,
    file_lock,
    inbound_ledger,
    night_auto_advance,
    web_sync as core_web_sync,
)
from covey.core.butler import is_butler_root, is_butler_root_or_track
from covey.core.deliveries import delivery_path, read_delivery
from covey.core.jobs import as_shown, find_job_record, topic_job_records
from covey.core.locks import resource_lock
from covey.core.state import Unreadable, read_for_write, read_object, write_private_text
from covey.core.statuses import NOT_ENDED
from covey.core.store import directory_store
from covey.state import client as state_client, place

WORKFLOW_KIND = "page_op"
SUPPORTED_KINDS = frozenset({"say", "stop", "recover", "answer"})
TERMINAL_STATES = frozenset({"done", "failed", "expired", "uncertain"})
EXPIRE_SECONDS = 600.0
SUBMITTING_WAIT_SECONDS = 60.0
WATCH_WAIT_MS = 10_000
SUBMITTING_POLL_MS = 500
CATCH_UP_WAIT_SECONDS = 10.0  # 补收时每一批最多等这么久，避免单条卡住拖死启动和别的话题。
RECONNECT_MIN = 0.5
RECONNECT_MAX = 10.0
STARTUP_CONNECT_TIMEOUT = 1.0
MESSAGE_MAX_CHARS = 500

EXPIRED_MESSAGE = "操作排队超过 10 分钟已自动作废，请重新发送"
UNCERTAIN_ANSWER_MESSAGE = "答案已保存但未确认送到任务，请到飞书卡片点「检查并继续」"
UNCERTAIN_SAY_MESSAGE = "发话在主进程重启时中断，结果不确定，未自动重发；请确认后按需重发"
UNCERTAIN_RECOVER_MESSAGE = "重试操作在主进程重启时中断，结果不确定，未自动重发；请查看话题状态"


def is_never_expire(kind: str, payload: dict[str, Any]) -> bool:
    """Whether an ``accepted`` page_op never expires after 10 minutes: ``stop``, ``hold_auto``, ``stop_auto``."""
    if kind == "stop":
        return True
    return kind == "answer" and (payload.get("hold_auto") is True or payload.get("stop_auto") is True)


def parse_workflow_row(row: dict[str, Any]) -> dict[str, Any]:
    """Decode one ``workflows(kind='page_op')`` row into structured fields for scheduling and execution."""
    raw_doc = row.get("payload_json")
    try:
        doc = json.loads(raw_doc) if isinstance(raw_doc, str) and raw_doc else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    payload = doc.get("payload")
    kind = str(doc.get("kind") or "")
    raw_n = doc.get("n")
    try:
        if isinstance(raw_n, bool):
            raise ValueError("bool n")
        n = int(raw_n or 0)
    except (TypeError, ValueError, OverflowError):
        n, kind = 0, ""  # 坏记录按“不支持的操作”单条判 failed，不让整批读取抛错。
    try:
        revision = int(row.get("revision") or 0)
    except (TypeError, ValueError, OverflowError):
        revision = 0
    try:
        created_at = float(row.get("created_at") or 0.0)
    except (TypeError, ValueError, OverflowError):
        created_at = 0.0
    try:
        updated_at = float(row.get("updated_at") or 0.0)
    except (TypeError, ValueError, OverflowError):
        updated_at = 0.0
    return {
        "row": row,
        "doc": doc,
        "op_id": str(row.get("wf_id") or ""),
        "topic_id": str(row.get("topic_id") or ""),
        "job_key": str(row.get("job_key") or ""),
        "state": str(row.get("state") or ""),
        "revision": revision,
        "created_at": created_at,
        "updated_at": updated_at,
        "n": n,
        "kind": kind,
        "payload": dict(payload) if isinstance(payload, dict) else {},
    }


class PageInbox:
    """Consume ``workflows(kind='page_op')`` from the host-local page DB and run operations on shared ``OpLanes``."""

    name = "page-inbox"

    def __init__(self, runtime, env, web_sync) -> None:
        self.runtime = runtime
        self.env = env
        self.web_sync = web_sync
        self._lock = threading.Lock()
        self._inflight: set[str] = set()
        self._watching_submitting: dict[str, dict[str, Any]] = {}
        self._cursor_generation: str = ""
        self._cursor_seq: int = 0
        self._startup_synced: bool = False
        self._resync = threading.Event()  # 车道异常或写终态失败时置位，监听线程下一圈整份补收。
        self._clients: dict[str, state_client.Client] = {}

    def threads(self):
        return ((self.name, self.run),)

    def socket_path(self, state_dir: Path | str) -> Path:
        """Resolve the bot's host-local page-DB Unix socket path via ``state.place.page_socket_path``."""
        return place.page_socket_path(state_dir, file_lock.lock_root())

    def _client_for(self, state_dir: Path | str) -> state_client.Client:
        key = str(self.socket_path(state_dir))
        with self._lock:
            cli = self._clients.get(key)
            if cli is None:
                cli = state_client.Client(key, role="page_inbox", proto_min=3, proto_max=3)
                self._clients[key] = cli
            return cli

    def _list_by_state(self, cli: state_client.Client, state_name: str, timeout: float = state_client.TIMEOUT) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = cli.call(
                "table.list",
                {
                    "table": "workflows",
                    "where": {"kind": WORKFLOW_KIND, "state": state_name},
                    "offset": offset,
                },
                timeout=timeout,
            )
            batch = page.get("rows") or []
            rows.extend(batch)
            if not page.get("more") or not batch:
                break
            offset = int(page.get("next_offset") or (offset + len(batch)))
        return rows

    def _fetch_row(self, cli: state_client.Client, op_id: str, timeout: float = state_client.TIMEOUT) -> dict[str, Any] | None:
        res = cli.call(
            "table.get",
            {"table": "workflows", "key": {"kind": WORKFLOW_KIND, "wf_id": op_id}},
            timeout=timeout,
        )
        row = res.get("row")
        return row if isinstance(row, dict) else None

    def _ops_row(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "op_id": item["op_id"],
            "seq": item["n"],
            "kind": item["kind"],
            "topic_key": item["topic_id"],
            "payload": item["payload"],
            "source": "page_inbox",
            "created_at": item["created_at"],
        }

    def _cas_to_running(self, cli: state_client.Client, item: dict[str, Any], now: float) -> int | None:
        """Atomically move ``accepted -> running`` with ``expect_rev`` before any side effects run."""
        raw = item["row"]
        try:
            res = cli.call(
                "table.upsert",
                {
                    "table": "workflows",
                    "row": {
                        "kind": WORKFLOW_KIND,
                        "wf_id": item["op_id"],
                        "topic_id": item["topic_id"],
                        "job_key": item["job_key"],
                        "state": "running",
                        "payload_json": raw["payload_json"],
                        "created_at": item["created_at"],
                        "updated_at": now,
                    },
                    "expect_rev": item["revision"],
                },
            )
        except state_client.Refused as exc:
            if exc.code == "conflict":
                return None
            raise
        return int(res["revision"])

    def _finish_op(
        self,
        cli: state_client.Client,
        item: dict[str, Any],
        expect_rev: int,
        final_state: str,
        message: str,
        now: float | None = None,
    ) -> bool:
        """Write terminal ``page_op`` state (``done`` / ``failed`` / ``expired`` / ``uncertain``) using CAS."""
        at = time.time() if now is None else float(now)
        clipped = place.clip(str(message or ""), MESSAGE_MAX_CHARS)
        doc = dict(item["doc"])
        doc["message"] = clipped
        doc["finished_at"] = at
        try:
            payload_json = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except ValueError:
            payload_json = json.dumps(
                {"kind": item["kind"], "message": clipped, "finished_at": at},
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        rev = expect_rev
        for attempt in range(2):
            try:
                cli.call(
                    "table.upsert",
                    {
                        "table": "workflows",
                        "row": {
                            "kind": WORKFLOW_KIND,
                            "wf_id": item["op_id"],
                            "topic_id": item["topic_id"],
                            "job_key": item["job_key"],
                            "state": final_state,
                            "payload_json": payload_json,
                            "created_at": item["created_at"],
                            "updated_at": at,
                        },
                        "expect_rev": rev,
                    },
                    wait=2.0,
                )
                return True
            except state_client.Refused as exc:
                if exc.code != "conflict" or attempt > 0:
                    self.runtime.log(f"page inbox finish refused op={item['op_id']} code={exc.code}")
                    self._resync.set()
                    return False
                latest = self._fetch_row(cli, item["op_id"])
                if latest is None or str(latest.get("state") or "") in TERMINAL_STATES:
                    return True
                rev = int(latest.get("revision") or 0)
            except state_client.Unreachable as exc:
                self.runtime.log(f"page inbox finish unreachable op={item['op_id']}: {type(exc).__name__}")
                self._resync.set()
                return False
        self._resync.set()
        return False

    def _run_primary_follow_ups(self, ops_row: dict[str, Any], primary: list, beside: list) -> bool:
        """Execute ``primary`` follow-ups synchronously, collecting any nested ``beside`` work into ``beside``."""
        failed = False
        queue_items = list(primary)
        while queue_items:
            current = queue_items
            queue_items = []
            with card_lanes.collecting() as extra:
                for work, report, _ in current:
                    try:
                        work()
                    except Exception as exc:  # noqa: BLE001 - settle follow-up error cleanly
                        failed = True
                        self.runtime.log(
                            f"page op follow-up error op={ops_row['op_id']} kind={ops_row['kind']}: {type(exc).__name__}"
                        )
                        if report is not None:
                            try:
                                report(exc)
                            except Exception as report_exc:  # noqa: BLE001 - best-effort error report
                                self.runtime.log(f"page op follow-up report failed: {type(report_exc).__name__}")
            for nested in extra:
                if nested[2]:
                    beside.append(nested)
                else:
                    queue_items.append(nested)
        return failed

    def _execute_ops_and_finish(self, cli: state_client.Client, state_dir: Path, item: dict[str, Any], running_rev: int) -> None:
        """Run ``Ops.run`` inside ``collecting()``, run ``primary`` synchronously, update DB, then offload ``beside``."""
        op_id = item["op_id"]
        kind = item["kind"]
        ops_row = self._ops_row(item)
        stop_key = f"page:{op_id}" if kind == "stop" else ""
        if stop_key:
            with self.web_sync.inflight_lock:
                self.web_sync.stops.add(stop_key)
        primary: list = []
        beside: list = []
        try:
            self.web_sync.wait_answer_follow_up(ops_row, label=f"page_op={op_id}")
            state, message, primary, beside = self.web_sync.run_op_collected(ops_row)
            if state == "failed" and self.runtime.shutdown.is_set() and kind == "stop":
                self.runtime.log(f"page op stop op={op_id} interrupted by shutdown: left running for next Bridge")
                return
            primary_failed = self._run_primary_follow_ups(ops_row, primary, beside) if primary else False
            if primary_failed:
                state, message = self._settle_primary_failure(state_dir, item, state, message)
            self._finish_op(cli, item, running_rev, state, message)
        finally:
            self.web_sync.ops.pop_op_data(op_id)
            self.web_sync.ops.pop_plugin_push(op_id)
            self.web_sync.ops.pop_note_patch(op_id)
            self.web_sync.ops.pop_touched_topics(op_id)
            self.web_sync.ops.pop_touched_projects(op_id)
            if stop_key:
                with self.web_sync.inflight_lock:
                    self.web_sync.stops.discard(stop_key)
        self.web_sync.schedule_beside(ops_row, beside)

    def _settle_primary_failure(self, state_dir: Path, item: dict[str, Any], state: str, message: str) -> tuple[str, str]:
        if item["kind"] == "answer":
            token = str(item["payload"].get("token") or "")
            if token:
                latest = read_object(state_dir / "questions" / f"{token}.json")
                if latest.get("status") == "answered":
                    return "done", message
                if latest.get("status") == "uncertain":
                    return "uncertain", UNCERTAIN_ANSWER_MESSAGE
            return "uncertain", UNCERTAIN_ANSWER_MESSAGE
        return "uncertain", "后续步骤未确认完成，请检查话题状态"

    # -- lane workers ------------------------------------------------------------------------------------------------------

    def _dispatch_item(self, state_dir: Path, item: dict[str, Any], is_recovery: bool = False) -> threading.Event | None:
        op_id = item["op_id"]
        if not op_id:
            return None
        if self.runtime.shutdown.is_set() and item["kind"] != "stop":
            return None
        with self._lock:
            if op_id in self._inflight or op_id in self._watching_submitting:
                return None
            self._inflight.add(op_id)
        ops_row = self._ops_row(item)
        lane = self.web_sync.lane_of(ops_row, self.runtime.access.owner_space())
        worker = functools.partial(self._lane_work, state_dir, item, is_recovery)
        try:
            if item["kind"] == "stop":
                return self.web_sync.op_lanes.put_front(lane, worker)
            return self.web_sync.op_lanes.put(lane, worker)
        except BaseException:
            with self._lock:
                self._inflight.discard(op_id)
            raise

    def _dispatch_stops(self, state_dir: Path, stop_batch: list[tuple[dict[str, Any], bool]]) -> list[threading.Event]:
        """Dispatch a priority batch of ``stop`` ops per lane atomically in ascending ``n`` order."""
        by_lane: dict[str, list[tuple[str, Any]]] = {}
        owner_chat = self.runtime.access.owner_space()
        for item, is_rec in stop_batch:
            op_id = item["op_id"]
            if not op_id:
                continue
            with self._lock:
                if op_id in self._inflight or op_id in self._watching_submitting:
                    continue
                self._inflight.add(op_id)
            lane = self.web_sync.lane_of(self._ops_row(item), owner_chat)
            by_lane.setdefault(lane, []).append((op_id, functools.partial(self._lane_work, state_dir, item, is_rec)))
        events: list[threading.Event] = []
        for lane, pairs in by_lane.items():
            try:
                events.extend(self.web_sync.op_lanes.put_front_many(lane, [fn for _, fn in pairs]))
            except BaseException:
                with self._lock:
                    for oid, _ in pairs:
                        self._inflight.discard(oid)
                raise
        return events

    def _lane_work(self, state_dir: Path, item: dict[str, Any], is_recovery: bool) -> None:
        op_id = item["op_id"]
        cli: state_client.Client | None = None
        retry = False
        try:
            cli = self._client_for(state_dir)
            if is_recovery:
                self._recover_running_in_lane(cli, state_dir, item)
            else:
                self._run_accepted_in_lane(cli, state_dir, item)
        except state_client.Unreachable as exc:
            self.runtime.log(f"page inbox op={op_id} deferred (page DB unreachable): {type(exc).__name__}")
            retry = True
        except Exception as exc:  # noqa: BLE001 - isolate one op from its lane
            self.runtime.log(f"page inbox op={op_id} failed unexpectedly: {type(exc).__name__}: {exc}")
            retry = True
        finally:
            if cli is not None:
                cli.close()
            with self._lock:
                self._inflight.discard(op_id)
            if retry:
                self._resync.set()

    def _run_accepted_in_lane(self, cli: state_client.Client, state_dir: Path, item: dict[str, Any]) -> None:
        if self.runtime.shutdown.is_set() and item["kind"] != "stop":
            return
        fresh_row = self._fetch_row(cli, item["op_id"])
        if fresh_row is None or str(fresh_row.get("state") or "") != "accepted":
            return
        fresh = parse_workflow_row(fresh_row)
        now = time.time()
        if fresh["kind"] not in SUPPORTED_KINDS:
            self._finish_op(cli, fresh, fresh["revision"], "failed", f"不支持的操作：{place.clip(fresh['kind'], 20)}", now=now)
            return
        born = fresh["created_at"] or fresh["updated_at"]
        if not is_never_expire(fresh["kind"], fresh["payload"]) and born > 0 and (now - born) > EXPIRE_SECONDS:
            self._finish_op(cli, fresh, fresh["revision"], "expired", EXPIRED_MESSAGE, now=now)
            return
        running_rev = self._cas_to_running(cli, fresh, now)
        if running_rev is None:
            return
        self._execute_ops_and_finish(cli, state_dir, fresh, running_rev)

    # -- restart recovery for rows interrupted in state='running' ---------------------------------------------------------

    def _recover_running_in_lane(self, cli: state_client.Client, state_dir: Path, item: dict[str, Any]) -> None:
        fresh_row = self._fetch_row(cli, item["op_id"])
        if fresh_row is None or str(fresh_row.get("state") or "") != "running":
            return
        fresh = parse_workflow_row(fresh_row)
        kind = fresh["kind"]
        if kind == "stop":
            self._execute_ops_and_finish(cli, state_dir, fresh, fresh["revision"])
            return
        if kind == "say":
            self._recover_running_say(cli, state_dir, fresh)
            return
        if kind == "recover":
            self._recover_running_recover(cli, state_dir, fresh)
            return
        if kind == "answer":
            self._recover_running_answer(cli, state_dir, fresh)
            return
        self._finish_op(cli, fresh, fresh["revision"], "failed", f"不支持的操作：{place.clip(kind, 20)}")

    def _recover_running_say(self, cli: state_client.Client, state_dir: Path, item: dict[str, Any]) -> None:
        op_id = item["op_id"]
        msg_id = core_web_sync.PREFIX + op_id
        owner_chat = self.runtime.access.owner_space()
        topic_id = item["topic_id"]
        # 1. Check job record (active + archive).
        job_rec = inbound_ledger.job_record(state_dir, msg_id)
        if job_rec is not None:
            merged = job_rec.get("merged_into_job_id")
            if merged not in (None, ""):
                self._finish_op(cli, item, item["revision"], "done", f"已作为补充并进任务 #{merged}")
            else:
                self._finish_op(cli, item, item["revision"], "done", f"已入队（任务 #{job_rec.get('job_id')}）")
            return
        # 2. Check supplement delivery records across topic, butler tracks, and ledger supplement_topic.
        led = inbound_ledger.entry(state_dir, msg_id)
        topics_to_check: list[str] = []
        for candidate in (topic_id, str(led.get("supplement_topic") or "")):
            if candidate and candidate not in topics_to_check:
                topics_to_check.append(candidate)
        if owner_chat and is_butler_root(topic_id, owner_chat):
            for member in butler_tracks.family_ids(owner_chat):
                if member not in topics_to_check:
                    topics_to_check.append(member)
        for cand_topic in topics_to_check:
            deliv = read_delivery(delivery_path(state_dir, cand_topic, msg_id))
            if deliv is None:
                continue
            d_status = str(deliv.get("status") or "")
            if d_status in ("sent", "read", "held"):
                self._finish_op(cli, item, item["revision"], "done", f"已作为补充交给任务 #{deliv.get('job_id') or '?'}")
                return
            if d_status in ("submitting", "uncertain"):
                self._finish_op(cli, item, item["revision"], "uncertain", "补充可能已经送到，没有重发；请到任务里看一眼")
                return
        # 3. Check inbound_ledger entry (covers butler merge / stop_word with no job row).
        fate = str(led.get("fate") or "")
        if fate == "stop_word":
            self._finish_stop_word_recovery(cli, state_dir, item, led, owner_chat)
            return
        if fate in ("job", "supplement", "answer", "held_note", "command", "extension", "quick_ask"):
            label = inbound_ledger.FATES.get(fate, "已处理")
            jid = led.get("job_id")
            msg = f"{label}（任务 #{jid}）" if jid else label
            self._finish_op(cli, item, item["revision"], "done", msg)
            return
        if fate in ("not_queued", "refused", "ignored", "yielded", "error"):
            why = str(led.get("why") or "")
            if not why:
                reason = str(led.get("reason") or "")
                why = inbound_ledger.REASONS.get(reason, reason)
            if not why:
                why = inbound_ledger.FATES.get(fate, "未发出")
            self._finish_op(cli, item, item["revision"], "failed", why)
            return
        # 4. Check question records matching answer_event == web-<op_id>.
        for cand_topic in topics_to_check:
            for _, q_rec in directory_store(state_dir / "questions").query(topic_id=cand_topic, readonly=True):
                if q_rec.get("answer_event") != msg_id:
                    continue
                q_status = str(q_rec.get("status") or "")
                if q_status == "answered":
                    self._finish_op(cli, item, item["revision"], "done", "已作为问题回答交给任务")
                    return
                if q_status == "uncertain":
                    self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
                    return
                if q_status == "submitting":
                    self._handle_own_submitting(cli, state_dir, item, q_rec)
                    return
                self._finish_op(cli, item, item["revision"], "done", "问题已处理")
                return
        # 5. No definitive destination found: never blindly replay say.
        self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_SAY_MESSAGE)

    def _finish_stop_word_recovery(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        led: dict[str, Any],
        owner_chat: str,
    ) -> None:
        target_topic = str(led.get("topic_id") or "") or item["topic_id"]
        target_jid = led.get("job_id")
        if owner_chat and target_topic:
            need_stop = (
                topic_stop.still_unstopped(self.runtime, state_dir, target_topic, owner_chat, target_jid)
                if target_jid
                else bool(self.runtime.jobs.open_in_topic(target_topic, owner_chat))
            )
            if need_stop:
                try:
                    ops = self.web_sync.ops
                    if is_butler_root_or_track(target_topic, owner_chat):
                        app, ctx = ops.butler_line(state_dir, owner_chat, target_topic)
                    else:
                        app, ctx = ops.topic(state_dir, owner_chat, target_topic)
                    open_jobs = self.runtime.jobs.open_in_topic(target_topic, owner_chat)
                    jobs = (
                        [j for j in open_jobs if str(j.job_id) == str(target_jid)]
                        if target_jid
                        else list(open_jobs)
                    )
                    if jobs:
                        with card_lanes.collecting() as later:
                            topic_stop.stop(
                                self.env,
                                app,
                                ctx,
                                owner_chat,
                                by="word",
                                event_id=f"page-stopword-{item['op_id']}",
                                jobs=jobs,
                                **topic_stop.words(self.env, owner_chat),
                            )
                        primary = [entry for entry in later if not entry[2]]
                        beside = [entry for entry in later if entry[2]]
                        if primary:
                            self._run_primary_follow_ups(self._ops_row(item), primary, beside)
                        self.web_sync.schedule_beside(self._ops_row(item), beside)
                except ValueError as exc:
                    self.runtime.log(f"page inbox stop_word redo skipped op={item['op_id']}: {exc}")
        self._finish_op(cli, item, item["revision"], "done", "已按停止词停止任务")

    def _recover_running_recover(self, cli: state_client.Client, state_dir: Path, item: dict[str, Any]) -> None:
        op_id = item["op_id"]
        msg_id = web_ops.RECOVER_PREFIX + op_id
        job_rec = inbound_ledger.job_record(state_dir, msg_id)
        if job_rec is not None:
            self._finish_op(cli, item, item["revision"], "done", f"已重新排上（任务 #{job_rec.get('job_id')}）")
            return
        raw_jid = str(item["payload"].get("job_id") or "").strip()
        if raw_jid and item["topic_id"]:
            for rec in topic_job_records(state_dir, item["topic_id"], readonly=True):
                if str(rec.get("job_id") or "") == raw_jid and rec.get("retried_by") == msg_id:
                    self._finish_op(cli, item, item["revision"], "done", "已重新排上")
                    return
        self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_RECOVER_MESSAGE)

    def _recover_running_answer(self, cli: state_client.Client, state_dir: Path, item: dict[str, Any]) -> None:
        payload = item["payload"]
        token = str(payload.get("token") or "")
        if not token:
            self._finish_op(cli, item, item["revision"], "failed", "没有问题编号")
            return
        record = read_object(state_dir / "questions" / f"{token}.json")
        if not record:
            self._finish_op(cli, item, item["revision"], "failed", "这个问题不认识，或不属于你的私聊")
            return
        if payload.get("hold_auto") is True:
            if record.get(night_auto_advance.HELD) is True:
                self._finish_op(cli, item, item["revision"], "done", night_auto_advance.HELD_HINT)
                return
            self._execute_ops_and_finish(cli, state_dir, item, item["revision"])
            return
        if payload.get("stop_auto") is True:
            self._recover_running_stop_auto(cli, state_dir, item, record)
            return
        if payload.get("override_auto") is True:
            self._recover_running_override_auto(cli, state_dir, item, record)
            return
        if payload.get("aside") is True:
            self._recover_running_aside(cli, state_dir, item, record)
            return
        if payload.get("restore") is True:
            self._recover_running_restore(cli, state_dir, item, record)
            return
        self._recover_running_normal_answer(cli, state_dir, item, record)

    def _continuation_needs_stop(self, state_dir: Path, record: dict[str, Any]) -> bool:
        cont_id = record.get("continuation_job_id")
        if not cont_id:
            return False
        token = str(record.get("token") or "")
        topic_id = str(record.get("topic_id") or "")
        chat_id = str(record.get("chat_id") or "")
        if topic_stop.still_unstopped(self.runtime, state_dir, topic_id, chat_id, cont_id):
            return True
        cont_rec = find_job_record(state_dir, f"answer-{token}")
        if cont_rec is None and topic_id:
            matches = topic_job_records(state_dir, topic_id, chat_id=chat_id, job_id=int(cont_id))
            cont_rec = matches[0] if matches else None
        if cont_rec is None:
            return False
        shown = as_shown(cont_rec)
        if shown.get("status") not in NOT_ENDED or shown.get("cancel_requested_by") or shown.get("status") == "cancel_requested":
            return False
        return runner_ipc.runner_for(self.runtime, state_dir, job_id=cont_id, key=f"answer-{token}") is not None

    def _stop_auto_continuation(self, state_dir: Path, item: dict[str, Any], record: dict[str, Any]) -> None:
        chat = str(record.get("chat_id") or "") or self.runtime.access.owner_space()
        topic_id = str(record.get("topic_id") or "") or item["topic_id"]
        ops = self.web_sync.ops
        if is_butler_root_or_track(topic_id, chat):
            app, ctx = ops.butler_line(state_dir, chat, topic_id)
        else:
            app, ctx = ops.topic(state_dir, chat, topic_id)
        owner = self.runtime.access.owner_id()
        app.controls.stop_auto_continuation(ctx, chat, record, core_web_sync.PREFIX + item["op_id"], owner, by="web")

    def _recover_running_stop_auto(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        ctrl = night_auto_advance.control(record)
        if not ctrl.get("stopped_at"):
            self._execute_ops_and_finish(cli, state_dir, item, item["revision"])
            return
        if self._continuation_needs_stop(state_dir, record):
            try:
                self._stop_auto_continuation(state_dir, item, record)
            except ValueError as exc:
                self._finish_op(cli, item, item["revision"], "failed", str(exc))
                return
        self._finish_op(cli, item, item["revision"], "done", "已停下来：这次自动推进接着做的那一轮已叫停；要继续，直接在话题里说")

    def _ensure_override_card(self, state_dir: Path, item: dict[str, Any], record: dict[str, Any], new_token: str) -> bool:
        """Create and publish the missing replacement card when a crash hit right after stamping ``overridden_at``."""
        new_path = state_dir / "questions" / f"{new_token}.json"
        chat = str(record.get("chat_id") or "") or self.runtime.access.owner_space()
        topic_id = str(record.get("topic_id") or "") or item["topic_id"]
        token = str(record.get("token") or "")
        now = time.time()
        replacement = {
            "token": new_token,
            "job_id": record["job_id"],
            "job_key": record.get("job_key", ""),
            "topic_id": record["topic_id"],
            "chat_id": record["chat_id"],
            **({agent_command.WEB_REPLY: record[agent_command.WEB_REPLY]} if agent_command.web_reply(record) else {}),
            "request_id": f"override-{token}",
            "questions": copy.deepcopy(record["questions"]),
            "blocking": True,
            "status": "pending",
            "display_pending": False,
            "body_delivery_required": False,
            "created_at": now,
            "shown_at": now,
            night_auto_advance.HELD: True,
            night_auto_advance.OVERRIDE_OF: token,
            "schema_version": 1,
            "revision": 1,
        }
        with resource_lock("question", new_path):
            existing = read_for_write(new_path)
            if isinstance(existing, Unreadable):
                return False
            if existing:
                return True
            write_private_text(new_path, json.dumps(replacement, ensure_ascii=False))
        ops = self.web_sync.ops
        app, ctx = (
            ops.butler_line(state_dir, chat, topic_id)
            if is_butler_root_or_track(topic_id, chat)
            else ops.topic(state_dir, chat, topic_id)
        )
        ops_row = self._ops_row(item)
        with card_lanes.collecting() as later:
            app.questions.paint_later(ctx, state_dir / "questions" / f"{token}.json")
            if topic_feishu_deliverable(getattr(self.runtime, "access", None), state_dir, chat, topic_id):
                app.questions.publish_question_card(ctx, replacement)
            else:
                app.questions.display.shown_on_page(ctx, replacement)
        primary = [entry for entry in later if not entry[2]]
        beside = [entry for entry in later if entry[2]]
        if primary:
            self._run_primary_follow_ups(ops_row, primary, beside)
        self.web_sync.schedule_beside(ops_row, beside)
        return True

    def _recover_running_override_auto(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        ctrl = night_auto_advance.control(record)
        if not ctrl.get("overridden_at"):
            self._execute_ops_and_finish(cli, state_dir, item, item["revision"])
            return
        override_token = str(ctrl.get("override_token") or "")
        if not override_token:
            self._finish_op(cli, item, item["revision"], "uncertain", "改选状态不完整，请查看话题中的问题卡")
            return
        try:
            card_ok = self._ensure_override_card(state_dir, item, record, override_token)
            if self._continuation_needs_stop(state_dir, record):
                self._stop_auto_continuation(state_dir, item, record)
        except Exception as exc:  # noqa: BLE001 - report repair failure cleanly without falsely marking done
            self.runtime.log(f"page inbox override_auto repair failed op={item['op_id']}: {type(exc).__name__}: {exc}")
            self._finish_op(cli, item, item["revision"], "uncertain", "改选恢复未确认完成，请查看话题中的问题卡")
            return
        if not card_ok:
            self._finish_op(cli, item, item["revision"], "uncertain", "改选新问题卡未确认创建，请查看话题状态")
            return
        self._finish_op(cli, item, item["revision"], "done", "已撤回自动选的推荐项，停掉了接着做的那一轮；新问题卡已发出，请重新选")

    def _recover_running_aside(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        event_id = core_web_sync.PREFIX + item["op_id"]
        status = str(record.get("status") or "pending")
        if record.get("set_aside_event") == event_id:
            self._finish_op(cli, item, item["revision"], "done", "先不管了：每题记为不回答，话题下一轮开始时告诉模型；在那之前可以撤销")
            return
        if status == "pending" and float(record.get("restored_at") or 0.0) > item["created_at"]:
            self._finish_op(cli, item, item["revision"], "failed", "这组题之后已在别处撤销不处理，当前仍在等你回答，本次未覆盖")
            return
        if status == SET_ASIDE:
            self._finish_op(cli, item, item["revision"], "done", "这组题已经先不管了")
            return
        if status == "answered" and record.get("response_kind") == SET_ASIDE:
            self._finish_op(cli, item, item["revision"], "done", "这组题之前已选过暂不处理，已告知模型")
            return
        self._execute_ops_and_finish(cli, state_dir, item, item["revision"])

    def _recover_running_restore(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        event_id = core_web_sync.PREFIX + item["op_id"]
        if record.get("restore_event") == event_id or record.get("status") == "pending":
            self._finish_op(cli, item, item["revision"], "done", "已撤销：这组题回到“等你”")
            return
        self._execute_ops_and_finish(cli, state_dir, item, item["revision"])

    def _recover_running_normal_answer(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        status = str(record.get("status") or "pending")
        event_id = core_web_sync.PREFIX + item["op_id"]
        if status == "pending":
            self._execute_ops_and_finish(cli, state_dir, item, item["revision"])
            return
        if status == "submitting" and record.get("answer_event") == event_id:
            self._handle_own_submitting(cli, state_dir, item, record)
            return
        if status == "answered" and record.get("answer_event") == event_id:
            payload = item["payload"]
            done_msg = (
                "已交给任务自行决定"
                if payload.get("delegate") is True
                else "补充说明已交给任务（题目算没答）"
                if payload.get("skip") is True
                else "答案已交给任务"
            )
            self._finish_op(cli, item, item["revision"], "done", done_msg)
            return
        if status == "uncertain" and record.get("answer_event") == event_id:
            self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
            return
        try:
            settled_msg = web_ops.Ops.settled(state_dir, record, item["payload"])
        except ValueError as exc:
            self._finish_op(cli, item, item["revision"], "failed", str(exc))
            return
        self._finish_op(cli, item, item["revision"], "done", settled_msg)

    def _is_job_live(self, state_dir: Path, job_key: str) -> bool:
        if not job_key:
            return False
        adopted = set(getattr(self.runtime, "adopted_keys", None) or ())
        if job_key in adopted or job_key in detached.live_keys(state_dir):
            return True
        with self.runtime.jobs.lock:
            return job_key in self.runtime.jobs.by_message_id

    def _handle_own_submitting(
        self,
        cli: state_client.Client,
        state_dir: Path,
        item: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        token = str(record.get("token") or "")
        job_key = str(record.get("job_key") or "")
        if not self._is_job_live(state_dir, job_key):
            if token and find_job_record(state_dir, f"answer-{token}") is not None:
                self._finish_op(cli, item, item["revision"], "done", "答案已交给任务")
                return
            self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
            return
        started = item["updated_at"] or item["created_at"]
        elapsed = max(0.0, time.time() - started) if started > 0 else 0.0
        remaining = SUBMITTING_WAIT_SECONDS - elapsed
        if remaining <= 0.0:
            if token and find_job_record(state_dir, f"answer-{token}") is not None:
                self._finish_op(cli, item, item["revision"], "done", "答案已交给任务")
            else:
                self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
            return
        deadline = time.monotonic() + remaining
        with self._lock:
            self._watching_submitting[item["op_id"]] = {
                "item": item,
                "token": token,
                "job_key": job_key,
                "deadline": deadline,
            }

    def _poll_submitting(self, cli: state_client.Client, state_dir: Path) -> None:
        """Advance live-runner ``submitting`` watches, transitioning to ``uncertain`` if the runner dies or 60 s pass."""
        with self._lock:
            watched = list(self._watching_submitting.items())
        if not watched:
            return
        now_mono = time.monotonic()
        for op_id, entry in watched:
            item = entry["item"]
            token = entry["token"]
            job_key = entry["job_key"]
            record = read_object(state_dir / "questions" / f"{token}.json") if token else {}
            status = str(record.get("status") or "")
            event_id = core_web_sync.PREFIX + op_id
            settled = False
            if not record:
                settled = self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
            elif status == "answered" and record.get("answer_event") == event_id:
                settled = self._finish_op(cli, item, item["revision"], "done", "答案已交给任务")
            elif status == "uncertain":
                settled = self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
            elif status != "submitting":
                try:
                    msg = web_ops.Ops.settled(state_dir, record, item["payload"])
                    settled = self._finish_op(cli, item, item["revision"], "done", msg)
                except ValueError as exc:
                    settled = self._finish_op(cli, item, item["revision"], "failed", str(exc))
            elif not self._is_job_live(state_dir, job_key) or now_mono >= entry["deadline"]:
                if token and find_job_record(state_dir, f"answer-{token}") is not None:
                    settled = self._finish_op(cli, item, item["revision"], "done", "答案已交给任务")
                else:
                    settled = self._finish_op(cli, item, item["revision"], "uncertain", UNCERTAIN_ANSWER_MESSAGE)
            if settled:
                with self._lock:
                    self._watching_submitting.pop(op_id, None)

    # -- startup catch-up and live change watcher -------------------------------------------------------------------------

    def _catch_up(self, cli: state_client.Client, state_dir: Path, wait_all: bool, connect_timeout: float) -> tuple[str, int]:
        """Snapshot ``status`` cursor first, then process ``stop`` ops ahead of all other ops in ascending ``n`` order."""
        status = cli.call("status", {}, timeout=connect_timeout)
        generation = str(status.get("generation") or "")
        head_seq = int(status.get("last_change_seq") or 0)
        running_items = [parse_workflow_row(row) for row in self._list_by_state(cli, "running", timeout=connect_timeout)]
        accepted_items = [parse_workflow_row(row) for row in self._list_by_state(cli, "accepted", timeout=connect_timeout)]

        # Phase 1: all stops (both interrupted running and newly accepted), sorted by n ascending.
        stop_batch: list[tuple[dict[str, Any], bool]] = (
            [(item, True) for item in running_items if item["kind"] == "stop"]
            + [(item, False) for item in accepted_items if item["kind"] == "stop"]
        )
        stop_batch.sort(key=lambda pair: (pair[0]["n"], pair[0]["created_at"], pair[0]["op_id"]))
        stop_events = self._dispatch_stops(state_dir, stop_batch)
        self._wait_batch(stop_events, "stop")

        # Phase 2: all remaining ops in ascending n order (running recovery + accepted execution).
        other_batch: list[tuple[dict[str, Any], bool]] = (
            [(item, True) for item in running_items if item["kind"] != "stop"]
            + [(item, False) for item in accepted_items if item["kind"] != "stop"]
        )
        other_batch.sort(key=lambda pair: (pair[0]["n"], pair[0]["created_at"], pair[0]["op_id"]))
        other_events = [
            ev
            for item, is_rec in other_batch
            if (ev := self._dispatch_item(state_dir, item, is_recovery=is_rec)) is not None
        ]
        if wait_all:
            self._wait_batch(other_events, "other")
        return generation, head_seq

    def _wait_batch(self, events: list[threading.Event], label: str) -> None:
        """Wait for a catch-up batch at most ``CATCH_UP_WAIT_SECONDS``; what is left goes on in its own lane."""
        if not events:
            return
        deadline = time.monotonic() + CATCH_UP_WAIT_SECONDS
        left = 0
        for ev in events:
            if self.runtime.shutdown.is_set() or not ev.wait(max(0.0, deadline - time.monotonic())):
                left += 1
        if left:
            self.runtime.log(f"page inbox catch-up: {left} {label} op(s) still running after {CATCH_UP_WAIT_SECONDS:.0f} s")

    def recover_startup(self, ctx) -> None:
        """Startup recovery: after adopting runners & ``recover_question_delivery``, before auto-retry & timers."""
        state_dir = Path(ctx.state_dir)
        cli: state_client.Client | None = None
        try:
            cli = self._client_for(state_dir)
            generation, head_seq = self._catch_up(cli, state_dir, wait_all=True, connect_timeout=STARTUP_CONNECT_TIMEOUT)
            self._cursor_generation = generation
            self._cursor_seq = head_seq
            self._startup_synced = True
        except (state_client.Unreachable, state_client.Refused):
            self._startup_synced = False
        except Exception as exc:  # noqa: BLE001 - page DB failure must never block Bridge startup
            self.runtime.log(f"page inbox startup recovery skipped: {type(exc).__name__}: {exc}")
            self._startup_synced = False
        finally:
            if cli is not None:
                cli.close()

    def _consume_changes(self, cli: state_client.Client, state_dir: Path, rows: list[dict[str, Any]]) -> None:
        changed_ids: list[str] = []
        seen: set[str] = set()
        for ch in rows:
            if (
                ch.get("entity_type") == "workflows"
                and ch.get("op") == "upsert"
                and not ch.get("quiet")
            ):
                entity_id = str(ch.get("entity_id") or "")
                if entity_id.startswith("page_op:"):
                    op_id = entity_id[len("page_op:"):]
                    if op_id and op_id not in seen:
                        seen.add(op_id)
                        changed_ids.append(op_id)
        if not changed_ids:
            return
        accepted: list[dict[str, Any]] = []
        for op_id in changed_ids:
            with self._lock:
                if op_id in self._inflight or op_id in self._watching_submitting:
                    continue
            row = self._fetch_row(cli, op_id)
            if row is not None and str(row.get("state") or "") == "accepted":
                accepted.append(parse_workflow_row(row))
        stops = sorted(
            [item for item in accepted if item["kind"] == "stop"],
            key=lambda item: (item["n"], item["created_at"], item["op_id"]),
        )
        others = sorted(
            [item for item in accepted if item["kind"] != "stop"],
            key=lambda item: (item["n"], item["created_at"], item["op_id"]),
        )
        self._dispatch_stops(state_dir, [(item, False) for item in stops])
        for item in others:
            self._dispatch_item(state_dir, item, is_recovery=False)

    def run(self, ctx) -> None:
        """Watch loop thread: follow ``changes.watch`` on the host-local page DB until Bridge shutdown."""
        state_dir = Path(ctx.state_dir)
        cli: state_client.Client | None = None
        backoff = RECONNECT_MIN
        logged_down = False
        try:
            while not self.runtime.shutdown.is_set():
                try:
                    if cli is None:
                        cli = self._client_for(state_dir)
                    if not self._cursor_generation or not self._startup_synced or self._resync.is_set():
                        self._resync.clear()
                        gen, seq = self._catch_up(cli, state_dir, wait_all=False, connect_timeout=state_client.TIMEOUT)
                        self._cursor_generation = gen
                        self._cursor_seq = seq
                        self._startup_synced = True
                        if logged_down:
                            self.runtime.log("page inbox connected to host-local page DB")
                            logged_down = False
                        backoff = RECONNECT_MIN
                    self._poll_submitting(cli, state_dir)
                    if self._resync.is_set():
                        continue
                    with self._lock:
                        has_submitting = bool(self._watching_submitting)
                    wait_ms = SUBMITTING_POLL_MS if has_submitting else WATCH_WAIT_MS
                    res = cli.changes_watch(
                        self._cursor_generation,
                        after_seq=self._cursor_seq,
                        wait_ms=wait_ms,
                    )
                    changes = res.get("rows") or []
                    if changes:
                        self._consume_changes(cli, state_dir, changes)
                        self._cursor_seq = max(self._cursor_seq, int(changes[-1].get("seq") or self._cursor_seq))
                    self._poll_submitting(cli, state_dir)
                    backoff = RECONNECT_MIN
                except state_client.Refused as exc:
                    if exc.code in ("generation_changed", "cursor_expired"):
                        self._cursor_generation = ""
                        self._startup_synced = False
                        continue
                    if cli is not None:
                        cli.close()
                    self._startup_synced = False  # 游标可能已越过没取到的那条，恢复后整份补收。
                    if not logged_down:
                        self.runtime.log(f"page inbox waiting for page DB ({exc.code}: {exc.message})")
                        logged_down = True
                    self.runtime.shutdown.wait(backoff)
                    backoff = min(backoff * 2.0, RECONNECT_MAX)
                except state_client.Unreachable as exc:
                    if cli is not None:
                        cli.close()
                    self._cursor_generation = ""
                    self._startup_synced = False
                    if not logged_down:
                        self.runtime.log(f"page inbox page DB unreachable ({type(exc).__name__}); retrying")
                        logged_down = True
                    self.runtime.shutdown.wait(backoff)
                    backoff = min(backoff * 2.0, RECONNECT_MAX)
                except Exception as exc:  # noqa: BLE001 - watcher must never die silently
                    if cli is not None:
                        cli.close()
                    self._cursor_generation = ""
                    self._startup_synced = False
                    self.runtime.log(f"page inbox loop error: {type(exc).__name__}: {exc}")
                    self.runtime.shutdown.wait(backoff)
                    backoff = min(backoff * 2.0, RECONNECT_MAX)
        finally:
            if cli is not None:
                cli.close()
