"""End-to-end tests for Contract v81 workbench projection, ``workbench.dirty`` notifications and 10 new ``plugin_op`` RPCs."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugins, web_sync as app_web
from covey.core import plugin_market, plugin_store, web_sync
from test_web_sync import WebCase


FAKE_IM_PLUGIN_SCRIPT = textwrap.dedent(
    """\
    import json
    import sys
    import time

    sent_ids = {}

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if method == "shutdown":
            break
        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"ok": True, "version": params.get("version", "1.0.0"), "auth_state": "signed_in"},
            })
            continue
        if method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {"pong": True}})
            continue

        if method == "im.chats":
            if params.get("since_rev") == "rev-deny":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32008,
                        "message": "缺少会话读取权限",
                        "data": {"missing_scopes": ["im:chat:read"], "reauth_hint": "请重新授权会话读取权限"},
                    },
                })
                continue
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "echo": {"folder": params.get("folder", ""), "filter": params.get("filter", "")},
                    "chats": [
                        {
                            "chat_id": "c_group_1",
                            "chat_type": "group",
                            "title": "项目协作群",
                            "avatar_fallback": "协",
                            "unread_hint": "dot",
                            "open_url": "https://chat.example.com/c/1",
                        },
                        {
                            "chat_id": "c_dm_1",
                            "chat_type": "dm",
                            "title": "林屿",
                            "avatar_fallback": "林",
                            "unread_hint": "none",
                            "open_url": "javascript:alert(1)",
                        },
                    ],
                    "has_more": False,
                    "rev": "rev-42",
                    "readonly_notice": "浏览不改已读状态",
                },
            })
            continue

        if method == "im.contacts_search":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "contacts": [
                        {
                            "contact_id": "u_lin",
                            "kind": "user",
                            "name": "林屿",
                            "avatar_fallback": "林",
                            "has_chatted": False,
                        }
                    ],
                    "has_more": False,
                    "index_delay_notice": "搜索索引可能有约 1 分钟延迟",
                },
            })
            continue

        if method == "im.chats_search":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "chats": [{"chat_id": "c_group_1", "chat_type": "group", "title": "项目协作群", "avatar_fallback": "协", "unread_hint": "none"}],
                    "has_more": False,
                },
            })
            continue

        if method == "im.open_dm":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "draft_target": {"kind": "contact", "contact_id": params.get("contact_id")},
                    "title": "林屿",
                    "has_history": False,
                },
            })
            continue

        if method == "im.messages":
            if params.get("chat_id") == "c_huge":
                msgs = [
                    {
                        "msg_id": f"m_{i}",
                        "sender": {"id": "u_1", "name": "成员", "kind": "user", "is_self": False},
                        "msg_type": "text",
                        "text": "超长测试内容 " + ("A" * 2048),
                        "created_at": 1796000000 + i,
                    }
                    for i in range(60)
                ]
                send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_huge", "messages": msgs, "has_more": False}})
                continue
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "chat_id": params.get("chat_id") or "c_dm_1",
                    "messages": [
                        {
                            "msg_id": "m_1",
                            "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                            "msg_type": "text",
                            "text": "请确认一下 token=top-secret-token-value-123456",
                            "created_at": 1796000001,
                            "open_url": "https://chat.example.com/m/1",
                        },
                        {
                            "msg_id": "m_2",
                            "sender": {"id": "u_lin", "name": "林屿", "kind": "user", "is_self": False},
                            "msg_type": "text",
                            "text": "链接过滤测试",
                            "created_at": 1796000002,
                            "open_url": "javascript:void(0)",
                        },
                    ],
                    "has_more": False,
                    "latest_msg_id": "m_2",
                },
            })
            continue

        if method == "im.members":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "members": [{"id": "u_lin", "name": "林屿", "kind": "user"}],
                    "total": 1,
                    "has_more": False,
                },
            })
            continue

        if method in ("im.send", "im.reply"):
            text = str(params.get("text") or "")
            cid = str(params.get("client_msg_id") or "")
            if text == "TRIGGER_PERM_DENIED":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32008,
                        "message": "缺少用户发消息权限",
                        "data": {
                            "missing_scopes": ["im:message.send_as_user"],
                            "reauth_hint": "请先在插件设置完成发信权限授权",
                        },
                    },
                })
                continue
            if text == "TRIGGER_NOT_SENT":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32006,
                        "message": "会话不存在，未发出",
                        "data": {"sent": "no", "retryable": False},
                    },
                })
                continue
            if text == "TRIGGER_UNCERTAIN":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32005,
                        "message": "网络在确认前中断",
                        "data": {"sent": "unknown"},
                    },
                })
                continue
            if text == "TRIGGER_BAD_OUTCOME":
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "MAYBE", "retryable": True}})
                continue
            if text == "TRIGGER_DIRTY":
                send({
                    "jsonrpc": "2.0",
                    "method": "workbench.dirty",
                    "params": {
                        "entry_id": "messages",
                        "scope": "chat",
                        "chat_id": "c_group_1",
                        "badge": {"text": "3", "tone": "accent"},
                        "ts": int(time.time()),
                    },
                })
            if cid in sent_ids:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "outcome": "SENT",
                        "msg_id": sent_ids[cid],
                        "chat_id": params.get("chat_id") or "c_dm_new",
                        "replayed": True,
                    },
                })
                continue
            new_mid = f"om_{len(sent_ids) + 1}"
            sent_ids[cid] = new_mid
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "outcome": "SENT",
                    "msg_id": new_mid,
                    "chat_id": params.get("chat_id") or "c_dm_new",
                    "created_at": 1796000100,
                    "replayed": False,
                },
            })
            continue

        if method == "workbench.view":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"spec": {"v": 2, "blocks": []}, "rev": "wb-v1", "ttl_seconds": 30},
            })
            continue

        if method == "workbench.action":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "ok": True,
                    "toast": "已刷新面板",
                    "prefill_draft": {"target": "butler", "text": "请跟进告警"},
                },
            })
            continue

        if method == "im.media":
            import os
            import struct
            import zlib

            def png_bytes():
                def chunk(kind, data):
                    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
                raw = zlib.compress(b"\\x00\\xff\\x00\\x00")
                return (b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                        + chunk(b"IDAT", raw) + chunk(b"IEND", b""))

            root = os.environ["COVEY_PLUGIN_DATA_DIR"]
            os.makedirs(os.path.join(root, "media"), exist_ok=True)
            pic = os.path.join(root, "media", "pic.png")
            with open(pic, "wb") as out:
                out.write(png_bytes())
            outside = os.path.join(os.path.dirname(root), "outside.png")
            with open(outside, "wb") as out:
                out.write(png_bytes())
            key = params.get("resource_key")
            path, size = pic, os.path.getsize(pic)
            if key == "outside":
                path = outside
            elif key == "link":
                path = os.path.join(root, "media", "link.png")
                if not os.path.islink(path):
                    os.symlink(outside, path)
            elif key == "fake":
                path = os.path.join(root, "media", "fake.png")
                with open(path, "wb") as out:
                    out.write(b"<svg onload=alert(1)>")
                size = os.path.getsize(path)
            elif key == "mismatch":
                size += 7
            send({"jsonrpc": "2.0", "id": rid, "result": {"file_path": path, "mime_type": "image/png", "size_bytes": size}})
            continue

        if method == "im.avatars":
            import base64
            import os

            root = os.environ["COVEY_PLUGIN_DATA_DIR"]
            os.makedirs(os.path.join(root, "avatars"), exist_ok=True)
            # 1x1 PNG
            png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
            rows = []
            for key in params.get("keys") or []:
                if key == "av_none":
                    continue
                path = os.path.join(root, "avatars", key + ".png")
                if key == "av_out":
                    path = os.path.join(os.path.dirname(root), "av_out.png")
                with open(path, "wb") as out:
                    out.write(png if key != "av_fake" else b"<svg/>")
                rows.append({"key": key, "file_path": path, "size_bytes": os.path.getsize(path)})
            rows.append({"key": "not_asked", "file_path": os.path.join(root, "avatars", "av_ok.png")})
            send({"jsonrpc": "2.0", "id": rid, "result": {"avatars": rows}})
            continue

        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})
    """
)


def _im_manifest(plugin_id: str = "demo-im", send_text: bool = True, media_read: bool = True) -> dict:
    return {
        "manifest_version": 1,
        "id": plugin_id,
        "name": "通用聊天插件",
        "version": "1.0.0",
        "description": "支持工作台聊天的通用插件",
        "publisher": "covey-test",
        "homepage": "https://example.com/plugins/demo-im",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python3", "-I", "run.py"],
            "python_requires": ">=3.10",
            "activation": "on_call",
            "ready_timeout_seconds": 10,
            "rpc_timeout_seconds": 10,
        },
        "contributes": {
            "workbench": [
                {
                    "id": "messages",
                    "title": "消息会话",
                    "short_title": "消息",
                    "icon": "message-square",
                    "template": "im_chat",
                    "badge_mode": "dot_or_count",
                    "capabilities": {
                        "search_contacts": True,
                        "search_chats": True,
                        "open_dm": True,
                        "group_members": True,
                        "mentions": True,
                        "mention_all": True,
                        "reply": True,
                        "reply_in_thread": True,
                        "send_text": send_text,
                        "read_never_marks_read": True,
                        "dirty_hint_realtime": True,
                        "media_read": media_read,
                        "avatars": media_read,
                        "folders": media_read,
                        "filter_unread": media_read,
                        "filter_mention": media_read,
                    },
                    "open_external_label": "在原应用打开",
                },
                {
                    "id": "monitor",
                    "title": "状态看板",
                    "short_title": "看板",
                    "icon": "activity",
                    "template": "dashboard",
                    "capabilities": {"refresh": True},
                },
            ]
        },
        "secrets": [
            {"key": "api_token", "title": "接口密钥", "managed_by": "user", "required": False},
        ],
        "permissions": {
            "network_hosts": ["chat.example.com"],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "medium",
            "summary": ["读写消息与工作台看板"],
        },
    }


def _pack_plugin(path: Path, mf: dict) -> tuple[str, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mf_bytes = json.dumps(mf, ensure_ascii=False, indent=2).encode("utf-8")
        info = tarfile.TarInfo("covey-plugin.json")
        info.size = len(mf_bytes)
        tf.addfile(info, io.BytesIO(mf_bytes))

        script_bytes = FAKE_IM_PLUGIN_SCRIPT.encode("utf-8")
        s_info = tarfile.TarInfo("run.py")
        s_info.size = len(script_bytes)
        tf.addfile(s_info, io.BytesIO(script_bytes))
    raw = buf.getvalue()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), len(raw)


class WebPluginImOpsTest(WebCase):
    def setUp(self):
        super().setUp()
        exec_base = os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None
        self.plugin_tmp = tempfile.TemporaryDirectory(dir=exec_base)
        self.plugin_root = Path(self.plugin_tmp.name)
        self.paths = plugin_store.resolve_paths(
            data_home=self.plugin_root / "data",
            state_dir=self.state,
        )
        plugin_store.ensure_layout(self.paths)
        self.mgr = PluginManager(self.paths)
        self.runtime.plugins = self.mgr
        self.runtime.access.is_owner = lambda uid: True
        self.env.features = ()
        self.web.contract = web_sync.CONTRACT_VERSION
        self.web.writes_acks = True
        self.seq = 0

        self._install_plugin("demo-im", send_text=True)
        self._install_plugin("readonly-im", send_text=False)

    def tearDown(self):
        try:
            self.sync.ops.web_plugins.wait_workers(timeout=2.0)
        finally:
            self.mgr.close()
            self.plugin_tmp.cleanup()
        super().tearDown()

    def _install_plugin(self, plugin_id: str, send_text: bool = True) -> None:
        mf = _im_manifest(plugin_id, send_text=send_text, media_read=send_text)
        tar_path = self.plugin_root / f"{plugin_id}-1.0.0.tar.gz"
        sha, size = _pack_plugin(tar_path, mf)
        idx_path = self.plugin_root / f"{plugin_id}-market.json"
        idx_path.write_text(
            json.dumps(
                {
                    "index_version": 1,
                    "market_id": f"mkt-{plugin_id}",
                    "name": "测试市场",
                    "trust_tier": "private",
                    "updated_at": "2026-12-08T00:00:00Z",
                    "plugins": [
                        {
                            "id": plugin_id,
                            "manifest": mf,
                            "packages": [{"platforms": ["any"], "url": tar_path.as_uri(), "sha256": sha, "size_bytes": size}],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        plugin_market.add_market_source(self.paths, f"mkt-{plugin_id}", idx_path.as_uri(), name="测试市场", trust_tier="private")
        plugin_market.refresh_all_markets(self.paths, market_id=f"mkt-{plugin_id}")
        plan = plugin_market.preview_install(self.paths, plugin_id, market_id=f"mkt-{plugin_id}")
        plugin_market.commit_install(
            self.paths,
            plan["plan_id"],
            plan["plan_hash"],
            risk_acknowledged=True,
            enable_after=True,
            install_deps=False,
        )

    def _run_op(self, **payload) -> dict:
        self.seq += 1
        op_id = f"wb-op-{self.seq}"
        row = {"seq": self.seq, "op_id": op_id, "kind": "plugin_op", "payload": payload}
        before = len(self.web.acks)
        self.sync.do_op(row, time.time())
        self.assertGreater(len(self.web.acks), before)
        return self.web.acks[-1]

    def _latest_index(self) -> dict:
        for body in reversed(self.web.upserts):
            for it in body.get("items") or ():
                if it.get("type") == "settings" and it.get("key") == web_plugins.INDEX_KEY:
                    return it["data"]
        raise AssertionError("plugin:index not pushed")

    def test_im_media_reads_only_inside_the_plugin_data_dir_and_sends_through_the_image_channel(self):
        self.sync.inbox_once()
        base = {"action": "im_media", "plugin_id": "demo-im", "chat_id": "c_group_1", "msg_id": "m1", "kind": "image"}
        ok = self._run_op(**base, resource_key="ok")
        self.assertEqual(ok["state"], "done")
        self.assertRegex(ok["data"]["image_id"], r"^[0-9a-f]{32}$")
        self.assertEqual((ok["data"]["w"], ok["data"]["h"]), (1, 1))
        self.assertNotIn("file_path", ok["data"])
        posted = [path for method, path, _ in self.web.seen if method == "POST" and path.startswith("/sync/image")]
        self.assertEqual(len([p for p in posted if p == "/sync/image"]), 2)  # 缩略图和大图各一份
        again = self._run_op(**base, resource_key="ok")
        self.assertEqual(again["data"]["image_id"], ok["data"]["image_id"])
        self.assertEqual(len([path for method, path, _ in self.web.seen if path == "/sync/image"]), 2)  # 同一张图只传一次

        for key, words in (("outside", "不在插件自己的数据目录里"), ("link", "软链"), ("fake", "不是能显示的图片格式"),
                           ("mismatch", "大小和插件说的不一致")):
            with self.subTest(key=key):
                bad = self._run_op(**base, resource_key=key)
                self.assertEqual(bad["state"], "failed")
                self.assertIn(words, bad["message"])

        plain = self._run_op(**{**base, "plugin_id": "readonly-im"}, resource_key="ok")
        self.assertEqual(plain["state"], "done")
        self.assertEqual(plain["data"]["error_code"], "unsupported")
        bad_kind = self._run_op(**{**base, "kind": "file"}, resource_key="ok")
        self.assertEqual(bad_kind["state"], "failed")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": base}), "plugin-media")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_messages", "after_msg_id": "m9"}}), "plugin-poll")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_chats", "since_rev": "r1"}}), "plugin-poll")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_messages", "chat_id": "c1"}}), "plugin-read")

    def test_im_avatars_batch_reads_inside_the_plugin_data_dir_and_maps_keys_to_page_images(self):
        self.sync.inbox_once()
        base = {"action": "im_avatars", "plugin_id": "demo-im"}
        got = self._run_op(**base, keys=["av_ok", "av_ok", "av_out", "av_fake", "av_none"])
        self.assertEqual(got["state"], "done")
        shown = {row["key"]: row["image_id"] for row in got["data"]["avatars"]}
        self.assertEqual(set(shown), {"av_ok"})  # 重复的 key 只换一次，插件多给的不认
        self.assertRegex(shown["av_ok"], r"^[0-9a-f]{32}$")
        self.assertEqual(got["data"]["missing"], ["av_out", "av_fake", "av_none"])
        self.assertNotIn("file_path", json.dumps(got["data"]))

        plain = self._run_op(**{**base, "plugin_id": "readonly-im"}, keys=["av_ok"])
        self.assertEqual(plain["data"]["error_code"], "unsupported")
        for bad in ([], ["x"] * (web_plugins.IM_AVATAR_KEYS_MAX + 1), [""], [7], "av_ok"):
            with self.subTest(keys=bad):
                self.assertEqual(self._run_op(**base, keys=bad)["state"], "failed")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_avatars", "keys": ["a"]}}), "plugin-avatar")

    def test_im_chats_passes_folder_and_the_unread_and_mention_filters(self):
        self.sync.inbox_once()
        base = {"action": "im_chats", "plugin_id": "demo-im"}
        for flt in ("unread", "mention", "dm"):
            with self.subTest(filter=flt):
                got = self._run_op(**base, filter=flt)
                self.assertEqual(got["state"], "done")
                self.assertEqual(got["data"]["echo"]["filter"], flt)
        inside = self._run_op(**base, folder="f_box")
        self.assertEqual(inside["data"]["echo"]["folder"], "f_box")
        self.assertEqual(self._run_op(**base, filter="pinned")["state"], "failed")
        self.assertEqual(self._run_op(**base, folder="x" * 129)["state"], "failed")

    def test_contract_v81_lanes_and_v80_compatibility(self):
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, 81)
        self.assertEqual(web_sync.PLUGINS_FROM, 80)

        for read_act in (
            "im_chats",
            "im_contacts_search",
            "im_chats_search",
            "im_open_dm",
            "im_messages",
            "im_members",
            "workbench_view",
        ):
            self.assertEqual(app_web.WebSync.lane_of({"kind": "plugin_op", "payload": {"action": read_act}}), "plugin-read")

        for write_act in ("im_send", "im_reply", "workbench_action"):
            self.assertEqual(app_web.WebSync.lane_of({"kind": "plugin_op", "payload": {"action": write_act}}), "plugins")

        # Backward compatibility: v80 page still receives plugin:index with optional workbench[].
        self.web.contract = 80
        self.sync.inbox_once()
        pushed = self.sync.push_plugins(full=True, force=True)
        self.assertGreater(pushed, 0)
        idx = self._latest_index()
        self.assertLessEqual(web_plugins._json_bytes(idx), web_plugins.INDEX_MAX_BYTES)
        demo_row = next(item for item in idx["items"] if item["id"] == "demo-im")
        self.assertIn("workbench", demo_row)
        self.assertEqual([w["entry_id"] for w in demo_row["workbench"]], ["messages", "monitor"])
        self.assertEqual(demo_row["workbench"][0]["template"], "im_chat")

    def test_all_ten_new_ops_redaction_budget_and_three_state_outcomes(self):
        self.sync.inbox_once()
        self.sync.push_plugins(full=True, force=True)

        # Save a secret so log ring redactor masks it if echoed in message text.
        sec_ack = self._run_op(action="secret_set", plugin_id="demo-im", name="api_token", value="top-secret-token-value-123456")
        self.assertEqual(sec_ack["state"], "done")

        upserts_before = len(self.web.upserts)

        # 1. im_chats (read, https link sanitized, no secondary upsert push)
        r_chats = self._run_op(action="im_chats", plugin_id="demo-im", limit=20, filter="all")
        self.assertEqual(r_chats["state"], "done")
        self.assertEqual(r_chats["data"]["chats"][0]["open_url"], "https://chat.example.com/c/1")
        self.assertNotIn("open_url", r_chats["data"]["chats"][1])

        # Permission denied (-32008) on read preserves missing_scopes & reauth_hint.
        r_deny = self._run_op(action="im_chats", plugin_id="demo-im", since_rev="rev-deny")
        self.assertEqual(r_deny["state"], "done")
        self.assertFalse(r_deny["data"]["ok"])
        self.assertEqual(r_deny["data"]["error_code"], "permission_denied")
        self.assertEqual(r_deny["data"]["missing_scopes"], ["im:chat:read"])
        self.assertIn("重新授权", r_deny["data"]["reauth_hint"])

        # 2. im_contacts_search & 3. im_chats_search & 4. im_open_dm
        r_contacts = self._run_op(action="im_contacts_search", plugin_id="demo-im", query="林屿", include_bots=True)
        self.assertEqual(r_contacts["state"], "done")
        self.assertEqual(r_contacts["data"]["contacts"][0]["contact_id"], "u_lin")

        r_csearch = self._run_op(action="im_chats_search", plugin_id="demo-im", query="项目", limit=10)
        self.assertEqual(r_csearch["state"], "done")
        self.assertEqual(r_csearch["data"]["chats"][0]["chat_id"], "c_group_1")

        r_dm = self._run_op(action="im_open_dm", plugin_id="demo-im", contact_id="u_lin")
        self.assertEqual(r_dm["state"], "done")
        self.assertFalse(r_dm["data"]["has_history"])
        self.assertEqual(r_dm["data"]["draft_target"]["contact_id"], "u_lin")

        # 5. im_messages (readonly_preserved, secret redaction, url filter, 96 KiB truncation marker)
        r_msgs = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_group_1", limit=30)
        self.assertEqual(r_msgs["state"], "done")
        self.assertTrue(r_msgs["data"]["readonly_preserved"])
        self.assertNotIn("top-secret-token-value-123456", r_msgs["data"]["messages"][0]["text"])
        self.assertIn("***", r_msgs["data"]["messages"][0]["text"])
        self.assertNotIn("open_url", r_msgs["data"]["messages"][1])

        r_huge = self._run_op(action="im_messages", plugin_id="demo-im", chat_id="c_huge", limit=40)
        self.assertEqual(r_huge["state"], "done")
        self.assertTrue(r_huge["data"]["truncated"])
        self.assertTrue(r_huge["data"]["has_more"])
        self.assertLessEqual(web_plugins._json_bytes(r_huge["data"]), web_plugins.IM_MESSAGES_MAX_BYTES)

        # 6. im_members
        r_mem = self._run_op(action="im_members", plugin_id="demo-im", chat_id="c_group_1", limit=100)
        self.assertEqual(r_mem["state"], "done")
        self.assertEqual(r_mem["data"]["members"][0]["id"], "u_lin")

        # 7. workbench_view & 8. workbench_action
        r_view = self._run_op(action="workbench_view", plugin_id="demo-im", entry_id="monitor", route="/")
        self.assertEqual(r_view["state"], "done")
        self.assertEqual(r_view["data"]["rev"], "wb-v1")

        r_act = self._run_op(
            action="workbench_action",
            plugin_id="demo-im",
            entry_id="monitor",
            action_id="refresh",
            client_action_id="act_001",
            payload={"force": True},
        )
        self.assertEqual(r_act["state"], "done")
        self.assertTrue(r_act["data"]["ok"])
        self.assertEqual(r_act["data"]["prefill_draft"]["target"], "butler")

        # None of the read / workbench RPCs triggered secondary plugin:index upserts.
        self.assertEqual(len(self.web.upserts), upserts_before)

        # 9. im_send: SENT + idempotent replay + mentions
        r_send = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_1234567890abcdef12345678",
            chat_id="c_group_1",
            text="你好 @林屿",
            mentions=[{"id": "u_lin", "name": "林屿", "is_all": False}],
        )
        self.assertEqual(r_send["state"], "done")
        self.assertEqual(r_send["data"]["outcome"], "SENT")
        self.assertFalse(r_send["data"]["replayed"])
        first_mid = r_send["data"]["msg_id"]

        r_replay = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_1234567890abcdef12345678",
            chat_id="c_group_1",
            text="你好 @林屿",
        )
        self.assertEqual(r_replay["data"]["outcome"], "SENT")
        self.assertTrue(r_replay["data"]["replayed"])
        self.assertEqual(r_replay["data"]["msg_id"], first_mid)

        # 10. im_reply + three-state errors (-32008, -32006, -32005, invalid outcome)
        r_reply = self._run_op(
            action="im_reply",
            plugin_id="demo-im",
            client_msg_id="cvm_reply_001",
            chat_id="c_group_1",
            reply_to_msg_id="m_1",
            in_thread=True,
            text="收到",
        )
        self.assertEqual(r_reply["data"]["outcome"], "SENT")

        r_perm = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_perm_001",
            chat_id="c_group_1",
            text="TRIGGER_PERM_DENIED",
        )
        self.assertEqual(r_perm["data"]["outcome"], "NOT_SENT")
        self.assertEqual(r_perm["data"]["error_code"], "permission_denied")
        self.assertEqual(r_perm["data"]["missing_scopes"], ["im:message.send_as_user"])
        self.assertIn("授权", r_perm["data"]["reauth_hint"])
        self.assertFalse(r_perm["data"]["retryable"])

        r_ns = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_ns_001",
            chat_id="c_group_1",
            text="TRIGGER_NOT_SENT",
        )
        self.assertEqual(r_ns["data"]["outcome"], "NOT_SENT")
        self.assertFalse(r_ns["data"]["retryable"])

        r_unc = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_unc_001",
            chat_id="c_group_1",
            text="TRIGGER_UNCERTAIN",
        )
        self.assertEqual(r_unc["data"]["outcome"], "UNCERTAIN")
        self.assertFalse(r_unc["data"]["retryable"])

        r_bad_out = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_bad_001",
            chat_id="c_group_1",
            text="TRIGGER_BAD_OUTCOME",
        )
        self.assertEqual(r_bad_out["data"]["outcome"], "UNCERTAIN")
        self.assertFalse(r_bad_out["data"]["retryable"])

        # Plugin without send_text capability cannot send.
        r_ro = self._run_op(
            action="im_send",
            plugin_id="readonly-im",
            client_msg_id="cvm_ro_001",
            chat_id="c_group_1",
            text="测试",
        )
        self.assertEqual(r_ro["data"]["outcome"], "NOT_SENT")
        self.assertEqual(r_ro["data"]["error_code"], "permission_denied")

    def test_validation_guards_and_workbench_dirty_notification_throttle(self):
        self.sync.inbox_once()
        self.sync.push_plugins(full=True, force=True)

        # client_msg_id > 50 chars rejected.
        bad_cid = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="x" * 51,
            chat_id="c_group_1",
            text="hi",
        )
        self.assertEqual(bad_cid["state"], "failed")

        # Oversized text (> 12 KiB) rejected.
        bad_text = self._run_op(
            action="im_send",
            plugin_id="demo-im",
            client_msg_id="cvm_big_001",
            chat_id="c_group_1",
            text="a" * 13000,
        )
        self.assertEqual(bad_text["state"], "failed")

        # Missing both chat_id and target rejected.
        bad_target = self._run_op(
            action="im_messages",
            plugin_id="demo-im",
        )
        self.assertEqual(bad_target["state"], "failed")

        # Live subprocess emits workbench.dirty notification -> updates memory badge & dirty_rev, triggers throttled push.
        wp = self.sync.ops.web_plugins
        upserts_before = len(self.web.upserts)
        with mock.patch.object(web_plugins, "WORKBENCH_DIRTY_THROTTLE_SECONDS", 0.05):
            r_dirty = self._run_op(
                action="im_send",
                plugin_id="demo-im",
                client_msg_id="cvm_dirty_001",
                chat_id="c_group_1",
                text="TRIGGER_DIRTY",
            )
            self.assertEqual(r_dirty["data"]["outcome"], "SENT")
            # Wait briefly for worker push triggered by workbench.dirty notification.
            deadline = time.monotonic() + 2.0
            while len(self.web.upserts) <= upserts_before and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertGreater(len(self.web.upserts), upserts_before)

        idx = self._latest_index()
        demo_row = next(item for item in idx["items"] if item["id"] == "demo-im")
        wb0 = demo_row["workbench"][0]
        self.assertEqual(wb0["badge"], {"text": "3", "tone": "accent"})
        self.assertGreaterEqual(wb0["dirty_rev"], 1)

        # Oversized (> 1 KiB) dirty notification is safely ignored and nothing written to plugin data dir.
        ignored = wp.handle_workbench_dirty(
            "demo-im",
            {"entry_id": "messages", "scope": "chat", "chat_id": "c_1", "extra": "x" * 1100},
        )
        self.assertFalse(ignored)
        data_dir = self.paths.plugin_data_dir("demo-im")
        disk_files = [p for p in data_dir.rglob("*") if p.is_file() and p.name != ".home"]
        self.assertEqual(disk_files, [])


if __name__ == "__main__":
    unittest.main()
