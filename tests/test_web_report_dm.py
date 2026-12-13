"""The page's 发到飞书 of the usage report (``usage_report_dm``, docs/web.md 数据约定 v104, app/web/web_report_dm.py): the one PNG the page drew and uploaded goes to the owner's private chat with the bot on Feishu and nowhere else,
once per op_id, and the copy taken from the page is gone again whether it was sent or not."""
from __future__ import annotations

import os
import struct
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels import usage_report
from covey.app.web import web_report_dm
from covey.core import web_sync
from test_web_sync import CHAT, TOPIC, WebCase

PRIVATE = "oc_private_chat_with_the_bot"  # Not CHAT: the picture goes to the Feishu private chat, whatever ``chat`` the op runs in.


def png(width=1200, height=1640) -> bytes:
    """A small real PNG of ``width`` × ``height`` (one gray row repeated is enough for the header and IHDR)."""
    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
    rows = zlib.compress(b"".join(b"\x00" + b"\x80" * width for _ in range(4)))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")


class ReportDmCase(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda uid: True
        self.runtime.access.feishu_owner_chat = lambda: PRIVATE
        self.sent = []  # (chat, file name, bytes, key) of each picture sent, read while the file is still there.
        self.reply = "om_sent_picture_0001"

        def send_image(profile, chat, path, key, *, voice):
            self.sent.append((chat, path.name, path.read_bytes(), key))
            return self.reply

        self.env.messenger = SimpleNamespace(send_image=mock.Mock(side_effect=send_image))
        self.env.profile, self.env.voice = "profile", SimpleNamespace()
        self.outgoing = usage_report.folder(self.state) / web_report_dm.OUTGOING
        self.seq = 0

    def upload(self, upload_id, data, name="covey-日报.png", mime="image/png", parts=2, said=None):
        cut = max(1, -(-len(data) // parts))
        self.web.uploads[upload_id] = ({"name": name, "mime": mime, "size": len(data) if said is None else said, "done": True},
                                       [data[i:i + cut] for i in range(0, len(data), cut)])
        return {"id": upload_id, "name": name, "mime": mime, "size": len(data)}

    def send(self, op_id=None, topic="", **payload) -> dict:
        self.seq += 1
        self.web.op("usage_report_dm", self.seq, op_id or f"op-dm{self.seq}", topic, **payload)
        before = len(self.web.acks)
        self.sync.inbox_once()
        self.assertEqual(len(self.web.acks), before + 1)
        return self.web.acks[-1]

    def left(self) -> list:
        return sorted(self.outgoing.iterdir()) if self.outgoing.is_dir() else []


class SendTest(ReportDmCase):
    def test_the_picture_goes_to_the_private_chat_once_and_its_copy_is_removed(self):
        picture = png()
        got = self.send("op-dm-a", files=[self.upload("a" * 32, picture)])
        self.assertEqual((got["state"], got["message"]), ("done", "已发到你和机器人的飞书私聊"))
        [(chat, name, data, key)] = self.sent
        self.assertEqual((chat, data, key), (PRIVATE, picture, "usage-report-web-op-dm-a"))
        self.assertEqual(name, web_report_dm.SENT_NAME)  # Whatever the page named it (here with Chinese), lark-cli gets a plain name.
        self.assertEqual(self.left(), [])  # Taken into a folder of its own under outgoing/, gone once sent.
        self.assertIn(f"usage report sent from the page message={self.reply[-8:]}", self.logs)
        self.assertNotIn("data", got)
        self.assertEqual([item for batch in self.web.upserts for item in batch["items"]], [])  # It touched no item.
        self.assertEqual(self.sync.lane_of({"kind": "usage_report_dm"}), "usage-report")

        # The page hands the same op_id out again (its ack was lost): it is acked as it ended, never sent a second time.
        self.web.outbox.append({**self.web.outbox[-1], "seq": 9, "state": "new"})
        self.sync.inbox_once()
        self.assertEqual((self.web.acks[-1]["op_id"], self.web.acks[-1]["state"]), ("op-dm-a", "done"))
        self.assertEqual(len(self.sent), 1)

    def test_one_cut_short_by_a_restart_is_failed_as_uncertain_and_not_sent_again(self):
        self.sync.ledger = web_sync.Ledger(self.state, self.web.server.base_url)
        self.sync.ledger.take("op-dm-u", 1)
        self.web.op("usage_report_dm", 1, "op-dm-u", files=[self.upload("b" * 32, png())])
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("结果不确定", self.web.acks[-1]["message"])
        self.assertEqual(self.sent, [])
        self.assertEqual([p for _, p, _ in self.web.seen if p.startswith("/sync/upload")], [])

    def test_feishu_saying_no_message_id_fails_and_still_removes_the_copy(self):
        self.reply = ""
        got = self.send(files=[self.upload("c" * 32, png())])
        self.assertEqual(got["state"], "failed")
        self.assertEqual(got["message"], "战报图没发到飞书：飞书没回消息编号。私聊里要是已经有这张图，就不用再发")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.left(), [])

    def test_a_folder_left_by_a_process_that_stopped_halfway_is_swept_by_the_next_send(self):
        stale, fresh = self.outgoing / "web-stale", self.outgoing / "web-fresh"
        for folder in (stale, fresh):
            folder.mkdir(parents=True)
            (folder / "x.png").write_bytes(b"x")
        old = time.time() - web_report_dm.OUTGOING_STALE - 60
        os.utime(stale, (old, old))
        self.assertEqual(self.send(files=[self.upload("d" * 32, png())])["state"], "done")
        self.assertEqual(self.left(), [fresh])  # One another send may still be using stays.


class RefusalTest(ReportDmCase):
    def assert_refused(self, got, words):
        self.assertEqual(got["state"], "failed", got)
        self.assertIn(words, got["message"])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.left(), [])

    def test_a_payload_that_is_not_one_png_is_refused_before_anything_is_taken(self):
        picture = self.upload("e" * 32, png())
        for payload, words in (
                ({"files": []}, "一次只发一张战报图"),
                ({"files": [picture, {**picture, "id": "f" * 32}]}, "一次只发一张战报图"),
                ({"files": picture}, "一次只发一张战报图"),
                ({}, "只带 files 一项"),
                ({"files": [picture], "caption": "群里配文"}, "只带 files 一项"),
                ({"files": [{**picture, "mime": "image/jpeg"}]}, "战报图要是 PNG"),
                ({"files": [{**picture, "size": web_report_dm.PNG_BYTES + 1}]}, "不能超过 10 MB"),
                ({"files": [{**picture, "size": True}]}, "不能超过 10 MB"),
                ({"files": [{**picture, "id": "../x"}]}, "附件的编号不对")):
            with self.subTest(words=words, payload=payload):
                self.assert_refused(self.send(**payload), words)
        self.assertEqual([p for _, p, _ in self.web.seen if p.startswith("/sync/upload")], [])

    def test_a_topic_or_a_project_on_the_row_is_refused(self):
        self.assert_refused(self.send(topic=TOPIC, files=[self.upload("1" * 32, png())]), "不带话题和专项")

    def test_bytes_that_are_not_a_png_are_not_sent(self):
        for upload_id, data in (("2" * 32, b"GIF89a" + b"x" * 64), ("3" * 32, b"\x89PNG\r\n\x1a\n"),
                                ("4" * 32, png(width=0))):
            with self.subTest(head=data[:8]):
                self.assert_refused(self.send(files=[self.upload(upload_id, data)]), "战报图不是 PNG，没发")

    def test_a_picture_the_page_says_is_over_the_cap_is_not_taken(self):
        got = self.send(files=[{**self.upload("5" * 32, png(), said=web_report_dm.PNG_BYTES + 1),
                                "size": 1000}])
        self.assert_refused(got, "超过 10 MB")
        self.assertEqual([p for _, p, _ in self.web.seen if p.startswith("/sync/upload/part")], [])

    def test_not_the_owner_or_no_feishu_or_no_private_chat_is_refused_and_nothing_is_taken(self):
        picture = self.upload("6" * 32, png())
        self.runtime.access.is_owner = lambda uid: False
        self.assert_refused(self.send(files=[picture]), "只有机器人的使用者能发战报图")
        self.runtime.access.is_owner = lambda uid: True
        self.runtime.access.channel_enabled = lambda channel: channel != "feishu"
        self.assert_refused(self.send(files=[picture]), "这个 Covey 没接飞书，发不了")
        self.runtime.access.channel_enabled = lambda channel: True
        self.runtime.access.feishu_owner_chat = lambda: ""
        self.assert_refused(self.send(files=[picture]), "还不知道你和机器人的飞书私聊")
        self.assertEqual([p for _, p, _ in self.web.seen if p.startswith("/sync/upload")], [])
        self.assertNotEqual(PRIVATE, CHAT)


class ContractTest(ReportDmCase):
    def test_the_kind_is_spoken_by_this_covey_and_fits_the_outbox_column(self):
        from covey.app.web.web_settings import page_ops

        self.assertIn("usage_report_dm", web_sync.KINDS)
        self.assertIn("usage_report_dm", page_ops(self.state))
        self.assertLessEqual(len("usage_report_dm"), 16)  # outbox.kind varchar(16) on both servers (tests/test_overhaul_contract.py).
        api = (Path(__file__).resolve().parents[1] / "web" / "shared" / "api.interface.ts").read_text(encoding="utf-8")
        self.assertIn("export const USAGE_REPORT_PNG_MAX_BYTES = 10 * 1024 * 1024;", api)
        self.assertEqual(web_report_dm.PNG_BYTES, 10 * 1024 * 1024)
